"""End-to-end flow for one DUT and for a regression manifest."""

from __future__ import annotations

import json
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .llm import SpecBackend, get_backend
from .logparse import SimLogResult, parse_sim_log_file
from .reports import ImplReport, load_impl_report
from .sim import Simulator, get_simulator
from .spec import TestSpec, check as check_spec
from .sv_parser import ModuleInterface, parse_file, parse_module
from .tbgen import generate_test_plan, generate_testbench


@dataclass
class DutConfig:
    name: str
    rtl: list[str]
    module: str | None = None
    spec: str | None = None           # path to a stored spec; overrides backend
    backend: str = "fixture"
    notes: str | None = None          # design notes passed to the LLM
    seeds: list[int] = field(default_factory=lambda: [1])
    expect: str = "pass"              # "pass" or "fail" (known-bad design)


@dataclass
class SeedRun:
    seed: int
    log: str
    result: SimLogResult
    duration_s: float


@dataclass
class DutRun:
    config: DutConfig
    module: str = ""
    spec_generator: str = ""
    runs: list[SeedRun] = field(default_factory=list)
    error: str | None = None
    repairs: int = 0
    out_dir: str = ""

    @property
    def status(self) -> str:
        if self.error:
            return "ERROR"
        statuses = {r.result.status for r in self.runs}
        for s in ("ERROR", "TIMEOUT", "FAIL"):
            if s in statuses:
                return s
        return "PASS" if statuses == {"PASS"} else "UNKNOWN"

    @property
    def verdict(self) -> str:
        """OK when the outcome matches `expect` (a known-bad design must fail)."""
        if self.status in ("ERROR", "UNKNOWN"):
            return "BROKEN"
        if self.config.expect == "fail":
            return "OK" if self.status in ("FAIL", "TIMEOUT") else "MISSED_BUG"
        return "OK" if self.status == "PASS" else "REGRESSION"


def _log(msg: str) -> None:
    print(f"[rtlverify] {msg}", file=sys.stderr)


def load_interface(rtl: list[str], module: str | None) -> tuple[ModuleInterface, str]:
    """Find the module among the RTL files; return its interface and source text."""
    if module:
        for f in rtl:
            text = Path(f).read_text(encoding="utf-8")
            if f"module {module}" in text or f"module\t{module}" in text:
                return parse_module(text, module, source=f), text
        raise FileNotFoundError(f"module '{module}' not found in {rtl}")
    iface = parse_file(rtl[0])
    return iface, Path(rtl[0]).read_text(encoding="utf-8")


def _compile_feedback(result: SimLogResult, log_path: Path) -> str:
    errors = [m for m in result.messages if m.severity in ("ERROR", "FATAL")]
    lines = [f"{m.code + ' ' if m.code else ''}{m.text}"
             f"{f' (line {m.line} of {Path(m.file).name})' if m.file else ''}" for m in errors[:20]]
    tb_hint = ("Line numbers in the testbench file refer to the generated bench, which embeds your "
               "model fragments verbatim.")
    return ("The generated testbench failed to " + (result.failed_stage or "build") +
            " in the simulator:\n- " + "\n- ".join(lines or [log_path.read_text()[-3000:]]) +
            "\n" + tb_hint)


