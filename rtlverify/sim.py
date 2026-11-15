"""Run a testbench under Vivado xsim or Icarus Verilog and capture the logs.

Each run writes, into `log_dir`:
    compile.log  elaborate.log  simulate.log   per-stage tool output
    sim.log                                     all stages concatenated
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path


class SimulatorNotFound(RuntimeError):
    pass


@dataclass
class SimResult:
    simulator: str
    top: str
    log: Path
    ok: bool                       # every tool stage exited 0
    failed_stage: str | None = None
    duration_s: float = 0.0
    stage_logs: dict[str, Path] = field(default_factory=dict)


def _which(tool: str, extra_bin: str | None) -> str | None:
    path = os.environ.get("PATH", "")
    if extra_bin:
        path = extra_bin + os.pathsep + path
    for name in (tool, tool + ".bat", tool + ".exe"):
        found = shutil.which(name, path=path)
        if found:
            return found
    return None


def _vivado_bin_hint() -> str | None:
    """VIVADO_BIN, or the bin directory of XILINX_VIVADO, if set."""
    if os.environ.get("VIVADO_BIN"):
        return os.environ["VIVADO_BIN"]
    if os.environ.get("XILINX_VIVADO"):
        return str(Path(os.environ["XILINX_VIVADO"]) / "bin")
    return None


def _short_work_dir(preferred: Path) -> tuple[Path, bool]:
    """xelab compiles generated C with gcc, which fails on Windows paths past
    MAX_PATH. When the preferred directory is deep, use a temp dir instead."""
    preferred = preferred.resolve()
    if sys.platform == "win32" and len(str(preferred)) > 90:
        return Path(tempfile.mkdtemp(prefix="rtlv_")), True
    preferred.mkdir(parents=True, exist_ok=True)
    return preferred, False


def _command(cmd: list[str]) -> list[str] | str:
    """On Windows the Vivado tools are .bat wrappers, and cmd.exe splits
    unquoted arguments at '=', ',' and ';' (so "seed=1" would arrive as two
    arguments). Quote such arguments and pass a single command string."""
    if sys.platform != "win32" or not cmd[0].lower().endswith((".bat", ".cmd")):
        return cmd
    return " ".join(f'"{c}"' if any(ch in c for ch in " =,;") else c for c in cmd)


class Simulator:
    name = "base"

    def __init__(self, bin_dir: str | None = None):
        self.bin_dir = bin_dir

    def available(self) -> bool:
        raise NotImplementedError

    def stages(self, sources: list[str], top: str, plusargs: list[str]) -> list[tuple[str, list[str]]]:
        raise NotImplementedError

    def run(self, sources: list[str | Path], top: str, log_dir: str | Path,
            plusargs: list[str] | None = None, timeout_s: float = 600.0) -> SimResult:
        if not self.available():
            raise SimulatorNotFound(f"{self.name} tools not found on PATH")
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        srcs = [str(Path(s).resolve()) for s in sources]
        work, temporary = _short_work_dir(log_dir / "work")
        start = time.monotonic()
        result = SimResult(simulator=self.name, top=top, log=log_dir / "sim.log", ok=True)
        combined: list[str] = []
        try:
            for stage, cmd in self.stages(srcs, top, plusargs or []):
                try:
                    proc = subprocess.run(_command(cmd), cwd=work, capture_output=True, text=True,
                                          errors="replace", timeout=timeout_s)
                    out, rc = proc.stdout + proc.stderr, proc.returncode
                except subprocess.TimeoutExpired as exc:
                    out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
                    out += f"\n[FATAL] TIMEOUT: {stage} exceeded {timeout_s:.0f} s wall clock\n"
                    rc = -1
                stage_log = log_dir / f"{stage}.log"
                stage_log.write_text(out, encoding="utf-8")
                result.stage_logs[stage] = stage_log
                combined.append(f"#### rtlverify stage: {stage}\n#### command: {' '.join(cmd)}\n{out}")
                if rc != 0:
                    result.ok = False
                    result.failed_stage = stage
                    break
        finally:
            if temporary:
                shutil.rmtree(work, ignore_errors=True)
        result.log.write_text("\n".join(combined), encoding="utf-8")
        result.duration_s = time.monotonic() - start
        return result


class XsimSimulator(Simulator):
    """Vivado simulator: xvlog -> xelab -> xsim."""

    name = "xsim"

    def __init__(self, bin_dir: str | None = None):
        super().__init__(bin_dir or _vivado_bin_hint())

    def _tool(self, t: str) -> str:
        found = _which(t, self.bin_dir)
        if not found:
            raise SimulatorNotFound(f"{t} not found (set VIVADO_BIN or source settings64.sh)")
        return found

    def available(self) -> bool:
        return all(_which(t, self.bin_dir) for t in ("xvlog", "xelab", "xsim"))

    def stages(self, sources, top, plusargs):
        snap = f"{top}_snap"
        run = [self._tool("xsim"), snap, "-R"]
        for p in plusargs:
            run += ["-testplusarg", p]
        return [
            ("compile", [self._tool("xvlog"), "--sv", *sources]),
            ("elaborate", [self._tool("xelab"), top, "-s", snap, "-timescale", "1ns/1ps"]),
            ("simulate", run),
        ]


class IcarusSimulator(Simulator):
    """Icarus Verilog: iverilog -g2012 -> vvp."""

    name = "icarus"

    def available(self) -> bool:
        return bool(_which("iverilog", self.bin_dir) and _which("vvp", self.bin_dir))

    def stages(self, sources, top, plusargs):
        return [
            ("compile", [_which("iverilog", self.bin_dir), "-g2012", "-o", "sim.vvp",
                         "-s", top, *sources]),
            ("simulate", [_which("vvp", self.bin_dir), "-n", "sim.vvp",
                          *[f"+{p}" for p in plusargs]]),
        ]


SIMULATORS = {"xsim": XsimSimulator, "icarus": IcarusSimulator}


def get_simulator(name: str = "auto", bin_dir: str | None = None) -> Simulator:
    if name != "auto":
        if name not in SIMULATORS:
            raise ValueError(f"unknown simulator '{name}' (choose from {', '.join(SIMULATORS)})")
        return SIMULATORS[name](bin_dir)
    for cls in (XsimSimulator, IcarusSimulator):
        sim = cls(bin_dir)
        if sim.available():
            return sim
    raise SimulatorNotFound("neither Vivado xsim nor Icarus Verilog was found on PATH")
