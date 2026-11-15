"""Extract the interface of a SystemVerilog/Verilog module.

This is not a full SystemVerilog front end. It is a careful, dependency-free
parser for the part of a module the testbench generator needs: the parameter
list, the port list (ANSI and non-ANSI style), port directions and packed
widths, plus clock/reset inference.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path


class ParseError(Exception):
    """Raised when a module header cannot be understood."""


@dataclass
class Param:
    name: str
    default: str               # expression text as written in the RTL
    value: int | None = None   # evaluated integer value, when possible
    kind: str = "parameter"    # "parameter" or "localparam"


@dataclass
class Port:
    name: str
    direction: str             # "input" | "output" | "inout"
    range: str = ""            # packed range text without brackets, e.g. "WIDTH-1:0"
    width: int | None = 1      # evaluated width with default parameter values
    signed: bool = False
    data_type: str = "logic"


@dataclass
class ModuleInterface:
    name: str
    params: list[Param] = field(default_factory=list)
    ports: list[Port] = field(default_factory=list)
    clock: str | None = None
    reset: str | None = None
    reset_active_low: bool = False
    reset_async: bool = False
    source: str | None = None

    @property
    def inputs(self) -> list[Port]:
        return [p for p in self.ports if p.direction == "input"]

    @property
    def outputs(self) -> list[Port]:
        return [p for p in self.ports if p.direction == "output"]

    def port(self, name: str) -> Port:
        for p in self.ports:
            if p.name == name:
                return p
        raise KeyError(name)

    def param_values(self) -> dict[str, int]:
        return {p.name: p.value for p in self.params if p.value is not None}

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------
# Lexical helpers
# --------------------------------------------------------------------------

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"//[^\n]*")
_ATTRIBUTE = re.compile(r"\(\*.*?\*\)", re.S)


def strip_comments(text: str) -> str:
    text = _BLOCK_COMMENT.sub(" ", text)
    text = _LINE_COMMENT.sub("", text)
    return _ATTRIBUTE.sub(" ", text)


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split on `sep` while ignoring separators nested in (), [] or {}."""
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur)
    if tail.strip():
        parts.append(tail)
    return [p.strip() for p in parts if p.strip()]


