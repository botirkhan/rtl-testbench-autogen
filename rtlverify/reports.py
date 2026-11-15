"""Parse Vivado implementation reports: timing summary, power, utilization.

Targets the text written by `report_timing_summary`, `report_power` and
`report_utilization`. Every parser is tolerant: a missing section leaves the
matching fields as None rather than raising.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path


def _num(s: str | None) -> float | None:
    if s is None:
        return None
    s = s.strip()
    if s.startswith("<"):          # "<0.001" in power reports: below resolution
        return 0.0
    try:
        return float(s)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Timing
# --------------------------------------------------------------------------

@dataclass
class ClockInfo:
    name: str
    period_ns: float | None
    freq_mhz: float | None


@dataclass
class TimingPath:
    slack_ns: float | None
    status: str                    # MET | VIOLATED
    source: str = ""
    destination: str = ""
    path_group: str = ""
    requirement_ns: float | None = None
    data_path_delay_ns: float | None = None
    logic_delay_ns: float | None = None
    route_delay_ns: float | None = None
    logic_levels: int | None = None
    logic_levels_detail: str = ""


@dataclass
class TimingSummary:
    wns_ns: float | None = None
    tns_ns: float | None = None
    tns_failing_endpoints: int | None = None
    tns_total_endpoints: int | None = None
    whs_ns: float | None = None
    ths_ns: float | None = None
    ths_failing_endpoints: int | None = None
    wpws_ns: float | None = None
    clocks: list[ClockInfo] = field(default_factory=list)
    worst_setup_path: TimingPath | None = None
    constraints_met: bool | None = None

    @property
    def setup_met(self) -> bool | None:
        return None if self.wns_ns is None else self.wns_ns >= 0

    @property
    def hold_met(self) -> bool | None:
        return None if self.whs_ns is None else self.whs_ns >= 0

    @property
    def fmax_mhz(self) -> float | None:
        """Achievable frequency of the primary clock: 1 / (period - WNS)."""
        if self.wns_ns is None or not self.clocks or self.clocks[0].period_ns is None:
            return None
        achievable = self.clocks[0].period_ns - self.wns_ns
        return round(1000.0 / achievable, 1) if achievable > 0 else None

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(setup_met=self.setup_met, hold_met=self.hold_met, fmax_mhz=self.fmax_mhz)
        return d


def _table_after(lines: list[str], header_pred) -> tuple[list[str], list[str]] | None:
    """Find a whitespace table: header line, dashes line, then value rows."""
    for i, line in enumerate(lines):
        if header_pred(line) and i + 1 < len(lines) and re.match(r"^\s*-{3,}", lines[i + 1]):
            header = re.split(r"\s{2,}", line.strip())
            rows = []
            for row in lines[i + 2:]:
                if not row.strip():
                    if rows:
                        break
                    continue
                rows.append(row)
            return header, rows
    return None


def parse_timing_summary(text: str) -> TimingSummary:
    lines = text.splitlines()
    ts = TimingSummary()

    found = _table_after(lines, lambda l: "WNS(ns)" in l and "WHS(ns)" in l)
    if found:
        header, rows = found
        values = rows[0].split() if rows else []
        row = dict(zip(header, values))
        ts.wns_ns = _num(row.get("WNS(ns)"))
        ts.tns_ns = _num(row.get("TNS(ns)"))
        ts.whs_ns = _num(row.get("WHS(ns)"))
        ts.ths_ns = _num(row.get("THS(ns)"))
        ts.wpws_ns = _num(row.get("WPWS(ns)"))
        for key, attr in (("TNS Failing Endpoints", "tns_failing_endpoints"),
                          ("TNS Total Endpoints", "tns_total_endpoints"),
                          ("THS Failing Endpoints", "ths_failing_endpoints")):
            v = _num(row.get(key))
            setattr(ts, attr, int(v) if v is not None else None)

    clocks = _table_after(lines, lambda l: re.match(r"^\s*Clock\s+Waveform\(ns\)", l) is not None)
    if clocks:
        for row in clocks[1]:
            m = re.match(r"^\s*(\S+)\s+\{[^}]*\}\s+(\S+)\s+(\S+)", row)
            if m:
                ts.clocks.append(ClockInfo(m.group(1), _num(m.group(2)), _num(m.group(3))))

    if "All user specified timing constraints are met" in text:
        ts.constraints_met = True
    elif "Timing constraints are not met" in text:
        ts.constraints_met = False

    # first setup path after a "Max Delay Paths" heading is the worst one
    idx = text.find("Max Delay Paths")
    if idx >= 0:
        block = text[idx: idx + 4000]
        m = re.search(r"Slack \((MET|VIOLATED)\)\s*:\s*(-?[\d.]+)ns", block)
        if m:
            p = TimingPath(slack_ns=float(m.group(2)), status=m.group(1))

            def grab(label):
                mm = re.search(rf"^\s*{label}:\s+(.+?)\s*$", block, re.M)
                return mm.group(1) if mm else ""

            p.source = grab("Source").split()[0] if grab("Source") else ""
            p.destination = grab("Destination").split()[0] if grab("Destination") else ""
            p.path_group = grab("Path Group")
            p.requirement_ns = _num(re.sub(r"ns.*", "", grab("Requirement")) or None)
            dpd = re.search(r"Data Path Delay:\s+([\d.]+)ns\s+\(logic ([\d.]+)ns.*?route ([\d.]+)ns",
                            block)
            if dpd:
                p.data_path_delay_ns, p.logic_delay_ns, p.route_delay_ns = map(float, dpd.groups())
            ll = re.search(r"Logic Levels:\s+(\d+)\s*(\(([^)]*)\))?", block)
            if ll:
                p.logic_levels = int(ll.group(1))
                p.logic_levels_detail = ll.group(3) or ""
            ts.worst_setup_path = p
    return ts


# --------------------------------------------------------------------------
# Power
# --------------------------------------------------------------------------

@dataclass
class PowerSummary:
    total_w: float | None = None
    dynamic_w: float | None = None
    static_w: float | None = None
    junction_temp_c: float | None = None
    confidence: str = ""
    components: dict[str, str] = field(default_factory=dict)   # raw text, e.g. "<0.001"

    def to_dict(self) -> dict:
        return asdict(self)


def _pipe_rows(text: str) -> list[list[str]]:
    return [[c.strip() for c in line.strip().strip("|").split("|")]
            for line in text.splitlines() if line.strip().startswith("|")]


def parse_power_report(text: str) -> PowerSummary:
    ps = PowerSummary()
    summary = {}
    m = re.search(r"^1\. Summary\s*\n-+\s*$(.*?)^1\.1 ", text, re.S | re.M)
    for row in _pipe_rows(m.group(1) if m else text):
        if len(row) >= 2:
            summary[row[0]] = row[1]
    ps.total_w = _num(summary.get("Total On-Chip Power (W)"))
    ps.dynamic_w = _num(summary.get("Dynamic (W)"))
    ps.static_w = _num(summary.get("Device Static (W)"))
    ps.junction_temp_c = _num(summary.get("Junction Temperature (C)"))
    ps.confidence = summary.get("Confidence Level", "")

    m = re.search(r"^1\.1 On-Chip Components\s*\n-+\s*$(.*?)^1\.2 ", text, re.S | re.M)
    if m:
        for row in _pipe_rows(m.group(1)):
            if len(row) >= 2 and row[0] not in ("On-Chip",) and not row[0].startswith("-"):
                ps.components[row[0]] = row[1]
    return ps


# --------------------------------------------------------------------------
# Utilization
# --------------------------------------------------------------------------

@dataclass
class Utilization:
    resources: dict[str, dict] = field(default_factory=dict)   # name -> {used, available, util_pct}

    def to_dict(self) -> dict:
        return asdict(self)


_UTIL_KEYS = ("Slice LUTs", "LUT as Logic", "LUT as Memory", "Slice Registers", "F7 Muxes",
              "F8 Muxes", "Block RAM Tile", "DSPs", "Bonded IOB", "BUFGCTRL", "CLB LUTs",
              "CLB Registers")


def parse_utilization_report(text: str) -> Utilization:
    u = Utilization()
    for row in _pipe_rows(text):
        name = re.sub(r"\*$", "", row[0]).strip()
        if name in _UTIL_KEYS and name not in u.resources and len(row) >= 6:
            used, avail, pct = _num(row[1]), _num(row[-2]), _num(row[-1])
            u.resources[name] = {"used": int(used) if used is not None else None,
                                 "available": int(avail) if avail is not None else None,
                                 "util_pct": pct}
    return u


# --------------------------------------------------------------------------

@dataclass
class ImplReport:
    name: str
    part: str = ""
    timing: TimingSummary | None = None
    power: PowerSummary | None = None
    utilization: Utilization | None = None
    expect_timing: str = "met"     # "met" or "violated"

    @property
    def ok(self) -> bool:
        if self.timing is None or self.timing.setup_met is None:
            return True
        met = bool(self.timing.setup_met and self.timing.hold_met is not False)
        return met if self.expect_timing == "met" else not met

    def to_dict(self) -> dict:
        return {"name": self.name, "part": self.part, "expect_timing": self.expect_timing,
                "ok": self.ok,
                "timing": self.timing.to_dict() if self.timing else None,
                "power": self.power.to_dict() if self.power else None,
                "utilization": self.utilization.to_dict() if self.utilization else None}


def load_impl_report(name: str, timing: str | None = None, power: str | None = None,
                     utilization: str | None = None, part: str = "",
                     expect_timing: str = "met", **_ignored) -> ImplReport:
    def read(p):
        return Path(p).read_text(encoding="utf-8", errors="replace") if p else None

    t, p, u = read(timing), read(power), read(utilization)
    return ImplReport(name=name, part=part, expect_timing=expect_timing,
                      timing=parse_timing_summary(t) if t else None,
                      power=parse_power_report(p) if p else None,
                      utilization=parse_utilization_report(u) if u else None)
