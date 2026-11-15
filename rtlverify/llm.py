"""Spec backends: where a TestSpec comes from.

    claude   Claude reads the RTL + parsed interface and returns a TestSpec as
             JSON constrained by SPEC_SCHEMA (structured outputs). Problems
             found by validation or by the simulator's compile step are sent
             back in the same conversation for repair.
    offline  Deterministic, no network: X/Z checks on every output, reset
             and random stimulus, toggle coverage. A smoke bench.
    fixture  Load a stored spec (examples/specs/<module>.json); used by CI.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .spec import (SPEC_SCHEMA, Assign, Check, Clock, Cover, PlanItem, Reset, Step,
                   TestCase, TestSpec, validate)
from .sv_parser import ModuleInterface

DEFAULT_MODEL = os.environ.get("RTLVERIFY_MODEL", "claude-opus-5-5")


class BackendError(RuntimeError):
    pass


class SpecBackend:
    name = "base"
    can_repair = False

    def generate(self, iface: ModuleInterface, rtl: str, notes: str = "") -> TestSpec:
        raise NotImplementedError

    def repair(self, spec: TestSpec, feedback: str) -> TestSpec:
        raise BackendError(f"backend '{self.name}' cannot repair specs")


# --------------------------------------------------------------------------
# Claude
# --------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a senior design-verification engineer. Given a SystemVerilog module, you write a test \
specification from which a tool generates a self-checking testbench. Return only the JSON object \
described by the response schema.

How the generated testbench works:
- Every DUT port is a testbench variable with the same name. Inputs are driven by your test steps; \
outputs are read from the DUT.
- For every output you check with kind "equal", the bench declares exp_<output> with the same \
width. Your reference model must assign it.
- Cycle protocol. At each falling clock edge the bench first runs model.outputs and compares, \
then applies the next step's drive assignments. At each rising edge the DUT updates and the bench \
runs model.clock, or model.reset while reset is asserted. model.reset also runs once at time 0. \
So model.clock sees the inputs that the DUT samples on that edge, and model.outputs must compute \
what the DUT shows half a cycle after the edge: registered outputs from model state, combinational \
outputs from model state plus current inputs.
- Combinational modules (no clock) get an internal sequencing clock; leave clock and reset null \
and put the whole model in model.outputs.
- A step holds its drive assignments for `repeat` cycles; values persist until reassigned, and \
expressions are re-evaluated every cycle, so "$urandom" gives fresh data each cycle. Inputs start \
at 0. Drive the reset input from steps only to test mid-run reset.

Rules for the SystemVerilog fragments (they must compile in both Vivado xsim and Icarus Verilog \
with -g2012):
- model.state holds module-scope declarations only (int, bit, logic vectors, fixed-size unpacked \
arrays). No classes, queues, dynamic or associative arrays, randomize(), or assertions.
- model.reset / outputs / clock are statement lists run inside a task. Declare local variables \
only at the very top of the fragment.
- Use blocking assignments. Use $urandom and $urandom_range(min, max) for random stimulus; use \
concatenations of $urandom for inputs wider than 32 bits.
- Module parameters are available as localparams with the same names.

What a good spec contains:
- An independent reference model of the *intended* behaviour, inferred from names, comments and \
conventions. Do not transcribe the RTL's implementation; a model that copies the RTL cannot catch \
its bugs. Where the RTL and the evident intent disagree, model the intent.
- Checks on every output. Use `when` only where an output is legitimately undefined (for example \
data that is valid only with a valid flag).
- Directed tests for reset, boundaries and corner cases (full/empty, overflow, wraparound, min/max \
values, back-to-back operations, mid-operation reset) and constrained-random tests with thousands \
of cycles that bias toward interesting states.
- Coverage points (boolean SV expressions over ports) for the corner cases you intend to reach.
- A verification plan mapping each feature to the tests that exercise it.
- Test and cover-point names must be valid SystemVerilog identifiers. Keep timeout_cycles above \
the total number of stimulus cycles.
"""


def _user_prompt(iface: ModuleInterface, rtl: str, notes: str) -> str:
    parts = [
        "Write the test specification for this module.",
        f"<interface>\n{json.dumps(iface.to_dict(), indent=2)}\n</interface>",
        f"<rtl file=\"{Path(iface.source).name if iface.source else iface.name + '.sv'}\">\n{rtl}\n</rtl>",
    ]
    if notes.strip():
        parts.append(f"<design_notes>\n{notes}\n</design_notes>")
    return "\n\n".join(parts)


