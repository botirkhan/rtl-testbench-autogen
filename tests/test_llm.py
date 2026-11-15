"""Claude backend and the compile-repair loop, with the API replaced by a fake."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rtlverify.llm import BackendError, ClaudeBackend
from rtlverify.pipeline import DutConfig, run_dut
from rtlverify.sim import SimResult
from rtlverify.sv_parser import parse_file

from conftest import DATA, EXAMPLES

anthropic = pytest.importorskip("anthropic")

UART_SPEC = json.loads((EXAMPLES / "specs" / "uart_tx.json").read_text())


def _response(payload, stop_reason="end_turn"):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""),
                 SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=1200, output_tokens=3400),
        stop_reason=stop_reason, model="claude-opus-5-5")


class FakeStream:
    def __init__(self, response):
        self.response = response

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.response


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        self.calls.append(copy.deepcopy({k: v for k, v in kwargs.items() if k != "messages"})
                          | {"messages": list(kwargs["messages"])})
        return FakeStream(self.responses.pop(0))


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    b = ClaudeBackend(verbose=False)
    return b


def uart():
    path = EXAMPLES / "rtl" / "uart_tx.sv"
    return parse_file(path), path.read_text()


def test_generate_sends_schema_and_returns_spec(backend):
    backend.client = FakeClient([_response(UART_SPEC)])
    iface, rtl = uart()
    spec = backend.generate(iface, rtl)
    assert spec.module == "uart_tx" and spec.generator == "claude:claude-opus-5-5"
    call = backend.client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default"
    user = call["messages"][0]["content"]
    assert "<rtl" in user and "module uart_tx" in user and '"clock": "clk"' in user
    assert backend.usage == {"input_tokens": 1200, "output_tokens": 3400}


def test_invalid_spec_triggers_repair_turn(backend):
    bad = copy.deepcopy(UART_SPEC)
    bad["checks"].append({"signal": "tx_start", "kind": "equal", "when": "1"})
    backend.client = FakeClient([_response(bad), _response(UART_SPEC)])
    iface, rtl = uart()
    spec = backend.generate(iface, rtl)
    assert len(backend.client.calls) == 2
    second = backend.client.calls[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    # the assistant turn is replayed with its full content (thinking block included)
    assert second[1]["content"][0].type == "thinking"
    assert "tx_start" in second[2]["content"] and "not an output" in second[2]["content"]
    assert all(c.signal != "tx_start" for c in spec.checks)


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_bad_stop_reasons_raise(backend, stop):
    backend.client = FakeClient([_response(UART_SPEC, stop_reason=stop)])
    with pytest.raises(BackendError):
        backend.generate(*uart())


def test_non_json_raises(backend):
    backend.client = FakeClient([_response("not json")])
    with pytest.raises(BackendError):
        backend.generate(*uart())


class FakeSimulator:
    """First run fails to compile (real xsim log), later runs pass."""

    name = "fake"

    def __init__(self):
        self.runs = 0

    def run(self, sources, top, log_dir, plusargs=None, timeout_s=600.0):
        self.runs += 1
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        src = "xsim_compile_error.log" if self.runs == 1 else "xsim_uart_pass.log"
        (log_dir / "sim.log").write_text((DATA / src).read_text())
        failed = "compile" if self.runs == 1 else None
        return SimResult("fake", top, log_dir / "sim.log", ok=failed is None, failed_stage=failed)


def test_pipeline_repairs_compile_errors(backend, tmp_path):
    backend.client = FakeClient([_response(UART_SPEC), _response(UART_SPEC)])
    sim = FakeSimulator()
    cfg = DutConfig(name="uart", rtl=[str(EXAMPLES / "rtl" / "uart_tx.sv")], backend="claude")
    run = run_dut(cfg, tmp_path, sim, backend=backend)
    assert run.repairs == 1 and sim.runs == 2
    assert run.status == "PASS" and run.verdict == "OK"
    feedback = backend.client.calls[1]["messages"][-1]["content"]
    assert "failed to compile" in feedback and "'m_tik' is not declared" in feedback
    assert (tmp_path / "uart" / "tb_uart_tx.sv").exists()
    assert (tmp_path / "uart" / "test_plan.md").exists()
