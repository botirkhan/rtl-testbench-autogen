"""Write regression results as JSON, Markdown and JUnit XML."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from .logparse import SimLogResult
from .reports import ImplReport


def _fmt(v, unit="", nd=3):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.{nd}f}{unit}"
    return f"{v}{unit}"


def sim_result_markdown(r: SimLogResult, title: str = "") -> str:
    L = []
    if title:
        L += [f"### {title}", ""]
    L.append(f"**{r.status}**: {r.checks} checks, {r.errors} errors, {r.cycles} cycles"
             + (f", seed {r.seed}" if r.seed is not None else ""))
    L.append("")
    if r.tests:
        L += ["| Test | Result |", "|---|---|"]
        for t in r.tests:
            res = "did not finish" if t.errors is None else ("pass" if t.errors == 0
                                                              else f"{t.errors} errors")
            L.append(f"| `{t.name}` | {res} |")
        L.append("")
    if r.signatures:
        L += ["Failure signatures:", "", "| ID | Category | Signature | Hits | Tests | First occurrence |",
              "|---|---|---|---|---|---|"]
        for s in r.signatures:
            f = s.first
            if "cycle" in f:
                first = (f"t={f['time']} cycle {f['cycle']}: expected {f['expected']}, "
                         f"got {f['actual']}")
            else:
                first = f.get("text") or f.get("note") or f.get("line", "")
                if f.get("file"):
                    first = f"{f['file']}:{f.get('line')}: {first}"
            L.append(f"| `{s.id}` | {s.category} | `{s.key}` | {s.count} | "
                     f"{', '.join(s.tests) or '-'} | {first} |")
        L.append("")
    if r.coverage:
        holes = r.coverage_holes
        L.append(f"Coverage: {len(r.coverage) - len(holes)}/{len(r.coverage)} points hit"
                 + (f"; holes: {', '.join(f'`{h}`' for h in holes)}" if holes else ""))
        L.append("")
    return "\n".join(L)


def impl_markdown(reports: list[ImplReport]) -> str:
    if not reports:
        return ""
    L = ["## Implementation (Vivado)", "",
         "| Design | Clock | WNS | TNS | Failing EP | WHS | Fmax | Total P | Dynamic P | LUTs | FFs | Check |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in reports:
        t, p, u = r.timing, r.power, r.utilization
        clk = (f"{t.clocks[0].freq_mhz:.0f} MHz" if t and t.clocks and t.clocks[0].freq_mhz else "-")
        res = (u.resources if u else {})
        luts = res.get("Slice LUTs", res.get("CLB LUTs", {})).get("used")
        ffs = res.get("Slice Registers", res.get("CLB Registers", {})).get("used")
        expect = "met" if r.expect_timing == "met" else "violation expected"
        L.append(" | ".join([
            f"| `{r.name}`", clk,
            _fmt(t.wns_ns if t else None, " ns"), _fmt(t.tns_ns if t else None, " ns"),
            _fmt(t.tns_failing_endpoints if t else None),
            _fmt(t.whs_ns if t else None, " ns"),
            _fmt(t.fmax_mhz if t else None, " MHz", 1),
            _fmt(p.total_w if p else None, " W"), _fmt(p.dynamic_w if p else None, " W"),
            _fmt(luts), _fmt(ffs),
            f"{'OK' if r.ok else 'FAIL'} ({expect}) |"]))
    L.append("")
    for r in reports:
        if r.timing and r.timing.worst_setup_path:
            w = r.timing.worst_setup_path
            L.append(f"- `{r.name}` worst setup path ({w.status}, {w.slack_ns:+.3f} ns): "
                     f"`{w.source}` -> `{w.destination}`, {w.logic_levels} logic levels "
                     f"({w.logic_levels_detail}), data path {w.data_path_delay_ns} ns "
                     f"= {w.logic_delay_ns} logic + {w.route_delay_ns} route")
    L.append("")
    return "\n".join(L)


def regression_markdown(reg) -> str:
    L = ["# rtlverify regression report", "",
         f"Simulator: `{reg.simulator}`. Wall time: {reg.duration_s:.1f} s. "
         f"Overall: **{'PASS' if reg.ok else 'FAIL'}**", "",
         "## Simulation", "",
         "| DUT | Module | Spec | Seeds | Checks | Errors | Status | Expected | Verdict |",
         "|---|---|---|---|---|---|---|---|---|"]
    for d in reg.duts:
        checks = sum(r.result.checks for r in d.runs)
        errors = sum(r.result.errors for r in d.runs)
        seeds = ",".join(str(r.seed) for r in d.runs) or "-"
        L.append(f"| `{d.config.name}` | `{d.module}` | {d.spec_generator or '-'} | {seeds} | "
                 f"{checks} | {errors} | {d.status} | {d.config.expect} | **{d.verdict}** |")
    L.append("")
    for d in reg.duts:
        if d.error:
            L += [f"### {d.config.name}", "", f"Error: `{d.error}`", ""]
            continue
        for r in d.runs:
            if r.result.status != "PASS" or r.result.coverage_holes:
                L.append(sim_result_markdown(r.result, f"{d.config.name} (seed {r.seed})"))
    L.append(impl_markdown(reg.impl))
    return "\n".join(L)


def regression_junit(reg) -> str:
    suite = ET.Element("testsuite", name="rtlverify", tests="0", failures="0", errors="0",
                       time=f"{reg.duration_s:.2f}")
    n = fails = errs = 0
    for d in reg.duts:
        for r in d.runs or [None]:
            n += 1
            name = f"{d.config.name}.seed{r.seed}" if r else d.config.name
            case = ET.SubElement(suite, "testcase", classname=f"sim.{d.config.name}", name=name,
                                 time=f"{r.duration_s:.2f}" if r else "0")
            if d.error:
                errs += 1
                ET.SubElement(case, "error", message=d.error)
                continue
            if d.verdict != "OK":
                fails += 1
                sig = r.result.signatures[0].key if r.result.signatures else r.result.status
                ET.SubElement(case, "failure", message=f"{d.verdict}: {sig}").text = \
                    sim_result_markdown(r.result)
    for imp in reg.impl:
        n += 1
        case = ET.SubElement(suite, "testcase", classname="impl", name=imp.name, time="0")
        if not imp.ok:
            fails += 1
            ET.SubElement(case, "failure", message=f"timing expectation '{imp.expect_timing}' not met")
    suite.set("tests", str(n))
    suite.set("failures", str(fails))
    suite.set("errors", str(errs))
    ET.indent(suite)
    return ET.tostring(suite, encoding="unicode", xml_declaration=True) + "\n"


def write_reports(reg, out_dir: str | Path) -> dict[str, Path]:
    from .pipeline import regression_to_json
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {"json": out / "results.json", "markdown": out / "summary.md",
             "junit": out / "junit.xml"}
    paths["json"].write_text(regression_to_json(reg) + "\n", encoding="utf-8")
    paths["markdown"].write_text(regression_markdown(reg), encoding="utf-8")
    paths["junit"].write_text(regression_junit(reg), encoding="utf-8")
    return paths