def _matching_paren(text: str, start: int) -> int:
    """Index of the ')' matching the '(' at text[start]."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    raise ParseError("unbalanced parentheses in module header")


# --------------------------------------------------------------------------
# Constant expression evaluation
# --------------------------------------------------------------------------

_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.LShift: operator.lshift, ast.RShift: operator.rshift,
    ast.BitAnd: operator.and_, ast.BitOr: operator.or_, ast.BitXor: operator.xor,
}


def clog2(n: int) -> int:
    return 0 if n <= 1 else math.ceil(math.log2(n))


def _sv_literal_to_int(m: re.Match) -> str:
    base = m.group(2).lower()
    digits = m.group(3).replace("_", "")
    radix = {"b": 2, "o": 8, "d": 10, "h": 16}[base]
    return str(int(digits, radix))


def eval_const(expr: str, env: dict[str, int]) -> int:
    """Evaluate an integer SystemVerilog constant expression."""
    e = expr.strip()
    e = re.sub(r"(\d*)\s*'s?([bodhBODH])\s*([0-9a-fA-F_]+)", _sv_literal_to_int, e)
    e = e.replace("$clog2", "clog2").replace("/", "//")
    tree = ast.parse(e, mode="eval")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            raise ParseError(f"unknown identifier '{node.id}' in '{expr}'")
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _BINOPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -ev(node.operand)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd):
            return ev(node.operand)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "clog2" and len(node.args) == 1):
            return clog2(ev(node.args[0]))
        raise ParseError(f"unsupported constant expression '{expr}'")

    return int(ev(tree))


def range_width(rng: str, env: dict[str, int]) -> int | None:
    if not rng:
        return 1
    width = 1
    for dim in re.findall(r"\[([^\]]+)\]", f"[{rng}]" if not rng.startswith("[") else rng):
        if ":" not in dim:
            return None
        msb, lsb = dim.split(":", 1)
        try:
            width *= abs(eval_const(msb, env) - eval_const(lsb, env)) + 1
        except (ParseError, SyntaxError, ZeroDivisionError):
            return None
    return width


# --------------------------------------------------------------------------
# Header parsing
# --------------------------------------------------------------------------

_DIRS = ("input", "output", "inout")
_TYPE_WORDS = {"logic", "wire", "reg", "bit", "var", "tri", "wand", "wor", "uwire"}
_INT_TYPES = {"int": 32, "integer": 32, "shortint": 16, "longint": 64, "byte": 8}


def _parse_params(text: str, kind: str = "parameter") -> list[Param]:
    params: list[Param] = []
    for item in split_top_level(text):
        item = item.strip()
        m = re.match(r"^(parameter|localparam)\b", item)
        if m:
            kind = m.group(1)
            item = item[m.end():].strip()
        if "=" not in item:
            continue
        lhs, rhs = item.split("=", 1)
        lhs_tokens = re.sub(r"\[[^\]]*\]", " ", lhs).split()
        if not lhs_tokens:
            continue
        params.append(Param(name=lhs_tokens[-1], default=rhs.strip(), kind=kind))
    return params


def _parse_ansi_ports(text: str) -> list[Port]:
    ports: list[Port] = []
    direction, dtype, rng, signed = None, "logic", "", False
    for item in split_top_level(text):
        tokens_text = item.strip()
        dir_m = re.match(r"^(input|output|inout)\b", tokens_text)
        if dir_m:
            direction = dir_m.group(1)
            tokens_text = tokens_text[dir_m.end():].strip()
            dtype, rng, signed = "logic", "", False
            # data type words
            while True:
                m = re.match(r"^(\w+)\b", tokens_text)
                if m and (m.group(1) in _TYPE_WORDS or m.group(1) in _INT_TYPES
                          or m.group(1) in ("signed", "unsigned")):
                    word = m.group(1)
                    if word == "signed":
                        signed = True
                    elif word != "unsigned":
                        dtype = word
                    tokens_text = tokens_text[m.end():].strip()
                else:
                    break
            dims = re.match(r"^((?:\[[^\]]*\]\s*)+)", tokens_text)
            if dims:
                rng = "".join(re.findall(r"\[([^\]]*)\]", dims.group(1)))
                if len(re.findall(r"\[", dims.group(1))) > 1:
                    rng = dims.group(1).strip()
                tokens_text = tokens_text[dims.end():].strip()
        elif direction is None:
            return []  # not ANSI style
        name_m = re.match(r"^(\w+)", tokens_text)
        if not name_m:
            raise ParseError(f"cannot parse port declaration '{item}'")
        ports.append(Port(name=name_m.group(1), direction=direction, range=rng,
                          signed=signed, data_type=dtype))
    return ports


def _parse_non_ansi(names: list[str], body: str) -> list[Port]:
    decls: dict[str, Port] = {}
    pat = re.compile(r"\b(input|output|inout)\b([^;]*);")
    for m in pat.finditer(body):
        direction, rest = m.group(1), m.group(2)
        signed = bool(re.search(r"\bsigned\b", rest))
        dims = re.search(r"\[([^\]]*)\]", rest)
        rng = dims.group(1) if dims else ""
        rest_names = re.sub(r"\[[^\]]*\]", " ", rest)
        for word in split_top_level(rest_names):
            toks = [t for t in word.split()
                    if t not in _TYPE_WORDS and t not in ("signed", "unsigned")]
            if toks:
                decls[toks[-1]] = Port(name=toks[-1], direction=direction,
                                       range=rng, signed=signed)
    missing = [n for n in names if n not in decls]
    if missing:
        raise ParseError(f"no direction found for port(s): {', '.join(missing)}")
    return [decls[n] for n in names]


_CLOCK_RE = re.compile(r"^(clk|clock|aclk|clk_i|i_clk|.*_clk|clk_.*)$", re.I)
_RESET_RE = re.compile(r"^(rst|reset|areset|rst_i|i_rst|.*_rst|rst_.*|.*reset.*|rstn|.*_rstn)$", re.I)


def _infer_clock_reset(iface: ModuleInterface, body: str) -> None:
    one_bit_inputs = [p for p in iface.inputs if p.width == 1]
    edge_signals = set(re.findall(r"(?:posedge|negedge)\s+(\w+)", body))
    for p in one_bit_inputs:
        if _CLOCK_RE.match(p.name) and (not edge_signals or p.name in edge_signals
                                        or not any(_CLOCK_RE.match(s) for s in edge_signals)):
            iface.clock = p.name
            break
    for p in one_bit_inputs:
        if p.name != iface.clock and _RESET_RE.match(p.name):
            iface.reset = p.name
            iface.reset_active_low = bool(
                re.search(r"(_n|_b|_l|rstn|resetn)$", p.name, re.I))
            iface.reset_async = bool(re.search(rf"(?:posedge|negedge)\s+{p.name}\b", body))
            break


def parse_module(text: str, module: str | None = None, source: str | None = None) -> ModuleInterface:
    """Parse one module's interface out of `text`.

    If `module` is None the first module in the text is used.
    """
    clean = strip_comments(text)
    mods = list(re.finditer(r"\bmodule\s+(?:automatic\s+|static\s+)?(\w+)", clean))
    if not mods:
        raise ParseError("no module declaration found")
    if module:
        mods = [m for m in mods if m.group(1) == module]
        if not mods:
            raise ParseError(f"module '{module}' not found")
    m = mods[0]
    name = m.group(1)
    pos = m.end()
    end = clean.find("endmodule", pos)
    body_all = clean[pos:end if end >= 0 else len(clean)]

    # skip package imports between name and header
    rest = body_all
    imports = re.match(r"\s*(?:import\s+[\w:*,\s]+;\s*)*", rest)
    i = imports.end() if imports else 0

    params: list[Param] = []
    if rest[i:].lstrip().startswith("#"):
        hash_pos = rest.index("#", i)
        open_p = rest.index("(", hash_pos)
        close_p = _matching_paren(rest, open_p)
        params = _parse_params(rest[open_p + 1:close_p])
        i = close_p + 1

    open_p = rest.find("(", i)
    semi = rest.find(";", i)
    ports: list[Port] = []
    body = rest
    if open_p != -1 and (semi == -1 or open_p < semi):
        close_p = _matching_paren(rest, open_p)
        port_text = rest[open_p + 1:close_p]
        body = rest[close_p + 1:]
        if port_text.strip():
            ports = _parse_ansi_ports(port_text)
            if not ports:
                names = [re.sub(r"\[.*?\]", "", n).split()[-1] for n in split_top_level(port_text)]
                ports = _parse_non_ansi(names, body)

    # body-level parameters (non-ANSI parameter style), excluding localparams
    for pm in re.finditer(r"\bparameter\b([^;]*);", body):
        params.extend(_parse_params(pm.group(1)))

    env: dict[str, int] = {}
    for p in params:
        try:
            p.value = eval_const(p.default, env)
            env[p.name] = p.value
        except (ParseError, SyntaxError, ZeroDivisionError):
            p.value = None
    for lp in re.finditer(r"\blocalparam\b([^;]*);", body):
        for p in _parse_params(lp.group(1), kind="localparam"):
            try:
                env.setdefault(p.name, eval_const(p.default, env))
            except (ParseError, SyntaxError, ZeroDivisionError):
                pass

    for port in ports:
        if port.data_type in _INT_TYPES and not port.range:
            port.width = _INT_TYPES[port.data_type]
            port.signed = port.data_type != "integer" or port.signed
        else:
            port.width = range_width(port.range, env)

    iface = ModuleInterface(name=name, params=params, ports=ports, source=source)
    _infer_clock_reset(iface, body)
    return iface


def parse_file(path: str | Path, module: str | None = None) -> ModuleInterface:
    path = Path(path)
    return parse_module(path.read_text(encoding="utf-8"), module=module, source=str(path))
