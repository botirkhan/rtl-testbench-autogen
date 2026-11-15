"""Command-line interface: `rtlverify <command> ...` (or `python -m rtlverify`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__


def _seeds(text: str) -> list[int]:
    return [int(s) for s in text.split(",") if s.strip()]


def cmd_parse(a) -> int:
    from .pipeline import load_interface
    iface, _ = load_interface(a.rtl, a.module)
    if a.json:
        print(json.dumps(iface.to_dict(), indent=2))
        return 0
    print(f"module {iface.name}")
    for p in iface.params:
        print(f"  param  {p.name} = {p.default}" + (f"  (= {p.value})" if p.value is not None else ""))
    for p in iface.ports:
        rng = f"[{p.range}]" if p.range else ""
        print(f"  {p.direction:<6} {p.name:<16} width={p.width} {rng}")
    print(f"  clock={iface.clock} reset={iface.reset} "
          f"(active-{'low' if iface.reset_active_low else 'high'}, "
          f"{'async' if iface.reset_async else 'sync'})" if iface.reset else f"  clock={iface.clock}")
    return 0


def cmd_spec(a) -> int:
    from .llm import get_backend
    from .pipeline import load_interface
    from .spec import validate
    iface, rtl = load_interface(a.rtl, a.module)
    backend = get_backend(a.backend, model=a.model, effort=a.effort, spec_dir=a.spec_dir)
    notes = Path(a.notes).read_text(encoding="utf-8") if a.notes else ""
    spec = backend.generate(iface, rtl, notes)
    problems = validate(spec, iface)
    out = Path(a.output or f"{iface.name}.spec.json")
    spec.save(out)
    print(f"wrote {out} ({len(spec.tests)} tests, {spec.total_cycles} cycles, "
          f"{len(spec.checks)} checks, {len(spec.coverage)} cover points)")
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    return 1 if problems else 0


def cmd_gen(a) -> int:
    from .pipeline import load_interface
    from .spec import TestSpec
    from .tbgen import generate_test_plan, generate_testbench
    iface, _ = load_interface(a.rtl, a.module)
    spec = TestSpec.load(a.spec)
    out = Path(a.output)
    out.mkdir(parents=True, exist_ok=True)
    tb = out / f"tb_{iface.name}.sv"
    tb.write_text(generate_testbench(spec, iface), encoding="utf-8")
    plan = out / "test_plan.md"
    plan.write_text(generate_test_plan(spec, iface), encoding="utf-8")
    print(f"wrote {tb}\nwrote {plan}")
    return 0


def cmd_sim(a) -> int:
    from .logparse import parse_sim_log_file
    from .report import sim_result_markdown
    from .sim import get_simulator
    sim = get_simulator(a.simulator)
    top = a.top or Path(a.tb).stem
    res = sim.run([*a.rtl, a.tb], top, a.output, plusargs=[f"seed={a.seed}"])
    parsed = parse_sim_log_file(res.log)
    print(sim_result_markdown(parsed, f"{top} ({sim.name})"))
    print(f"log: {res.log}")
    return 0 if parsed.status == "PASS" else 1


def cmd_run(a) -> int:
    from .pipeline import DutConfig, dut_run_to_dict, run_dut
    from .report import sim_result_markdown
    from .sim import get_simulator
    cfg = DutConfig(name=a.name or Path(a.rtl[0]).stem, rtl=a.rtl, module=a.module, spec=a.spec,
                    backend=a.backend, notes=a.notes, seeds=_seeds(a.seeds),
                    expect="fail" if a.expect_fail else "pass")
    run = run_dut(cfg, a.output, get_simulator(a.simulator),
                  backend_options={"model": a.model, "effort": a.effort, "spec_dir": a.spec_dir},
                  max_repairs=a.max_repairs)
    if run.error:
        print(f"error: {run.error}", file=sys.stderr)
    for r in run.runs:
        print(sim_result_markdown(r.result, f"{cfg.name} seed {r.seed}"))
    Path(run.out_dir, "result.json").write_text(json.dumps(dut_run_to_dict(run), indent=2),
                                                encoding="utf-8")
    print(f"{cfg.name}: {run.status} (verdict {run.verdict}); artifacts in {run.out_dir}")
    return 0 if run.verdict == "OK" else 1


def cmd_analyze(a) -> int:
    from .logparse import parse_sim_log_file
    from .report import impl_markdown, sim_result_markdown
    from .reports import load_impl_report
    out: dict = {"logs": [], "implementation": None}
    status = 0
    for path in a.logs:
        p = Path(path)
        files = sorted(p.rglob("sim.log")) if p.is_dir() else [p]
        for f in files:
            r = parse_sim_log_file(f)
            out["logs"].append({"log": str(f), **r.to_dict()})
            if not a.json:
                print(sim_result_markdown(r, str(f)))
            if r.status != "PASS":
                status = 1
    if a.timing or a.power or a.utilization:
        imp = load_impl_report(a.name or "design", a.timing, a.power, a.utilization,
                               expect_timing=a.expect_timing)
        out["implementation"] = imp.to_dict()
        if not a.json:
            print(impl_markdown([imp]))
        if not imp.ok:
            status = 1
    if a.json:
        print(json.dumps(out, indent=2))
    return status


def cmd_regress(a) -> int:
    from .pipeline import run_regression
    reg = run_regression(a.manifest, a.simulator, a.output,
                         only=a.only.split(",") if a.only else None,
                         backend_options={"model": a.model, "effort": a.effort})
    print(f"{'DUT':<28} {'status':<8} {'expect':<7} verdict")
    for d in reg.duts:
        print(f"{d.config.name:<28} {d.status:<8} {d.config.expect:<7} {d.verdict}")
    for r in reg.impl:
        t = r.timing
        wns = f"WNS {t.wns_ns:+.3f} ns" if t and t.wns_ns is not None else ""
        print(f"impl:{r.name:<23} {wns:<18} {'OK' if r.ok else 'FAIL'}")
    out = Path(a.output) if a.output else None
    print(f"\noverall: {'PASS' if reg.ok else 'FAIL'}"
          + (f"  (reports in {out})" if out else ""))
    return 0 if reg.ok else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rtlverify", description=__doc__)
    ap.add_argument("--version", action="version", version=f"rtlverify {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def rtl_args(p, nargs="+"):
        p.add_argument("rtl", nargs=nargs, help="RTL source file(s)")
        p.add_argument("--module", help="module to target (default: first in the first file)")

    def llm_args(p):
        p.add_argument("--backend", choices=["claude", "offline", "fixture"], default="claude")
        p.add_argument("--model", default=None, help="Claude model (default claude-opus-5-5)")
        p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
        p.add_argument("--notes", help="design notes / spec text passed to the LLM")
        p.add_argument("--spec-dir", default="examples/specs", help="fixture backend directory")

    p = sub.add_parser("parse", help="print a module's parsed interface")
    rtl_args(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("spec", help="generate a test spec (Claude, offline or fixture)")
    rtl_args(p)
    llm_args(p)
    p.add_argument("-o", "--output", help="spec JSON path (default <module>.spec.json)")
    p.set_defaults(func=cmd_spec)

    p = sub.add_parser("gen", help="render testbench + test plan from a spec")
    rtl_args(p)
    p.add_argument("--spec", required=True)
    p.add_argument("-o", "--output", default="build/gen")
    p.set_defaults(func=cmd_gen)

    p = sub.add_parser("sim", help="simulate an existing testbench and analyze the log")
    rtl_args(p)
    p.add_argument("--tb", required=True)
    p.add_argument("--top", help="testbench top (default: tb file stem)")
    p.add_argument("--simulator", default="auto", choices=["auto", "xsim", "icarus"])
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("-o", "--output", default="build/sim")
    p.set_defaults(func=cmd_sim)

    p = sub.add_parser("run", help="spec -> testbench -> simulate -> analyze for one DUT")
    rtl_args(p)
    llm_args(p)
    p.add_argument("--spec", help="use a stored spec instead of a backend")
    p.add_argument("--name", help="run name (default: RTL file stem)")
    p.add_argument("--seeds", default="1", help="comma-separated seeds")
    p.add_argument("--simulator", default="auto", choices=["auto", "xsim", "icarus"])
    p.add_argument("--max-repairs", type=int, default=2,
                   help="LLM repair attempts when the bench fails to compile")
    p.add_argument("--expect-fail", action="store_true", help="design is known-bad")
    p.add_argument("-o", "--output", default="build/run")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("analyze", help="parse simulation logs and Vivado reports")
    p.add_argument("logs", nargs="*", help="sim.log files or directories to search")
    p.add_argument("--timing", help="report_timing_summary output")
    p.add_argument("--power", help="report_power output")
    p.add_argument("--utilization", help="report_utilization output")
    p.add_argument("--name", help="design name for the implementation reports")
    p.add_argument("--expect-timing", choices=["met", "violated"], default="met")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("regress", help="run a regression manifest (TOML)")
    p.add_argument("manifest")
    p.add_argument("--simulator", choices=["auto", "xsim", "icarus"])
    p.add_argument("--only", help="comma-separated DUT names")
    p.add_argument("--model", default=None)
    p.add_argument("--effort", default="high")
    p.add_argument("-o", "--output", help="output dir (default from manifest)")
    p.set_defaults(func=cmd_regress)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "model", "unset") is None:
        from .llm import DEFAULT_MODEL
        args.model = DEFAULT_MODEL
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        from .llm import BackendError
        from .sim import SimulatorNotFound
        from .spec import SpecError
        from .sv_parser import ParseError
        if isinstance(exc, (BackendError, SimulatorNotFound, SpecError, ParseError,
                            FileNotFoundError)):
            print(f"rtlverify: error: {exc}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
