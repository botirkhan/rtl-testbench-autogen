import json

import pytest

from rtlverify.llm import OfflineBackend
from rtlverify.spec import SPEC_SCHEMA, SpecError, TestSpec, validate
from rtlverify.sv_parser import parse_file
from rtlverify.tbgen import generate_test_plan, generate_testbench

from conftest import EXAMPLES

DUTS = ["alu", "sync_fifo", "uart_tx"]


def load(name):
    return parse_file(EXAMPLES / "rtl" / f"{name}.sv"), TestSpec.load(EXAMPLES / "specs" / f"{name}.json")


@pytest.mark.parametrize("name", DUTS)
def test_reference_specs_validate(name):
    iface, spec = load(name)
    assert validate(spec, iface) == []


@pytest.mark.parametrize("name", DUTS)
def test_spec_json_roundtrip(name):
    _, spec = load(name)
    again = TestSpec.from_dict(json.loads(spec.to_json()))
    assert again == spec


@pytest.mark.parametrize("name", DUTS)
def test_testbench_structure(name):
    iface, spec = load(name)
    tb = generate_testbench(spec, iface)
    assert f"module tb_{name};" in tb and tb.rstrip().endswith("endmodule")
    assert tb.count("begin") >= tb.count("end ") // 2
    # every port is wired, every equality check has an expected variable
    for p in iface.ports:
        assert f".{p.name}({p.name})" in tb
    for c in spec.checks:
        assert f"signal={c.signal} kind={c.kind}" in tb
        if c.kind == "equal":
            assert f"exp_{c.signal};" in tb
    for t in spec.tests:
        assert f'cur_test = "{t.name}"' in tb
    for cv in spec.coverage:
        assert f"cov_{cv.name}++" in tb
    assert "*** TEST PASSED ***" in tb and "[SUMMARY]" in tb


def test_parameter_override_and_reset_polarity():
    iface, spec = load("sync_fifo")
    tb = generate_testbench(spec, iface)
    assert "localparam int DEPTH = 16;" in tb
    assert "rst_n = 1'b0;" in tb and "rst_n = 1'b1;" in tb
    assert "if ((rst_n == 1'b0)) model_reset();" in tb


def test_combinational_dut_gets_internal_clock():
    iface, spec = load("alu")
    tb = generate_testbench(spec, iface)
    assert "logic tb_clk;" in tb
    assert "always #(CLK_PERIOD / 2.0) tb_clk = ~tb_clk;" in tb


def test_testbench_is_deterministic():
    iface, spec = load("uart_tx")
    assert generate_testbench(spec, iface) == generate_testbench(spec, iface)


def test_validation_catches_bad_specs():
    iface, spec = load("sync_fifo")
    spec.checks.append(type(spec.checks[0])(signal="wr_en"))
    spec.tests[0].steps[0].drive.append(type(spec.tests[1].steps[0].drive[0])("full", "1"))
    spec.tests[0].name = "bad name"
    problems = validate(spec, iface)
    assert any("not an output" in p for p in problems)
    assert any("drives output 'full'" in p for p in problems)
    assert any("not a valid identifier" in p for p in problems)
    with pytest.raises(SpecError):
        generate_testbench(spec, iface)


def test_validation_needs_model_for_equality():
    iface, spec = load("alu")
    spec.model.outputs = ""
    assert any("model.outputs" in p for p in validate(spec, iface))


@pytest.mark.parametrize("name", DUTS)
def test_offline_backend_produces_valid_smoke_spec(name):
    iface, _ = load(name)
    spec = OfflineBackend(random_cycles=100).generate(iface)
    assert validate(spec, iface) == []
    assert all(c.kind == "known" for c in spec.checks)
    assert {c.signal for c in spec.checks} == {p.name for p in iface.outputs}
    generate_testbench(spec, iface)


def test_test_plan_lists_tests_and_plan():
    iface, spec = load("sync_fifo")
    md = generate_test_plan(spec, iface)
    assert "# Test specification: `sync_fifo`" in md
    for t in spec.tests:
        assert f"`{t.name}`" in md
    assert "FIFO-3" in md


def _walk_schema(node, path="$"):
    if isinstance(node, dict):
        if node.get("type") == "object":
            assert node.get("additionalProperties") is False, path
            assert set(node["required"]) == set(node["properties"]), path
        for k, v in node.items():
            _walk_schema(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk_schema(v, f"{path}[{i}]")


def test_schema_is_closed_for_structured_outputs():
    _walk_schema(SPEC_SCHEMA)
    # every top-level spec field the generator reads is requested from the model
    assert {"module", "model", "checks", "tests", "coverage", "plan"} <= set(SPEC_SCHEMA["required"])
