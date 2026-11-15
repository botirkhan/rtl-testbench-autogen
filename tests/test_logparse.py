from rtlverify.logparse import normalise, parse_sim_log, parse_sim_log_file

from conftest import DATA


def test_xsim_pass_log():
    r = parse_sim_log_file(DATA / "xsim_uart_pass.log")
    assert r.status == "PASS"
    assert (r.dut, r.errors, r.seed) == ("uart_tx", 0, 1)
    assert r.checks > 10000
    assert len(r.tests) == 6 and all(t.errors == 0 for t in r.tests)
    assert r.coverage["frame_done"] > 0 and r.coverage_holes == []
    assert r.signatures == []


def test_xsim_bug_log_signatures():
    r = parse_sim_log_file(DATA / "xsim_fifo_bug.log")
    assert r.status == "FAIL"
    assert r.errors == sum(c["errors"] for c in r.check_counts.values())
    keys = [s.key for s in r.signatures]
    # earliest divergence first: the off-by-one full flag at cycle 23
    assert keys[0] == "equal:full"
    assert r.signatures[0].first["cycle"] == 23
    assert set(keys) == {"equal:full", "equal:count", "equal:empty", "equal:rd_data"}
    # hit counts come from the bench's [CHECK] totals, not the printed lines
    count_sig = next(s for s in r.signatures if s.key == "equal:count")
    assert count_sig.count == r.check_counts["equal:count"]["errors"] > 10
    failing = {t.name for t in r.tests if t.errors}
    assert "fill_to_full" in failing and "reset_state" not in failing


def test_xsim_compile_error():
    r = parse_sim_log_file(DATA / "xsim_compile_error.log")
    assert r.status == "ERROR"
    assert r.failed_stage == "compile"
    first = r.signatures[0]
    assert first.category == "compile"
    assert first.key == "[VRFC 10-2989] 'm_tik' is not declared"
    assert first.first["line"] == 103 and first.first["file"] == "tb_uart_tx.sv"


def test_icarus_messages():
    log = (
        "#### rtlverify stage: compile\n"
        "build/tb_alu.sv:57: error: Unable to bind wire/reg/memory `exp_q' in `tb_alu'\n"
        "build/tb_alu.sv:12: syntax error\n"
        "rtl/alu.sv:3: warning: implicit definition of wire 'x'.\n"
        "rtl/alu.sv:24: sorry: constant selects in always_* processes are not currently supported\n"
    )
    r = parse_sim_log(log)
    assert r.status == "ERROR" and r.failed_stage == "compile"
    assert [m.severity for m in r.messages] == ["ERROR", "ERROR", "WARNING", "WARNING"]
    assert r.messages[0].line == 57
    assert {s.category for s in r.signatures} == {"compile"}


def test_timeout_and_unfinished_test():
    log = (
        "[TEST] start name=long_burst t=100\n"
        "[FATAL] TIMEOUT after 5000 cycles in test=long_burst\n"
        "[SUMMARY] dut=x checks=10 errors=0 cycles=5000 seed=3\n"
        "*** TEST FAILED ***\n"
    )
    r = parse_sim_log(log)
    assert r.status == "TIMEOUT"
    assert r.signatures[0].category == "timeout"
    assert r.tests[0].name == "long_burst" and r.tests[0].errors is None


def test_x_propagation_category():
    log = "[FAIL] t=50 cycle=5 test=t0 signal=q kind=known expected=known actual=0xx\n"
    r = parse_sim_log(log)
    assert r.signatures[0].category == "x_propagation"


def test_xsim_runtime_assertion():
    log = ("[TEST] start name=t1 t=0\n"
           "Error: overflow detected on port 7\n"
           "Time: 1250 ns  Iteration: 0  Process: /tb/chk  File: tb.sv Line: 40\n")
    r = parse_sim_log(log)
    assert r.signatures[0].category == "assertion"
    assert r.signatures[0].key == "overflow detected on port <N>"
    assert "(at 1250 ns)" in r.messages[0].text


def test_normalise_strips_volatile_tokens():
    a = normalise("mismatch at 1250 ns: got 0xdead in C:\\work\\run1\\tb.sv, 8'hff")
    b = normalise("mismatch at 99 ns: got 0xbeef in /tmp/x/tb.sv, 8'h00")
    assert a == b == "mismatch at <TIME>: got <HEX> in tb.sv, <LIT>"
