"""Test specification: the contract between the spec author and the generator.

A spec is plain JSON. It is what Claude returns (constrained by SPEC_SCHEMA
through structured outputs), what the offline backend synthesises, and what
a human can write or edit by hand. The testbench generator consumes only this.

Every SystemVerilog fragment in a spec runs inside the generated testbench
module, where each DUT port is a TB variable of the same name and each
checked output `x` has a matching `exp_x` variable for the reference model.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .sv_parser import ModuleInterface

SPEC_VERSION = 1


@dataclass
class Assign:
    signal: str
    value: str  # SystemVerilog expression


@dataclass
class Step:
    drive: list[Assign] = field(default_factory=list)
    repeat: int = 1
    comment: str = ""


@dataclass
class TestCase:
    __test__ = False  # not a pytest class
    name: str
    description: str = ""
    steps: list[Step] = field(default_factory=list)


@dataclass
class Check:
    signal: str
    kind: str = "equal"   # "equal": DUT == exp_<signal>; "known": no X/Z
    when: str = "1"       # SV condition; check is skipped when false


@dataclass
class Cover:
    name: str
    expr: str


@dataclass
class PlanItem:
    id: str
    feature: str
    tests: list[str] = field(default_factory=list)


@dataclass
class Model:
    """Cycle-based reference model, as SystemVerilog fragments.

    state:   declarations at TB module scope (model registers, memories)
    reset:   statements run when reset is applied
    outputs: statements computing exp_<out> from model state and current inputs
    clock:   statements run at each active clock edge (next-state update)
    """
    state: str = ""
    reset: str = ""
    outputs: str = ""
    clock: str = ""


@dataclass
class Param:
    name: str
    value: str


@dataclass
class Clock:
    name: str
    period_ns: float = 10.0


@dataclass
class Reset:
    name: str
    active_low: bool = False
    cycles: int = 4


@dataclass
class TestSpec:
    __test__ = False  # not a pytest class
    module: str
    description: str = ""
    parameters: list[Param] = field(default_factory=list)
    clock: Clock | None = None
    reset: Reset | None = None
    model: Model = field(default_factory=Model)
    checks: list[Check] = field(default_factory=list)
    tests: list[TestCase] = field(default_factory=list)
    coverage: list[Cover] = field(default_factory=list)
    plan: list[PlanItem] = field(default_factory=list)
    timeout_cycles: int = 100000
    generator: str = "manual"
    version: int = SPEC_VERSION

    # ------------------------------------------------------------------ io
    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict) -> "TestSpec":
        def lst(key, typ):
            return [typ(**x) for x in d.get(key) or []]

        tests = []
        for t in d.get("tests") or []:
            steps = []
            for s in t.get("steps") or []:
                steps.append(Step(drive=[Assign(**a) for a in s.get("drive") or []],
                                  repeat=int(s.get("repeat", 1)),
                                  comment=s.get("comment", "")))
            tests.append(TestCase(name=t["name"], description=t.get("description", ""),
                                  steps=steps))
        return cls(
            module=d["module"],
            description=d.get("description", ""),
            parameters=lst("parameters", Param),
            clock=Clock(**d["clock"]) if d.get("clock") else None,
            reset=Reset(**d["reset"]) if d.get("reset") else None,
            model=Model(**(d.get("model") or {})),
            checks=lst("checks", Check),
            tests=tests,
            coverage=lst("coverage", Cover),
            plan=lst("plan", PlanItem),
            timeout_cycles=int(d.get("timeout_cycles", 100000)),
            generator=d.get("generator", "manual"),
            version=int(d.get("version", SPEC_VERSION)),
        )

    @classmethod
    def load(cls, path: str | Path) -> "TestSpec":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @property
    def total_cycles(self) -> int:
        return sum(s.repeat for t in self.tests for s in t.steps)


class SpecError(ValueError):
    """The spec is inconsistent with the module interface."""


_IDENT = re.compile(r"^[A-Za-z_]\w*$")


def validate(spec: TestSpec, iface: ModuleInterface) -> list[str]:
    """Return a list of problems (empty when the spec is usable)."""
    problems: list[str] = []
    names = {p.name: p for p in iface.ports}
    inputs = {p.name for p in iface.inputs}
    outputs = {p.name for p in iface.outputs}
    params = {p.name for p in iface.params}

    if spec.module != iface.name:
        problems.append(f"spec is for module '{spec.module}' but RTL defines '{iface.name}'")
    for p in spec.parameters:
        if p.name not in params:
            problems.append(f"unknown parameter '{p.name}'")
    if spec.clock and spec.clock.name not in inputs:
        problems.append(f"clock '{spec.clock.name}' is not an input port")
    if spec.reset and spec.reset.name not in inputs:
        problems.append(f"reset '{spec.reset.name}' is not an input port")
    if iface.clock and not spec.clock:
        problems.append(f"module has clock '{iface.clock}' but spec has no clock")
    if not spec.checks:
        problems.append("spec has no checks; the testbench would not be self-checking")
    for c in spec.checks:
        if c.signal not in outputs:
            problems.append(f"check on '{c.signal}', which is not an output port")
        if c.kind not in ("equal", "known"):
            problems.append(f"check on '{c.signal}' has unknown kind '{c.kind}'")
    control = {spec.clock.name if spec.clock else None, spec.reset.name if spec.reset else None}
    for t in spec.tests:
        if not _IDENT.match(t.name):
            problems.append(f"test name '{t.name}' is not a valid identifier")
        for s in t.steps:
            if s.repeat < 1:
                problems.append(f"test '{t.name}': repeat must be >= 1")
            for a in s.drive:
                if a.signal not in names:
                    problems.append(f"test '{t.name}' drives unknown signal '{a.signal}'")
                elif a.signal not in inputs:
                    problems.append(f"test '{t.name}' drives output '{a.signal}'")
                elif a.signal in control and a.signal != (spec.reset.name if spec.reset else None):
                    problems.append(f"test '{t.name}' drives the clock '{a.signal}'")
    if not spec.tests:
        problems.append("spec has no tests")
    for cv in spec.coverage:
        if not _IDENT.match(cv.name):
            problems.append(f"cover point name '{cv.name}' is not a valid identifier")
    if any(c.kind == "equal" for c in spec.checks) and not spec.model.outputs.strip():
        problems.append("equality checks need model.outputs to assign exp_<signal>")
    return problems


def check(spec: TestSpec, iface: ModuleInterface) -> None:
    problems = validate(spec, iface)
    if problems:
        raise SpecError("; ".join(problems))


# JSON Schema handed to Claude via structured outputs. Every object closes with
# additionalProperties: false and lists all keys as required, as the API needs.
def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props,
            "required": required if required is not None else list(props),
            "additionalProperties": False}


_STR = {"type": "string"}
_INT = {"type": "integer"}

SPEC_SCHEMA: dict = _obj({
    "module": _STR,
    "description": _STR,
    "parameters": {"type": "array", "items": _obj({"name": _STR, "value": _STR})},
    "clock": {"anyOf": [_obj({"name": _STR, "period_ns": {"type": "number"}}), {"type": "null"}]},
    "reset": {"anyOf": [_obj({"name": _STR, "active_low": {"type": "boolean"}, "cycles": _INT}),
                        {"type": "null"}]},
    "model": _obj({"state": _STR, "reset": _STR, "outputs": _STR, "clock": _STR}),
    "checks": {"type": "array", "items": _obj({
        "signal": _STR, "kind": {"type": "string", "enum": ["equal", "known"]}, "when": _STR})},
    "tests": {"type": "array", "items": _obj({
        "name": _STR, "description": _STR,
        "steps": {"type": "array", "items": _obj({
            "drive": {"type": "array", "items": _obj({"signal": _STR, "value": _STR})},
            "repeat": _INT, "comment": _STR})}})},
    "coverage": {"type": "array", "items": _obj({"name": _STR, "expr": _STR})},
    "plan": {"type": "array", "items": _obj({
        "id": _STR, "feature": _STR, "tests": {"type": "array", "items": _STR}})},
    "timeout_cycles": _INT,
})
