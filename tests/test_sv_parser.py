import pytest

from rtlverify.sv_parser import ParseError, eval_const, parse_file, parse_module

from conftest import EXAMPLES


def test_alu_interface():
    i = parse_file(EXAMPLES / "rtl" / "alu.sv")
    assert i.name == "alu"
    assert [(p.name, p.value) for p in i.params] == [("WIDTH", 32)]
    assert [(p.name, p.direction, p.width) for p in i.ports] == [
        ("op", "input", 4), ("a", "input", 32), ("b", "input", 32),
        ("y", "output", 32), ("zero", "output", 1)]
    assert i.clock is None and i.reset is None


def test_fifo_clock_reset_and_clog2_width():
    i = parse_file(EXAMPLES / "rtl" / "sync_fifo.sv")
    assert (i.clock, i.reset, i.reset_active_low, i.reset_async) == ("clk", "rst_n", True, True)
    count = i.port("count")
    assert count.range == "$clog2(DEPTH):0"
    assert count.width == 5            # clog2(16) + 1


def test_uart_sync_active_high_reset():
    i = parse_file(EXAMPLES / "rtl" / "uart_tx.sv")
    assert (i.reset, i.reset_active_low, i.reset_async) == ("rst", False, False)
    assert [p.name for p in i.outputs] == ["tx", "busy", "done"]


def test_non_ansi_ports_and_comments():
    src = """
    // a comment with module fake(input x);
    module legacy (clk, d, q);
      parameter N = 4;  /* block
                           comment */
      input clk;
      input [N-1:0] d;
      output reg [N-1:0] q;
      always @(posedge clk) q <= d;
    endmodule
    """
    i = parse_module(src)
    assert i.name == "legacy"
    assert [(p.name, p.direction, p.width) for p in i.ports] == [
        ("clk", "input", 1), ("d", "input", 4), ("q", "output", 4)]
    assert i.clock == "clk"


def test_shared_direction_and_signed():
    i = parse_module("module m (input logic signed [7:0] a, b, output logic [15:0] p); endmodule")
    assert [(p.name, p.signed, p.width) for p in i.ports] == [
        ("a", True, 8), ("b", True, 8), ("p", False, 16)]


def test_select_module_by_name():
    src = "module a(input x); endmodule\nmodule b(input y, output z); endmodule"
    assert parse_module(src, "b").name == "b"
    with pytest.raises(ParseError):
        parse_module(src, "c")


@pytest.mark.parametrize("expr,env,value", [
    ("WIDTH-1", {"WIDTH": 32}, 31),
    ("$clog2(DEPTH)", {"DEPTH": 17}, 5),
    ("8'hFF + 1", {}, 256),
    ("(A*B)/2", {"A": 3, "B": 4}, 6),
    ("1 << 4", {}, 16),
])
def test_eval_const(expr, env, value):
    assert eval_const(expr, env) == value


def test_eval_const_rejects_unknown():
    with pytest.raises(ParseError):
        eval_const("FOO + 1", {})
