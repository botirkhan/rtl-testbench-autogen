import pytest

from rtlverify.reports import (load_impl_report, parse_power_report, parse_timing_summary,
                               parse_utilization_report)

from conftest import EXAMPLES

REPORTS = EXAMPLES / "reports"


def read(*parts):
    return (REPORTS.joinpath(*parts)).read_text(encoding="utf-8")


def test_timing_met_uart():
    t = parse_timing_summary(read("uart_tx", "timing_summary.rpt"))
    assert t.wns_ns == pytest.approx(0.815)
    assert t.tns_ns == 0.0 and t.tns_failing_endpoints == 0 and t.tns_total_endpoints == 35
    assert t.whs_ns == pytest.approx(0.205)
    assert t.setup_met and t.hold_met and t.constraints_met is True
    assert t.clocks[0].name == "clk" and t.clocks[0].period_ns == 4.0
    assert t.fmax_mhz == pytest.approx(1000 / (4.0 - 0.815), abs=0.1)
    p = t.worst_setup_path
    assert p.status == "MET" and p.logic_levels == 3
    assert p.data_path_delay_ns == pytest.approx(p.logic_delay_ns + p.route_delay_ns, abs=1e-3)


def test_timing_violated_fifo():
    t = parse_timing_summary(read("sync_fifo", "timing_summary.rpt"))
    assert t.wns_ns < 0 and t.tns_ns < 0 and t.tns_failing_endpoints > 0
    assert t.setup_met is False and t.constraints_met is False
    assert t.worst_setup_path.status == "VIOLATED"
    assert t.worst_setup_path.slack_ns == pytest.approx(t.wns_ns)
    assert t.fmax_mhz < t.clocks[0].freq_mhz


def test_power():
    p = parse_power_report(read("uart_tx", "power.rpt"))
    assert p.total_w == pytest.approx(0.085)
    assert p.static_w == pytest.approx(0.084)
    assert p.dynamic_w == pytest.approx(0.001)
    assert p.confidence == "Medium"
    assert p.components["Clocks"] == "<0.001"
    assert "Static Power" in p.components


def test_utilization():
    u = parse_utilization_report(read("sync_fifo", "utilization.rpt"))
    luts = u.resources["Slice LUTs"]
    assert luts["used"] > 0 and luts["available"] == 63400
    assert u.resources["Slice Registers"]["used"] > u.resources["Slice LUTs"]["used"]


def test_expectation_logic():
    met = load_impl_report("u", timing=str(REPORTS / "uart_tx" / "timing_summary.rpt"))
    bad = load_impl_report("f", timing=str(REPORTS / "sync_fifo" / "timing_summary.rpt"))
    assert met.ok and not bad.ok
    bad.expect_timing = "violated"
    assert bad.ok


def test_missing_sections_are_none():
    t = parse_timing_summary("nothing useful here")
    assert t.wns_ns is None and t.fmax_mhz is None and t.setup_met is None
    assert parse_power_report("").total_w is None