def run_dut(cfg: DutConfig, out_root: str | Path, simulator: Simulator,
            backend: SpecBackend | None = None, max_repairs: int = 2,
            backend_options: dict | None = None) -> DutRun:
    out = Path(out_root) / cfg.name
    out.mkdir(parents=True, exist_ok=True)
    run = DutRun(config=cfg, out_dir=str(out))
    try:
        iface, rtl_text = load_interface(cfg.rtl, cfg.module)
        run.module = iface.name
        if cfg.spec:
            spec = TestSpec.load(cfg.spec)
            backend = None
        else:
            backend = backend or get_backend(cfg.backend, **(backend_options or {}))
            notes = Path(cfg.notes).read_text(encoding="utf-8") if cfg.notes else ""
            spec = backend.generate(iface, rtl_text, notes)
        check_spec(spec, iface)
    except Exception as exc:  # noqa: BLE001 - reported per DUT, regression continues
        run.error = f"{type(exc).__name__}: {exc}"
        _log(f"{cfg.name}: {run.error}")
        return run

    run.spec_generator = spec.generator
    for seed in cfg.seeds:
        while True:
            spec.save(out / "spec.json")
            tb_path = out / f"tb_{iface.name}.sv"
            tb_path.write_text(generate_testbench(spec, iface), encoding="utf-8")
            (out / "test_plan.md").write_text(generate_test_plan(spec, iface), encoding="utf-8")
            log_dir = out / f"seed_{seed}"
            _log(f"{cfg.name}: simulating with {simulator.name}, seed {seed}")
            t0 = time.monotonic()
            sim = simulator.run([*cfg.rtl, tb_path], f"tb_{iface.name}", log_dir,
                                plusargs=[f"seed={seed}"])
            result = parse_sim_log_file(sim.log)
            if not sim.ok and result.failed_stage is None:
                result.failed_stage = sim.failed_stage
            if sim.failed_stage in ("compile", "elaborate") and result.status not in ("FAIL",):
                result.status = "ERROR"
            if (result.failed_stage in ("compile", "elaborate") and backend is not None
                    and backend.can_repair and run.repairs < max_repairs):
                run.repairs += 1
                _log(f"{cfg.name}: bench failed to {result.failed_stage}; "
                     f"asking {backend.name} to repair (attempt {run.repairs})")
                try:
                    spec = backend.repair(spec, _compile_feedback(result, sim.log))
                    check_spec(spec, iface)
                except Exception as exc:  # noqa: BLE001
                    run.error = f"repair failed: {exc}"
                    return run
                continue
            run.runs.append(SeedRun(seed, str(sim.log), result, time.monotonic() - t0))
            break
    return run


@dataclass
class Regression:
    duts: list[DutRun]
    impl: list[ImplReport]
    simulator: str
    duration_s: float

    @property
    def ok(self) -> bool:
        return all(d.verdict == "OK" for d in self.duts) and all(r.ok for r in self.impl)


def load_manifest(path: str | Path) -> tuple[dict, list[DutConfig], list[dict]]:
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    base = path.parent

    def rel(p: str | None) -> str | None:
        return None if p is None else str((base / p).resolve()) if not Path(p).is_absolute() else p

    duts = []
    for d in data.get("dut", []):
        duts.append(DutConfig(
            name=d["name"], rtl=[rel(p) for p in d["rtl"]], module=d.get("module"),
            spec=rel(d.get("spec")), backend=d.get("backend", "fixture"), notes=rel(d.get("notes")),
            seeds=list(d.get("seeds", [1])), expect=d.get("expect", "pass")))
    impl = []
    for r in data.get("implementation", []):
        impl.append({k: (rel(v) if k in ("timing", "power", "utilization") else v)
                     for k, v in r.items()})
    return data.get("settings", {}), duts, impl


def run_regression(manifest: str | Path, simulator_name: str | None = None,
                   out_dir: str | None = None, only: list[str] | None = None,
                   backend_options: dict | None = None) -> Regression:
    settings, duts, impl_cfgs = load_manifest(manifest)
    base = Path(manifest).parent
    out = Path(out_dir) if out_dir else base / settings.get("out_dir", "build/regression")
    sim = get_simulator(simulator_name or settings.get("simulator", "auto"))
    t0 = time.monotonic()
    runs = []
    for cfg in duts:
        if only and cfg.name not in only:
            continue
        runs.append(run_dut(cfg, out, sim, backend_options=backend_options))
    impl = [load_impl_report(**c) for c in impl_cfgs]
    reg = Regression(runs, impl, sim.name, time.monotonic() - t0)
    from .report import write_reports
    write_reports(reg, out)
    return reg


def dut_run_to_dict(run: DutRun) -> dict:
    return {
        "name": run.config.name, "module": run.module, "rtl": run.config.rtl,
        "expect": run.config.expect, "status": run.status, "verdict": run.verdict,
        "spec_generator": run.spec_generator, "repairs": run.repairs, "error": run.error,
        "runs": [{"seed": r.seed, "log": r.log, "duration_s": round(r.duration_s, 2),
                  **r.result.to_dict()} for r in run.runs],
    }


def regression_to_json(reg: Regression) -> str:
    return json.dumps({
        "simulator": reg.simulator, "ok": reg.ok, "duration_s": round(reg.duration_s, 1),
        "duts": [dut_run_to_dict(d) for d in reg.duts],
        "implementation": [r.to_dict() for r in reg.impl],
    }, indent=2)
