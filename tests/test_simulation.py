"""End-to-end: generate benches and run them in a real simulator.

Skipped when neither Vivado xsim nor Icarus Verilog is installed. CI installs
Icarus; locally, Vivado's xsim is used if it is on PATH (or VIVADO_BIN is set).
"""

import pytest

from rtlverify.pipeline import DutConfig, run_dut
from rtlverify.sim import IcarusSimulator, XsimSimulator

from conftest import EXAMPLES

SIMS = [s for s in (IcarusSimulator(), XsimSimulator()) if s.available()]
pytestmark = pytest.mark.skipif(not SIMS, reason="no simulator installed")


def rtl(*parts):
    return str(EXAMPLES.joinpath("rtl", *parts))


def spec(name):
    return str(EXAMPLES / "specs" / f"{name}.json")


CASES = [
    ("alu", [rtl("alu.sv")], spec("alu"), "pass", "PASS"),
    ("sync_fifo", [rtl("sync_fifo.sv")], spec("sync_fifo"), "pass", "PASS"),
    ("uart_tx", [rtl("uart_tx.sv")], spec("uart_tx"), "pass", "PASS"),
    ("fifo_bug", [rtl("bugs", "sync_fifo_full_off_by_one.sv")], spec("sync_fifo"), "fail", "FAIL"),
    ("alu_bug", [rtl("bugs", "alu_sra_logical.sv")], spec("alu"), "fail", "FAIL"),
]


@pytest.fixture(params=SIMS, ids=lambda s: s.name)
def simulator(request):
    return request.param


@pytest.mark.parametrize("name,sources,spec_path,expect,status", CASES, ids=[c[0] for c in CASES])
def test_reference_benches(simulator, tmp_path, name, sources, spec_path, expect, status):
    cfg = DutConfig(name=name, rtl=sources, spec=spec_path, seeds=[3], expect=expect)
    run = run_dut(cfg, tmp_path, simulator)
    assert run.error is None, run.error
    assert run.status == status, run.runs[0].log if run.runs else run.error
    assert run.verdict == "OK"
    r = run.runs[0].result
    assert r.checks > 1000 and r.seed == 3
    if status == "FAIL":
        assert r.signatures and r.signatures[0].category == "mismatch"


def test_bug_signatures(simulator, tmp_path):
    cfg = DutConfig(name="alu_bug", rtl=[rtl("bugs", "alu_sra_logical.sv")], spec=spec("alu"),
                    expect="fail")
    r = run_dut(cfg, tmp_path, simulator).runs[0].result
    assert [s.key for s in r.signatures] == ["equal:y"]
    failing = {t.name for t in r.tests if t.errors}
    assert "random_shifts" in failing and "illegal_ops" not in failing


def test_offline_smoke_bench(simulator, tmp_path):
    cfg = DutConfig(name="smoke", rtl=[rtl("sync_fifo.sv")], backend="offline")
    run = run_dut(cfg, tmp_path, simulator)
    assert run.status == "PASS", run.runs[0].log
    assert run.spec_generator == "offline"
