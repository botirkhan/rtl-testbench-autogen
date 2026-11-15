"""Parse simulation logs into structured results and failure signatures.

Understands:
  * the lines emitted by rtlverify-generated benches
    ([TEST], [FAIL], [COVER], [SUMMARY], [FATAL], *** TEST PASSED/FAILED ***)
  * Vivado tool messages:  ERROR: [VRFC 10-4982] text [file:line]
                           CRITICAL WARNING: [...] / WARNING: [...]
  * xsim runtime reports from $error/$fatal/assertions ("Error: ..." + "Time: ...")
  * Icarus messages:       file.sv:12: error: text   /   file.sv:12: syntax error

A failure *signature* is a normalised key that groups failures sharing a
likely root cause: numbers, times, hex values and paths are stripped, so the
same bug hit at different cycles, seeds or with different data collapses into
one signature with a hit count.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Failure:
    signal: str
    kind: str
    test: str
    time: str
    cycle: int
    expected: str
    actual: str


@dataclass
class ToolMessage:
    severity: str        # ERROR | CRITICAL WARNING | WARNING | FATAL
    code: str            # e.g. "VRFC 10-4982" ("" for Icarus)
    text: str
    file: str = ""
    line: int | None = None


@dataclass
class Signature:
    id: str
    category: str        # mismatch | x_propagation | timeout | compile | elaborate | runtime | assertion
    key: str
    count: int = 0
    tests: list[str] = field(default_factory=list)
    first: dict = field(default_factory=dict)


@dataclass
class TestResult:
    name: str
    errors: int | None = None   # None when the test never finished


@dataclass
class SimLogResult:
    status: str = "UNKNOWN"     # PASS | FAIL | ERROR | TIMEOUT | UNKNOWN
    dut: str = ""
    seed: int | None = None
    checks: int = 0
    errors: int = 0
    cycles: int = 0
    tests: list[TestResult] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    coverage: dict[str, int] = field(default_factory=dict)
    check_counts: dict[str, dict] = field(default_factory=dict)   # "kind:signal" -> {checks, errors}
    messages: list[ToolMessage] = field(default_factory=list)
    signatures: list[Signature] = field(default_factory=list)
    failed_stage: str | None = None

    @property
    def coverage_holes(self) -> list[str]:
        return [k for k, v in self.coverage.items() if v == 0]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["coverage_holes"] = self.coverage_holes
        return d


# --------------------------------------------------------------------------

_FAIL = re.compile(
    r"\[FAIL\]\s+t=(?P<time>\S+)\s+cycle=(?P<cycle>\d+)\s+test=(?P<test>\S+)\s+"
    r"signal=(?P<signal>\S+)\s+kind=(?P<kind>\S+)\s+expected=(?P<exp>\S+)\s+actual=(?P<act>\S+)")
_TEST_END = re.compile(r"\[TEST\]\s+end\s+name=(\S+)\s+errors=(\d+)")
_TEST_START = re.compile(r"\[TEST\]\s+start\s+name=(\S+)")
_CHECK = re.compile(r"\[CHECK\]\s+signal=(\S+)\s+kind=(\S+)\s+checks=(\d+)\s+errors=(\d+)")
_COVER = re.compile(r"\[COVER\]\s+name=(\S+)\s+hits=(\d+)")
_SUMMARY = re.compile(r"\[SUMMARY\]\s+dut=(\S+)\s+checks=(\d+)\s+errors=(\d+)\s+cycles=(\d+)"
                      r"(?:\s+seed=(\d+))?")
_TIMEOUT = re.compile(r"\[FATAL\]\s+TIMEOUT\b(.*)")
_STAGE = re.compile(r"^#### rtlverify stage: (\w+)")
_VIVADO_MSG = re.compile(
    r"^(?P<sev>ERROR|CRITICAL WARNING|WARNING|FATAL_ERROR):\s*\[(?P<code>[^\]]+)\]\s*(?P<text>.*?)"
    r"(?:\s*\[(?P<file>[^\[\]]+?):(?P<line>\d+)\])?\s*$")
_ICARUS_MSG = re.compile(
    r"^(?P<file>[^:\s][^:]*\.(?:s?v|svh|vh)):(?P<line>\d+):\s*(?P<sev>error|warning|syntax error|sorry)"
    r":?\s*(?P<text>.*)$", re.I)
_XSIM_RUNTIME = re.compile(r"^(?P<sev>Error|Fatal|Warning):\s+(?P<text>.+)$")
_ASSERT_TIME = re.compile(r"^Time:\s+(\S+\s*\w*)")


def _basename(path: str) -> str:
    """File name from a Windows or POSIX path, whatever OS this runs on."""
    return re.split(r"[\\/]", path)[-1] if path else ""


def normalise(text: str) -> str:
    """Strip volatile tokens so equivalent messages compare equal."""
    t = text
    t = re.sub(r"[A-Za-z]:[\\/][^\s'\"\]]+|/(?:[\w.-]+/)+[\w.-]+",
               lambda m: _basename(m.group(0)), t)
    t = re.sub(r"\b0x[0-9a-fA-F]+\b", "<HEX>", t)
    t = re.sub(r"\b\d+'[sS]?[bodhBODH][0-9a-fA-FxXzZ_]+", "<LIT>", t)
    t = re.sub(r"\b\d+(\.\d+)?\s*(fs|ps|ns|us|ms|s)\b", "<TIME>", t)
    t = re.sub(r"\b\d+\b", "<N>", t)
    return re.sub(r"\s+", " ", t).strip()


def _sig_id(category: str, key: str) -> str:
    return hashlib.sha1(f"{category}|{key}".encode()).hexdigest()[:8]


class _SigTable:
    def __init__(self):
        self.sigs: dict[str, Signature] = {}

    def add(self, category: str, key: str, test: str | None = None, first: dict | None = None,
            count: int = 1) -> None:
        sid = _sig_id(category, key)
        sig = self.sigs.get(sid)
        if sig is None:
            sig = self.sigs[sid] = Signature(id=sid, category=category, key=key, first=first or {})
        sig.count += count
        if test and test not in sig.tests:
            sig.tests.append(test)


def parse_sim_log(text: str) -> SimLogResult:
    res = SimLogResult()
    sigs = _SigTable()
    stage = "simulate"
    started: list[str] = []
    saw_pass = saw_fail = timeout = False
    pending_runtime: ToolMessage | None = None

    for raw in text.splitlines():
        line = raw.rstrip()
        if m := _STAGE.match(line):
            stage = m.group(1)
            continue
        if m := _FAIL.search(line):
            f = Failure(signal=m["signal"], kind=m["kind"], test=m["test"], time=m["time"],
                        cycle=int(m["cycle"]), expected=m["exp"], actual=m["act"])
            res.failures.append(f)
            cat = "x_propagation" if f.kind == "known" or "x" in f.actual.lower().replace("0x", "") \
                else "mismatch"
            sigs.add(cat, f"{f.kind}:{f.signal}", f.test, asdict(f))
            continue
        if m := _TEST_START.search(line):
            started.append(m.group(1))
            continue
        if m := _TEST_END.search(line):
            res.tests.append(TestResult(m.group(1), int(m.group(2))))
            continue
        if m := _CHECK.search(line):
            res.check_counts[f"{m[2]}:{m[1]}"] = {"checks": int(m[3]), "errors": int(m[4])}
            continue
        if m := _COVER.search(line):
            res.coverage[m.group(1)] = int(m.group(2))
            continue
        if m := _SUMMARY.search(line):
            res.dut, res.checks, res.errors, res.cycles = m[1], int(m[2]), int(m[3]), int(m[4])
            res.seed = int(m[5]) if m[5] else None
            continue
        if m := _TIMEOUT.search(line):
            timeout = True
            test = re.search(r"test=(\S+)", line)
            sigs.add("timeout", "watchdog timeout", test.group(1) if test else None, {"line": line})
            continue
        if "*** TEST PASSED ***" in line:
            saw_pass = True
            continue
        if "*** TEST FAILED ***" in line:
            saw_fail = True
            continue
        if m := _VIVADO_MSG.match(line):
            sev = "ERROR" if m["sev"] == "FATAL_ERROR" else m["sev"]
            msg = ToolMessage(sev, m["code"].strip(), m["text"].strip(), m["file"] or "",
                              int(m["line"]) if m["line"] else None)
            res.messages.append(msg)
            if sev == "ERROR":
                cat = stage if stage in ("compile", "elaborate") else "runtime"
                sigs.add(cat, f"[{msg.code}] {normalise(msg.text)}",
                         first={"file": _basename(msg.file), "line": msg.line,
                                "text": msg.text})
            continue
        if m := _ICARUS_MSG.match(line):
            sev = m["sev"].lower()
            # "sorry:" marks a construct Icarus supports only partially; not fatal
            severity = "WARNING" if sev in ("warning", "sorry") else "ERROR"
            text_ = m["text"].strip() or sev
            msg = ToolMessage(severity, "", text_ if sev != "syntax error" else "syntax error",
                              m["file"], int(m["line"]))
            res.messages.append(msg)
            if severity == "ERROR":
                sigs.add(stage if stage in ("compile", "elaborate") else "runtime",
                         f"{normalise(msg.text)}",
                         first={"file": _basename(msg.file), "line": msg.line, "text": msg.text})
            continue
        if m := _XSIM_RUNTIME.match(line):
            sev = m["sev"].upper()
            pending_runtime = ToolMessage("FATAL" if sev == "FATAL" else sev, "", m["text"].strip())
            res.messages.append(pending_runtime)
            if sev in ("ERROR", "FATAL"):
                sigs.add("assertion", normalise(pending_runtime.text), started[-1] if started else None,
                         {"text": pending_runtime.text})
            continue
        if pending_runtime and (m := _ASSERT_TIME.match(line)):
            pending_runtime.text += f" (at {m.group(1).strip()})"
            pending_runtime = None

    # The bench prints only the first few failures per check but counts all of
    # them in [CHECK] lines; use those totals for the signature hit counts.
    for s in sigs.sigs.values():
        if s.category in ("mismatch", "x_propagation") and s.key in res.check_counts:
            s.count = max(s.count, res.check_counts[s.key]["errors"])

    errors_in_tools = any(m.severity in ("ERROR", "FATAL") for m in res.messages)
    if timeout:
        res.status = "TIMEOUT"
    elif saw_fail or res.errors > 0 or res.failures:
        res.status = "FAIL"
    elif saw_pass and not errors_in_tools:
        res.status = "PASS"
    elif errors_in_tools:
        res.status = "ERROR"
    if res.status in ("ERROR", "UNKNOWN") and not saw_pass:
        for s in sigs.sigs.values():
            if s.category in ("compile", "elaborate"):
                res.failed_stage = s.category
                break

    # finished tests vs started tests (a test that never ended is a hang/abort)
    ended = {t.name for t in res.tests}
    for name in started:
        if name not in ended:
            res.tests.append(TestResult(name, None))

    # Earliest failure first: the first divergence is usually closest to the root cause.
    def first_cycle(s: Signature) -> int:
        return s.first.get("cycle", -1) if isinstance(s.first.get("cycle"), int) else -1

    res.signatures = sorted(sigs.sigs.values(), key=lambda s: (first_cycle(s), -s.count))
    return res


def parse_sim_log_file(path: str | Path) -> SimLogResult:
    return parse_sim_log(Path(path).read_text(encoding="utf-8", errors="replace"))