class ClaudeBackend(SpecBackend):
    name = "claude"
    can_repair = True

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "high", max_tokens: int = 64000,
                 verbose: bool = True):
        try:
            import anthropic  # noqa: F401
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise BackendError("the 'anthropic' package is required: pip install anthropic") from exc
        import anthropic
        self._anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.verbose = verbose
        self.messages: list[dict] = []
        self.iface: ModuleInterface | None = None
        self.usage = {"input_tokens": 0, "output_tokens": 0}

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(f"[claude] {msg}", file=sys.stderr)

    def _call(self) -> TestSpec:
        anthropic = self._anthropic
        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=self.max_tokens,
                system=SYSTEM_PROMPT,
                messages=self.messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort,
                               "format": {"type": "json_schema", "schema": SPEC_SCHEMA}},
                # On a safety decline the API re-runs the request on a fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                response = stream.get_final_message()
        except anthropic.AuthenticationError as exc:
            raise BackendError("Claude API authentication failed: set ANTHROPIC_API_KEY "
                               "or run `ant auth login`") from exc
        except anthropic.RateLimitError as exc:
            raise BackendError(f"Claude API rate limit: {exc.message}") from exc
        except anthropic.BadRequestError as exc:
            raise BackendError(f"Claude API rejected the request: {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            raise BackendError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise BackendError(f"cannot reach the Claude API: {exc}") from exc
        except TypeError as exc:
            # raised by the SDK when no API key, token or profile can be found
            if "authentication" not in str(exc):
                raise
            raise BackendError("no Claude API credentials: set ANTHROPIC_API_KEY or run "
                               "`ant auth login` (or use --backend offline)") from exc

        self.usage["input_tokens"] += response.usage.input_tokens
        self.usage["output_tokens"] += response.usage.output_tokens
        self._log(f"{response.model}: {response.usage.input_tokens} in / "
                  f"{response.usage.output_tokens} out tokens, stop={response.stop_reason}")
        if response.stop_reason == "refusal":
            raise BackendError("Claude declined to produce a spec for this input")
        if response.stop_reason == "max_tokens":
            raise BackendError("response hit max_tokens before the spec was complete")

        # keep the full content (thinking blocks included) for follow-up turns
        self.messages.append({"role": "assistant", "content": response.content})
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise BackendError("response contained no JSON text block")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BackendError(f"response was not valid JSON: {exc}") from exc
        data["generator"] = f"claude:{response.model}"
        return TestSpec.from_dict(data)

    def generate(self, iface: ModuleInterface, rtl: str, notes: str = "") -> TestSpec:
        self.iface = iface
        self.messages = [{"role": "user", "content": _user_prompt(iface, rtl, notes)}]
        self._log(f"requesting spec for '{iface.name}' from {self.model}")
        spec = self._call()
        problems = validate(spec, iface)
        if problems:
            self._log(f"spec failed validation ({len(problems)} problem(s)); asking for a fix")
            spec = self.repair(spec, "The spec failed validation:\n- " + "\n- ".join(problems))
        return spec

    def repair(self, spec: TestSpec, feedback: str) -> TestSpec:
        if not self.messages:
            raise BackendError("repair() called before generate()")
        self.messages.append({"role": "user", "content": (
            f"{feedback}\n\nReturn the complete corrected spec. Change only what is needed to fix "
            "these problems; keep the reference model's intended behaviour.")})
        return self._call()


# --------------------------------------------------------------------------
# Offline heuristic
# --------------------------------------------------------------------------

def _random_expr(width: int | None) -> str:
    if width is None or width <= 32:
        return "$urandom"
    words = (width + 31) // 32
    return "{" + ", ".join(["$urandom"] * words) + "}"


class OfflineBackend(SpecBackend):
    """Interface-only spec: no reference model, so checks are X/Z checks."""

    name = "offline"

    def __init__(self, random_cycles: int = 2000):
        self.random_cycles = random_cycles

    def generate(self, iface: ModuleInterface, rtl: str = "", notes: str = "") -> TestSpec:
        clock = Clock(iface.clock) if iface.clock else None
        reset = Reset(iface.reset, iface.reset_active_low, 4) if iface.reset else None
        data_inputs = [p for p in iface.inputs if p.name not in (iface.clock, iface.reset)]
        tests = [
            TestCase("all_zero", "Every data input held at 0",
                     [Step([Assign(p.name, "'0") for p in data_inputs], repeat=8)]),
            TestCase("all_ones", "Every data input held at all ones",
                     [Step([Assign(p.name, "'1") for p in data_inputs], repeat=8)]),
            TestCase("random", "Uniform random data on every input",
                     [Step([Assign(p.name, _random_expr(p.width)) for p in data_inputs],
                           repeat=self.random_cycles)]),
        ]
        if reset:
            on, off = ("1'b0", "1'b1") if reset.active_low else ("1'b1", "1'b0")
            tests.append(TestCase("reset_mid_run", "Reset pulse, then recovery with the last random inputs held", [
                Step([Assign(reset.name, on)], repeat=2),
                Step([Assign(reset.name, off)], repeat=50),
            ]))
        coverage = []
        for p in iface.outputs:
            if p.width == 1:
                coverage += [Cover(f"{p.name}_high", p.name), Cover(f"{p.name}_low", f"!{p.name}")]
        spec = TestSpec(
            module=iface.name,
            description="Interface-derived smoke bench: no reference model; every output is "
                        "checked for X/Z after reset under directed and random stimulus.",
            clock=clock,
            reset=reset,
            checks=[Check(p.name, "known") for p in iface.outputs],
            tests=tests,
            coverage=coverage,
            plan=[PlanItem("SMOKE-1", "Outputs are never X/Z after reset",
                           [t.name for t in tests])],
            generator="offline",
        )
        spec.timeout_cycles = spec.total_cycles * 2 + 1000
        return spec


class FixtureBackend(SpecBackend):
    name = "fixture"

    def __init__(self, spec_dir: str | Path = "examples/specs"):
        self.spec_dir = Path(spec_dir)

    def generate(self, iface: ModuleInterface, rtl: str = "", notes: str = "") -> TestSpec:
        path = self.spec_dir / f"{iface.name}.json"
        if not path.exists():
            raise BackendError(f"no stored spec for '{iface.name}' at {path}")
        return TestSpec.load(path)


def get_backend(name: str, **kwargs) -> SpecBackend:
    if name == "claude":
        return ClaudeBackend(**{k: v for k, v in kwargs.items()
                                if k in ("model", "effort", "max_tokens", "verbose")})
    if name == "offline":
        return OfflineBackend()
    if name == "fixture":
        return FixtureBackend(kwargs.get("spec_dir", "examples/specs"))
    raise ValueError(f"unknown backend '{name}' (choose claude, offline or fixture)")
