"""Numeric counterexample search for steps Lean could not prove. Deterministic, no model, no exec/eval.

Two front ends build the same small expression tree:
- `parse_lean(text)`: Lean's own pretty-printed statement, printed with `pp.numericTypes`, `pp.coercions.types`
  and `pp.fieldNotation false`, so every literal and cast carries its type. Evaluated with Lean semantics:
  `/` and `-` on ℕ are floor division and truncated subtraction, `x / 0 = 0`, `Real.logb b 0 = 0`.
- `parse_py(src)`: a hand-written Python form (only golden fixtures carry one), via `ast` with a whitelist.

Evaluation is three-valued (True / False / None = unknown). Anything we cannot evaluate is unknown, and an
unknown never counts as a counterexample. Caps on exponents, recursion depth and total work; no signals, so
it is safe in a worker thread.
"""

from __future__ import annotations

import ast
import itertools
import math
import re
from dataclasses import dataclass, field
from fractions import Fraction


class Unsupported(Exception):
    """The statement uses something the translator does not handle: skip the search for it."""


class Undefined(Exception):
    """A value could not be computed (function undefined there, too big, too deep)."""


MAX_EXP = 4096  # largest exponent we will compute
MAX_DEPTH = 300  # recursion depth for user functions
MAX_WORK = 2_000_000  # total evaluation steps per search
REAL_SAMPLES = (0.0, 1.0, -1.0, 2.0, 0.5, -0.5, 3.0, -2.0)  # small, simple values first
NAT_LIMIT = 60
QUANT_LIMIT = 60  # range for a bounded ∀/∃ over ℕ/ℤ inside a statement

# ---------------------------------------------------------------- tree
# Nodes are tuples: ("num", value, type) ("var", name) ("bin", op, a, b) ("neg", a) ("cmp", op, a, b)
# ("and", a, b) ("or", a, b) ("not", a) ("imp", a, b) ("iff", a, b) ("call", name, [args]) ("cast", type, a)
# ("forall"|"exists", name, type, body) ("ite", c, a, b) ("bool", v)
# Types: "nat" | "int" | "real" | None (unknown) | "prop"

_TYPES = {"ℕ": "nat", "ℤ": "int", "ℝ": "real", "Nat": "nat", "Int": "int", "Real": "real", "ℚ": "real"}

_BUILTINS_REAL = {"Real.logb", "Real.log", "Real.sqrt", "Real.exp", "√"}
_BUILTINS = _BUILTINS_REAL | {"Nat.choose", "Nat.factorial", "abs", "max", "min", "Nat.ceil", "Nat.floor",
                              "Int.ceil", "Int.floor", "Int.natAbs", "Int.toNat"}

# ---------------------------------------------------------------- Lean pretty-printer front end

_TOKEN = re.compile(
    r"\s*(?:(?P<num>\d+(?:\.\d+)?)|(?P<id>[A-Za-z_α-ωΑ-Ωϕ][\w.'₀-₉✝ᵢⱼₖ]*)"
    r"|(?P<sym>⌋₊|⌉₊|⁻¹|[ℕℤℝℚ()≤≥<>=≠∧∨¬→↔∀∃,|⌈⌉⌊⌋√↑+\-*/%^:!·∣]))"
)


def _tokens(text: str) -> list[str]:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise Unsupported(f"cannot read {text[pos:pos + 10]!r}")
        out.append(m.group(m.lastgroup))
        pos = m.end()
    return out


class _LeanParser:
    def __init__(self, text: str):
        self.t = _tokens(text)
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else None

    def take(self, want=None):
        tok = self.peek()
        if tok is None or (want is not None and tok != want):
            raise Unsupported(f"expected {want!r}, got {tok!r}")
        self.i += 1
        return tok

    def parse(self):
        node = self.iff()
        if self.peek() is not None:
            raise Unsupported(f"unexpected {self.peek()!r}")
        return node

    # precedence climbing, loosest first
    def iff(self):
        a = self.imp()
        if self.peek() == "↔":
            self.take()
            return ("iff", a, self.iff())
        return a

    def imp(self):
        if self.peek() in ("∀", "∃"):
            return self.quant()
        a = self.disj()
        if self.peek() == "→":
            self.take()
            return ("imp", a, self.imp())
        return a

    def quant(self):
        q = "forall" if self.take() == "∀" else "exists"
        names, typ, pred = [], None, None
        if self.peek() == "(":
            while self.peek() == "(":
                self.take("(")
                group = []
                while self.peek() != ":":
                    group.append(self.take())
                self.take(":")
                typ = self.typ()
                self.take(")")
                names += [(g, typ) for g in group]
        else:
            while self.peek() not in (",", ":", "≤", "<", "≥", ">", "≠", None):
                names.append((self.take(), None))
            if self.peek() == ":":
                self.take()
                typ = self.typ()
                names = [(n, typ) for n, _ in names]
            elif self.peek() in ("≤", "<", "≥", ">", "≠"):
                op = self.take()
                bound = self.add()
                pred = (op, bound)
        self.take(",")
        body = self.iff()
        if pred is not None:
            if len(names) != 1:
                raise Unsupported("binder predicate on several names")
            body = ("imp", ("cmp", pred[0], ("var", names[0][0]), pred[1]), body) if q == "forall" else \
                ("and", ("cmp", pred[0], ("var", names[0][0]), pred[1]), body)
            names = [(names[0][0], ("like", pred[1]))]
        for name, t in reversed(names):
            body = (q, name, t, body)
        return body

    def typ(self):
        tok = self.take()
        if tok not in _TYPES:
            raise Unsupported(f"type {tok!r}")
        return _TYPES[tok]

    def disj(self):
        a = self.conj()
        if self.peek() == "∨":
            self.take()
            return ("or", a, self.disj())
        return a

    def conj(self):
        a = self.neg()
        if self.peek() == "∧":
            self.take()
            return ("and", a, self.conj())
        return a

    def neg(self):
        if self.peek() in ("∀", "∃"):
            return self.quant()
        if self.peek() == "¬":
            self.take()
            return ("not", self.neg())
        return self.rel()

    def rel(self):
        a = self.add()
        if self.peek() in ("=", "≠", "<", ">", "≤", "≥"):
            op = self.take()
            b = self.add()
            if self.peek() in ("=", "≠", "<", ">", "≤", "≥"):
                raise Unsupported("chained relation")
            return ("cmp", op, a, b)
        if self.peek() == "∣":
            raise Unsupported("divides")
        return a

    def add(self):
        a = self.mul()
        while self.peek() in ("+", "-"):
            op = self.take()
            a = ("bin", op, a, self.mul())
        return a

    def mul(self):
        a = self.unary()
        while self.peek() in ("*", "/", "%", "·"):
            op = self.take()
            a = ("bin", "*" if op == "·" else op, a, self.unary())
        return a

    def unary(self):
        if self.peek() == "-":
            self.take()
            return ("neg", self.unary())
        return self.power()

    def power(self):
        a = self.app()
        if self.peek() == "^":
            self.take()
            return ("bin", "^", a, self.unary_pow())
        return a

    def unary_pow(self):
        if self.peek() == "-":
            self.take()
            return ("neg", self.power())
        return self.power()

    def app(self):
        head = self.peek()
        if head is not None and _is_ident(head) and head not in _TYPES:
            self.take()
            args = []
            while self._starts_atom():
                args.append(self.atom())
            node = ("call", head, args) if args else ("var", head)
        else:
            node = self.atom()
        while self.peek() in ("!", "⁻¹"):
            node = ("call", "Nat.factorial", [node]) if self.take() == "!" else ("bin", "^", node, ("num", -1, "int"))
        return node

    def _starts_atom(self):
        tok = self.peek()
        if tok is None:
            return False
        if tok in ("(", "↑", "⌈", "⌊", "√"):
            return True
        if tok == "|":
            return False  # an absolute value as a bare argument is ambiguous; Lean prints it in parentheses
        return bool(re.fullmatch(r"\d+(\.\d+)?", tok)) or (_is_ident(tok) and tok not in _TYPES)

    def atom(self):
        tok = self.peek()
        if tok is None:
            raise Unsupported("unexpected end")
        if re.fullmatch(r"\d+(\.\d+)?", tok):
            self.take()
            return ("num", float(tok) if "." in tok else int(tok), None)
        if _is_ident(tok):
            self.take()
            if tok in ("True", "False"):
                return ("bool", tok == "True")
            return ("var", tok)
        if tok == "(":
            self.take()
            inner = self.iff()
            if self.peek() == ":":
                self.take()
                t = self.typ()
                self.take(")")
                return _ascribe(inner, t)
            self.take(")")
            return inner
        if tok == "↑":
            self.take()
            return ("cast", None, self.atom())
        if tok == "√":
            self.take()
            return ("call", "√", [self.atom()])
        if tok == "|":
            self.take()
            inner = self.add()
            self.take("|")
            return ("call", "abs", [inner])
        if tok in ("⌈", "⌊"):
            self.take()
            inner = self.add()
            close = self.take()
            kind = "ceil" if tok == "⌈" else "floor"
            if close in ("⌉₊", "⌋₊"):
                return ("call", "Nat." + kind, [inner])
            return ("call", "Int." + kind, [inner])
        raise Unsupported(f"unexpected {tok!r}")


def _is_ident(tok: str) -> bool:
    return bool(re.match(r"[A-Za-z_α-ωΑ-Ωϕ]", tok)) and tok not in ("λ", "fun", "if", "then", "else")


def _ascribe(node, t):
    if node[0] == "num":
        return ("num", float(node[1]) if t == "real" else node[1], t)
    if node[0] == "neg" and node[1][0] == "num":
        return ("num", -(float(node[1][1]) if t == "real" else node[1][1]), t)
    if node[0] == "cast":
        return ("cast", t, node[2])
    if node[0] == "bin" and node[1] == "/" and node[2][0] == "num" and node[3][0] == "num":
        return ("bin", "/", ("num", node[2][1], t), ("num", node[3][1], t))
    return ("as", t, node)


def parse_lean(text: str):
    """Parse one statement as Lean pretty-prints it. Raises Unsupported (also for absurdly deep nesting)."""
    if len(text) > 4000:
        raise Unsupported("too long")
    try:
        return _LeanParser(text).parse()
    except RecursionError:
        raise Unsupported("nested too deeply") from None


# ---------------------------------------------------------------- Python front end (whitelist)

_PY_FUNCS = {"log2", "log", "sqrt", "ceil", "floor", "abs", "min", "max", "comb"}
_PY_BINOPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%",
              ast.Pow: "**"}
_PY_CMPS = {ast.Eq: "=", ast.NotEq: "≠", ast.Lt: "<", ast.LtE: "≤", ast.Gt: ">", ast.GtE: "≥"}


def _py_expr(node, allowed_calls):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return ("bool", node.value)
        if isinstance(node.value, (int, float)):
            return ("num", node.value, "py")
        raise Unsupported("only numbers are allowed as constants")
    if isinstance(node, ast.Name):
        if node.id.startswith("_"):
            raise Unsupported("names may not start with _")
        if node.id in ("True", "False"):
            return ("bool", node.id == "True")
        return ("var", node.id)
    if isinstance(node, ast.BinOp) and type(node.op) in _PY_BINOPS:
        return ("pybin", _PY_BINOPS[type(node.op)], _py_expr(node.left, allowed_calls),
                _py_expr(node.right, allowed_calls))
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            return ("neg", _py_expr(node.operand, allowed_calls))
        if isinstance(node.op, ast.UAdd):
            return _py_expr(node.operand, allowed_calls)
        if isinstance(node.op, ast.Not):
            return ("not", _py_expr(node.operand, allowed_calls))
    if isinstance(node, ast.BoolOp):
        op = "and" if isinstance(node.op, ast.And) else "or"
        parts = [_py_expr(v, allowed_calls) for v in node.values]
        out = parts[-1]
        for p in reversed(parts[:-1]):
            out = (op, p, out)
        return out
    if isinstance(node, ast.Compare):
        terms = [_py_expr(node.left, allowed_calls)] + [_py_expr(c, allowed_calls) for c in node.comparators]
        out = None
        for op, a, b in zip(node.ops, terms, terms[1:]):
            if type(op) not in _PY_CMPS:
                raise Unsupported("comparison operator")
            c = ("cmp", _PY_CMPS[type(op)], a, b)
            out = c if out is None else ("and", out, c)
        return out
    if isinstance(node, ast.IfExp):
        return ("ite", _py_expr(node.test, allowed_calls), _py_expr(node.body, allowed_calls),
                _py_expr(node.orelse, allowed_calls))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise Unsupported("only plain calls to known functions")
        name = node.func.id
        if name not in _PY_FUNCS and name not in allowed_calls:
            raise Unsupported(f"call to {name!r} is not allowed")
        return ("call", "py:" + name if name in _PY_FUNCS else name, [_py_expr(a, allowed_calls) for a in node.args])
    raise Unsupported(f"not allowed: {type(node).__name__}")


def parse_py(src: str, functions: set[str] = frozenset()):
    """A single Python expression from the whitelist. Raises Unsupported."""
    if len(src) > 2000:
        raise Unsupported("too long")
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as e:
        raise Unsupported(f"syntax: {e}") from None
    return _py_expr(tree.body, set(functions))


def _py_stmt(node, allowed):
    if isinstance(node, ast.Return):
        if node.value is None:
            raise Unsupported("return needs a value")
        return ("return", _py_expr(node.value, allowed))
    if isinstance(node, ast.If):
        return ("if", _py_expr(node.test, allowed), [_py_stmt(s, allowed) for s in node.body],
                [_py_stmt(s, allowed) for s in node.orelse])
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
            and not node.targets[0].id.startswith("_"):
        return ("assign", node.targets[0].id, _py_expr(node.value, allowed))
    raise Unsupported(f"not allowed in a function body: {type(node).__name__}")


def parse_py_setup(src: str) -> dict:
    """`def f(a, b): if/return/assign ...` definitions only. Returns {name: (params, body)}."""
    if not src.strip():
        return {}
    if len(src) > 5000:
        raise Unsupported("too long")
    try:
        tree = ast.parse(src, mode="exec")
    except SyntaxError as e:
        raise Unsupported(f"syntax: {e}") from None
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            raise Unsupported("only def is allowed at the top level of py_setup")
        a = node.args
        if node.decorator_list or a.vararg or a.kwarg or a.kwonlyargs or a.defaults or a.posonlyargs:
            raise Unsupported("plain positional parameters only")
        if node.name.startswith("_") or node.name in _PY_FUNCS:
            raise Unsupported("bad function name")
        out[node.name] = ([p.arg for p in a.args], [_py_stmt(s, names) for s in node.body])
    return out


# ---------------------------------------------------------------- evaluation


@dataclass
class Model:
    """Everything needed to evaluate statements: variable types and the proof's own functions."""

    var_types: dict[str, str] = field(default_factory=dict)  # name -> nat/int/real
    fun_sigs: dict[str, tuple[list[str], str]] = field(default_factory=dict)  # name -> (arg types, result)
    # Lean-derived rules: name -> list of (param name, offset, condition node or None, rhs node)
    rules: dict[str, list] = field(default_factory=dict)
    table: dict[tuple, object] = field(default_factory=dict)  # (name, args) -> value
    py_funcs: dict[str, tuple] = field(default_factory=dict)  # from py_setup
    work: int = 0
    _memo: dict = field(default_factory=dict)
    # binder facts the parser could not read (raw text): a search over a variable they mention is unsafe
    unparsed: list[str] = field(default_factory=list)

    def tick(self, n=1):
        self.work += n
        if self.work > MAX_WORK:
            raise Undefined("too much work")


def _tol(a, b):
    return 1e-9 * max(1.0, abs(a), abs(b))


def _cmp(op, a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        if op == "=":
            return a == b
        if op == "≠":
            return a != b
        raise Undefined("ordering booleans")
    if isinstance(a, int) and isinstance(b, int):
        return {"=": a == b, "≠": a != b, "<": a < b, ">": a > b, "≤": a <= b, "≥": a >= b}[op]
    a, b = float(a), float(b)
    if math.isnan(a) or math.isnan(b) or math.isinf(a) or math.isinf(b):
        return None
    eps = _tol(a, b)
    d = b - a  # positive when a < b
    if op in ("≤", "≥"):
        d = d if op == "≤" else -d
        return True if d >= -eps else False  # a near-tie counts as holding: rounding never fakes a counterexample
    if op in ("<", ">"):
        d = d if op == "<" else -d
        if d > eps:
            return True
        if d == 0 or d < -eps:
            return False  # an exact tie falsifies a strict inequality
        return None  # too close to call
    if op in ("=", "≠"):
        if d == 0:
            return op == "="
        if abs(d) <= eps:
            return None  # close but not equal: rounding could go either way
        return op == "≠"
    raise Undefined(op)


def _and(a, b):
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _or(a, b):
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def _not(a):
    return None if a is None else (not a)


class Evaluator:
    def __init__(self, model: Model, exact: bool = False):
        """`exact`: reals as exact fractions; anything transcendental (log, √, exp) is then undefined. Used to
        tell a real tie from a floating-point one."""
        self.m = model
        self.exact = exact

    def R(self, x):
        if not self.exact:
            return float(x)
        if isinstance(x, float):
            return Fraction(repr(x))
        return Fraction(x)

    # --- types (Lean front end)
    def typeof(self, node, env_t):
        k = node[0]
        if k == "num":
            return node[2] if node[2] != "py" else ("real" if isinstance(node[1], float) else None)
        if k == "var":
            return env_t.get(node[1], self.m.var_types.get(node[1]))
        if k == "cast" or k == "as":
            return node[1]
        if k == "neg":
            return self.typeof(node[1], env_t)
        if k == "bin":
            if node[1] == "^":
                return self.typeof(node[2], env_t)
            return self.typeof(node[2], env_t) or self.typeof(node[3], env_t)
        if k == "call":
            name = node[1]
            if name in _BUILTINS_REAL:
                return "real"
            if name in ("Nat.choose", "Nat.factorial", "Nat.ceil", "Nat.floor", "Int.natAbs", "Int.toNat"):
                return "nat"
            if name in ("Int.ceil", "Int.floor"):
                return "int"
            if name in ("abs", "max", "min"):
                return self.typeof(node[2][0], env_t) if node[2] else None
            if name in self.m.fun_sigs:
                return self.m.fun_sigs[name][1]
            return None
        if k == "ite":
            return self.typeof(node[2], env_t) or self.typeof(node[3], env_t)
        return None

    # --- values
    def value(self, node, env, env_t):
        self.m.tick()
        k = node[0]
        if k == "num":
            return node[1]
        if k == "bool":
            return node[1]
        if k == "var":
            if node[1] not in env:
                raise Undefined(f"unknown name {node[1]}")
            return env[node[1]]
        if k == "as":
            return self._coerce(self.value(node[2], env, env_t), node[1])
        if k == "cast":
            return self._coerce(self.value(node[2], env, env_t), node[1] or "real")
        if k == "neg":
            v = self.value(node[1], env, env_t)
            t = self.typeof(node[1], env_t)
            if t == "nat":
                return 0
            return -v
        if k == "bin":
            return self._bin(node, env, env_t)
        if k == "pybin":
            return self._pybin(node[1], self.value(node[2], env, env_t), self.value(node[3], env, env_t))
        if k == "call":
            return self._call(node, env, env_t)
        if k == "ite":
            c = self.truth(node[1], env, env_t)
            if c is None:
                raise Undefined("unknown condition")
            return self.value(node[2] if c else node[3], env, env_t)
        if k in ("cmp", "and", "or", "not", "imp", "iff", "forall", "exists"):
            t = self.truth(node, env, env_t)
            if t is None:
                raise Undefined("unknown truth value")
            return t
        raise Undefined(f"node {k}")

    def _coerce(self, v, t):
        if isinstance(v, bool):
            raise Undefined("bool as number")
        if t == "real":
            return self.R(v)
        if t in ("nat", "int"):
            if isinstance(v, Fraction):
                if v.denominator != 1:
                    raise Undefined("not an integer")
                v = int(v)
            if isinstance(v, float):
                if v != int(v):
                    raise Undefined("not an integer")
                v = int(v)
            if t == "nat" and v < 0:
                raise Undefined("negative natural")
            return v
        return v

    def _bin(self, node, env, env_t):
        op = node[1]
        a = self.value(node[2], env, env_t)
        b = self.value(node[3], env, env_t)
        t = self.typeof(node, env_t)
        if t is None:
            t = "real" if isinstance(a, (float, Fraction)) or isinstance(b, (float, Fraction)) else "int"
        if op == "^":
            return self._pow(a, b, t)
        if t in ("nat", "int"):
            a, b = int(a), int(b)
            if op == "+":
                return a + b
            if op == "-":
                return max(0, a - b) if t == "nat" else a - b
            if op == "*":
                return a * b
            if op == "/":
                if b == 0:
                    return 0
                if t == "nat" or b > 0:
                    return a // b
                return -(a // -b)  # Euclidean division for a negative divisor
            if op == "%":
                if b == 0:
                    return a
                return a % abs(b)
        a, b = self.R(a), self.R(b)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            return self.R(0) if b == 0 else a / b
        raise Undefined(f"op {op} on reals")

    def _pow(self, a, b, t):
        if isinstance(b, Fraction):
            if b.denominator != 1:
                raise Undefined("real power")
            b = int(b)
        if isinstance(b, float):
            if b == int(b) and abs(b) <= MAX_EXP:
                b = int(b)
            else:  # real power
                if self.exact:
                    raise Undefined("real power")
                a = float(a)
                if a > 0:
                    return a ** b
                raise Undefined("real power of a non-positive base")
        if abs(b) > MAX_EXP:
            raise Undefined("exponent too large")
        if isinstance(a, int) and b >= 0 and abs(a) > 1 and b * math.log2(abs(a)) > 4096:
            raise Undefined("number too large")
        if b < 0:
            if t != "real" and not isinstance(a, (float, Fraction)):
                raise Undefined("negative exponent on an integer")
            a = self.R(a)
            return self.R(0) if a == 0 else a ** b
        r = a ** b
        return self.R(r) if t == "real" else r

    def _pybin(self, op, a, b):
        if op == "**":
            return self._pow(a, b, "real" if isinstance(a, float) or isinstance(b, float) else "int")
        try:
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if op == "/":
                return a / b
            if op == "//":
                return a // b
            if op == "%":
                return a % b
        except ZeroDivisionError:
            raise Undefined("division by zero") from None
        raise Undefined(op)

    def _call(self, node, env, env_t):
        name, args = node[1], node[2]
        vals = [self.value(a, env, env_t) for a in args]
        if name.startswith("py:"):
            return self._py_builtin(name[3:], vals)
        if name in _BUILTINS:
            return self._lean_builtin(name, vals)
        if name in self.m.py_funcs:
            return self._call_py(name, vals)
        if name in self.m.rules or any(key[0] == name for key in self.m.table):
            return self._call_rules(name, vals)
        raise Undefined(f"unknown function {name}")

    def _lean_builtin(self, name, v):
        def real(x):
            return float(x)

        if self.exact and name in ("Real.logb", "Real.log", "Real.sqrt", "√", "Real.exp"):
            raise Undefined("not exact")

        if name == "Real.logb":
            b, x = real(v[0]), real(v[1])
            lb = math.log(abs(b)) if b != 0 else 0.0
            if lb == 0:
                return 0.0
            return (math.log(abs(x)) if x != 0 else 0.0) / lb
        if name == "Real.log":
            x = real(v[0])
            return math.log(abs(x)) if x != 0 else 0.0
        if name in ("Real.sqrt", "√"):
            x = real(v[0])
            return math.sqrt(x) if x > 0 else 0.0
        if name == "Real.exp":
            x = real(v[0])
            if x > 700:
                raise Undefined("too large")
            return math.exp(x)
        if name == "Nat.choose":
            return math.comb(int(v[0]), int(v[1]))
        if name == "Nat.factorial":
            if v[0] > 500:
                raise Undefined("too large")
            return math.factorial(int(v[0]))
        if name == "abs":
            return abs(v[0])
        if name == "max":
            return max(v[0], v[1])
        if name == "min":
            return min(v[0], v[1])
        if name == "Nat.ceil":
            return max(0, math.ceil(v[0]))
        if name == "Nat.floor":
            return max(0, math.floor(v[0]))
        if name == "Int.ceil":
            return math.ceil(v[0])
        if name == "Int.floor":
            return math.floor(v[0])
        if name == "Int.natAbs":
            return abs(int(v[0]))
        if name == "Int.toNat":
            return max(0, int(v[0]))
        raise Undefined(name)

    def _py_builtin(self, name, v):
        try:
            if name == "log2":
                return math.log2(v[0])
            if name == "log":
                return math.log(*v)
            if name == "sqrt":
                return math.sqrt(v[0])
            if name == "ceil":
                return math.ceil(v[0])
            if name == "floor":
                return math.floor(v[0])
            if name == "abs":
                return abs(v[0])
            if name == "min":
                return min(v)
            if name == "max":
                return max(v)
            if name == "comb":
                return math.comb(int(v[0]), int(v[1]))
        except (ValueError, TypeError, OverflowError, ZeroDivisionError):
            raise Undefined(name) from None
        raise Undefined(name)

    def _depth_guard(self):
        self.depth = getattr(self, "depth", 0) + 1
        if self.depth > MAX_DEPTH:
            self.depth -= 1
            raise Undefined("too deep")

    def _call_py(self, name, vals):
        params, body = self.m.py_funcs[name]
        if len(params) != len(vals):
            raise Undefined("wrong number of arguments")
        key = ("py", name, tuple(vals))
        if key in self.m._memo:
            return self.m._memo[key]
        self._depth_guard()
        try:
            env = dict(zip(params, vals))
            r = self._run(body, env)
        finally:
            self.depth -= 1
        if r is _NO_RETURN:
            raise Undefined("function returned nothing")
        self.m._memo[key] = r
        return r

    def _run(self, stmts, env):
        for s in stmts:
            self.m.tick()
            if s[0] == "return":
                return self.value(s[1], env, {})
            if s[0] == "assign":
                env[s[1]] = self.value(s[2], env, {})
            elif s[0] == "if":
                c = self.truth(s[1], env, {})
                if c is None:
                    raise Undefined("unknown condition")
                r = self._run(s[2] if c else s[3], env)
                if r is not _NO_RETURN:
                    return r
        return _NO_RETURN

    def _call_rules(self, name, vals):
        key = (name, tuple(vals))
        if key in self.m.table:
            return self.m.table[key]
        if key in self.m._memo:
            return self.m._memo[key]
        argt, rest = self.m.fun_sigs.get(name, (["nat"] * len(vals), None))
        if len(vals) != 1:
            raise Undefined("only one-argument recursive definitions")
        x = vals[0]
        self._depth_guard()
        try:
            for param, offset, cond, rhs in self.m.rules.get(name, []):
                p = x - offset
                if argt and argt[0] == "nat" and (not isinstance(p, int) or p < 0):
                    continue
                env = {param: p}
                env_t = {param: argt[0] if argt else None}
                if cond is not None:
                    c = self.truth(cond, env, env_t)
                    if c is not True:
                        continue
                r = self.value(rhs, env, env_t)
                if rest:
                    r = self._coerce(r, rest)
                self.m._memo[key] = r
                return r
        finally:
            self.depth -= 1
        raise Undefined(f"{name} is not defined at {x}")

    # --- truth
    def truth(self, node, env, env_t=None):
        env_t = env_t or {}
        self.m.tick()
        k = node[0]
        try:
            if k == "bool":
                return node[1]
            if k == "cmp":
                a = self.value(node[2], env, env_t)
                b = self.value(node[3], env, env_t)
                return _cmp(node[1], a, b)
            if k == "and":
                a = self.truth(node[1], env, env_t)
                if a is False:
                    return False
                return _and(a, self.truth(node[2], env, env_t))
            if k == "or":
                a = self.truth(node[1], env, env_t)
                if a is True:
                    return True
                return _or(a, self.truth(node[2], env, env_t))
            if k == "not":
                return _not(self.truth(node[1], env, env_t))
            if k == "imp":
                a = self.truth(node[1], env, env_t)
                if a is False:
                    return True
                b = self.truth(node[2], env, env_t)
                if b is True:
                    return True
                return None if a is None else b
            if k == "iff":
                a, b = self.truth(node[1], env, env_t), self.truth(node[2], env, env_t)
                return None if a is None or b is None else a == b
            if k in ("forall", "exists"):
                return self._quant(node, env, env_t)
            v = self.value(node, env, env_t)
            if isinstance(v, bool):
                return v
            raise Undefined("not a statement")
        except Undefined:
            return None
        except (ArithmeticError, ValueError, TypeError, RecursionError):
            return None

    def _quant(self, node, env, env_t):
        q, name, t, body = node[0], node[1], node[2], node[3]
        if isinstance(t, tuple):  # ("like", bound expression)
            t = self.typeof(t[1], env_t) or "nat"
        t = t or "nat"
        if t == "nat":
            values = range(0, QUANT_LIMIT + 1)
        elif t == "int":
            values = range(-QUANT_LIMIT, QUANT_LIMIT + 1)
        else:
            values = REAL_SAMPLES
        unknown = False
        for v in values:
            r = self.truth(body, {**env, name: v}, {**env_t, name: t})
            if q == "forall" and r is False:
                return False
            if q == "exists" and r is True:
                return True
            if r is None:
                unknown = True
        if q == "forall":
            return None if unknown else True
        return None  # no witness found in a finite range proves nothing


_NO_RETURN = object()

# ---------------------------------------------------------------- building a model from Lean's goal display


def parse_context(text: str) -> tuple[list[tuple[str, str]], str | None]:
    """Split a Lean goal display ("x : ℝ\\nh : x ≠ 0\\n⊢ goal") into [(name, type)] and the goal."""
    entries: list[list[str]] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        if raw[0] in " \t" and entries:
            entries[-1][1] += " " + raw.strip()
            continue
        if raw.startswith("⊢"):
            entries.append(["⊢", raw[1:].strip()])
            continue
        if " : " in raw or raw.rstrip().endswith(" :"):
            names, _, typ = raw.partition(" :")
            entries.append([names.strip(), typ.strip()])
        else:
            entries.append(["", raw.strip()])  # e.g. a message line
    hyps, goal = [], None
    for names, typ in entries:
        if names == "⊢":
            goal = typ
        elif names:
            for name in names.split():
                hyps.append((name, typ))
    return hyps, goal


_SIG = re.compile(r"^(?:(ℕ|ℤ|ℝ)\s*→\s*)+(ℕ|ℤ|ℝ)$")


def build_model(binder_hyps: list[tuple[str, str]], py_setup: str = "") -> tuple[Model, list]:
    """Variables, functions and standing facts from the binder part of a goal display.

    Returns (model, constraints) where constraints are parsed binder facts that candidate values must satisfy."""
    m = Model()
    constraints = []
    facts = []
    for name, typ in binder_hyps:
        if typ in _TYPES:
            m.var_types[name] = _TYPES[typ]
        elif _SIG.match(typ):
            parts = [_TYPES[p.strip()] for p in typ.split("→")]
            m.fun_sigs[name] = (parts[:-1], parts[-1])
        else:
            facts.append(typ)
    if py_setup:
        m.py_funcs = parse_py_setup(py_setup)
    for typ in facts:
        try:
            node = parse_lean(typ)
        except Unsupported:
            m.unparsed.append(typ)
            continue
        try:
            if not _add_rule(m, node):
                constraints.append(node)
        except Exception:  # noqa: BLE001 - an odd fact must not break the model
            m.unparsed.append(typ)
    return m, constraints


def _add_rule(m: Model, node) -> bool:
    """Record a defining fact of a function: `F c = v` or `∀ p, [cond →] F (p [+ c]) = rhs`."""
    if m.py_funcs:
        return False  # hand-written definitions take over; facts are not needed
    if node[0] == "cmp" and node[1] == "=" and node[2][0] == "call" and node[2][1] in m.fun_sigs:
        name, args = node[2][1], node[2][2]
        try:
            ev = Evaluator(m)
            key = tuple(ev.value(a, {}, {}) for a in args)
            val = ev.value(node[3], {}, {})
        except Undefined:
            return False
        rest = m.fun_sigs[name][1]
        m.table[(name, key)] = float(val) if rest == "real" else val
        return True
    if node[0] == "forall":
        param, body = node[1], node[3]
        cond = None
        if body[0] == "imp":
            cond, body = body[1], body[2]
        if body[0] == "cmp" and body[1] == "=" and body[2][0] == "call" and body[2][1] in m.fun_sigs \
                and len(body[2][2]) == 1:
            arg = body[2][2][0]
            offset = None
            if arg == ("var", param):
                offset = 0
            elif arg[0] == "bin" and arg[1] == "+" and arg[2] == ("var", param) and arg[3][0] == "num":
                offset = arg[3][1]
            if offset is not None:
                m.rules.setdefault(body[2][1], []).append((param, offset, cond, body[3]))
                return True
    return False


# ---------------------------------------------------------------- search


@dataclass
class Var:
    name: str
    type: str  # nat/int/real
    min: int | None = None


def _values(v: Var):
    if v.type == "real":
        return [x for x in REAL_SAMPLES if v.min is None or x >= v.min]
    lo = v.min if v.min is not None else (0 if v.type == "nat" else -NAT_LIMIT // 2)
    return list(range(lo, max(lo, NAT_LIMIT) + 1))


def _assignments(variables: list[Var], limit: int = 20000):
    """All assignments, smallest values first, at most `limit`."""
    pools = [_values(v) for v in variables]
    if not variables:
        yield {}
        return
    combos = itertools.product(*[list(enumerate(p)) for p in pools])
    ranked = sorted(itertools.islice(combos, limit * 4), key=lambda c: sum(i for i, _ in c))
    for c in ranked[:limit]:
        yield {v.name: x for v, (_, x) in zip(variables, c)}


def fmt_num(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        s = f"{v:.2f}".rstrip("0").rstrip(".")
        return s if s not in ("0", "-0") else f"{v:.3g}"
    return str(v)


def _witness(ev: Evaluator, node, env, env_t):
    """Why `node` is false at env: (text, left value, right value), values None when not a comparison."""
    k = node[0]
    if k == "and":
        if ev.truth(node[1], env, env_t) is False:
            return _witness(ev, node[1], env, env_t)
        return _witness(ev, node[2], env, env_t)
    if k == "imp":
        return _witness(ev, node[2], env, env_t)
    if k == "cmp":
        try:
            a = ev.value(node[2], env, env_t)
            b = ev.value(node[3], env, env_t)
            ev.last_cmp = node
            return f"left side is {fmt_num(a)}, right side is {fmt_num(b)}", a, b
        except Undefined:
            pass
    return "the statement is false", None, None


def _witness_text(ev: Evaluator, node, env, env_t) -> str:
    return _witness(ev, node, env, env_t)[0]


def _trustworthy(model: Model, node, env, a, b) -> bool:
    """A counterexample is only shown if its numbers really say what they claim. Integers always do. For
    reals, two values that print the same are believed only when exact arithmetic (fractions, nothing
    transcendental) confirms they are equal and the comparison is one an equality breaks (≠, <, >): so x = 1
    breaks (x - 1)² > 0, but log₂(2ᵐ + 1) "equal to" m in floating point does not break ≠."""
    if a is None or b is None:
        return True
    if isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool) and not isinstance(b, bool):
        return True
    if fmt_num(a) != fmt_num(b):
        return True
    if node is None or node[1] not in ("≠", "<", ">"):
        return False
    try:
        ex = Evaluator(model, exact=True)
        return ex.value(node[2], env, {}) == ex.value(node[3], env, {})
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Found:
    assignment: dict
    text: str
    # the comparison the text is about (a node of the target tree) and its two values, when it is one
    cmp: tuple | None = None
    left: object = None
    right: object = None


@dataclass
class Outcome:
    found: Found | None = None
    evaluated: int = 0  # assignments where every constraint held and the target had a definite value
    skipped: str | None = None  # why no search was done


def free_vars(node, bound=frozenset()) -> set[str]:
    """Names used as variables in a tree (function names and bound names excluded)."""
    out: set[str] = set()
    if not isinstance(node, tuple):
        return out
    k = node[0]
    if k == "var":
        return set() if node[1] in bound else {node[1]}
    if k in ("forall", "exists"):
        extra = free_vars(node[2][1], bound) if isinstance(node[2], tuple) else set()
        return extra | free_vars(node[3], bound | {node[1]})
    for part in node[1:]:
        if isinstance(part, tuple):
            out |= free_vars(part, bound)
        elif isinstance(part, list):
            for p in part:
                out |= free_vars(p, bound)
    return out


def connected_vars(target, constraints: list, avoid=None) -> set[str]:
    """Variables of the target, plus those tied to them through constraints (a fact about u and v matters
    for a search over u)."""
    wanted = free_vars(target) | (free_vars(avoid) if avoid is not None else set())
    changed = True
    while changed:
        changed = False
        for c in constraints:
            fv = free_vars(c)
            if fv & wanted and not fv <= wanted:
                wanted |= fv
                changed = True
    return wanted


def search_detail(model: Model, variables: list[Var], target, constraints: list, avoid=None,
                  max_vars: int = 3) -> Outcome:
    """Smallest assignment where every constraint is definitely true and `target` is definitely false.
    `avoid` (optional): a condition that must be definitely false too (to break a side condition).
    Searches the target's variables and every variable tied to them by a constraint; constraints about
    unrelated variables are irrelevant and left out. Too many variables: no search."""
    try:
        wanted = connected_vars(target, constraints, avoid)
        known = {v.name for v in variables}
        if wanted - known - set(model.fun_sigs) - set(model.py_funcs):
            return Outcome(skipped="a name we cannot give values to")
        variables = [v for v in variables if v.name in wanted]
        if len(variables) > max_vars:
            return Outcome(skipped="too many variables")
        names = {v.name for v in variables}
        constraints = [c for c in constraints if free_vars(c) <= names]
        ev = Evaluator(model)
        model.work = 0
        model._memo = {}
        out = Outcome()
        for env in _assignments(variables):
            if model.work > MAX_WORK:
                break
            if avoid is not None and ev.truth(avoid, env) is not False:
                continue
            t = ev.truth(target, env)
            if t is None:
                continue
            if not all(ev.truth(c, env) is True for c in constraints):
                continue
            out.evaluated += 1
            if t is True:
                continue
            ev.last_cmp = None
            text, a, b = _witness(ev, target, env, {})
            if not _trustworthy(model, ev.last_cmp, env, a, b):
                continue
            own = free_vars(target) | (free_vars(avoid) if avoid is not None else set())
            label = ", ".join(f"{k} = {fmt_num(v)}" for k, v in env.items() if k in own)
            out.found = Found(env, f"{label}: {text}" if label else text, ev.last_cmp, a, b)
            return out
        return out
    except Exception:  # noqa: BLE001 - the numeric layer never takes a check down
        return Outcome(skipped="evaluation failed")


def sample_sides(model: Model, variables: list[Var], cmp, constraints: list, limit: int = 12,
                 max_vars: int = 3) -> list[tuple[dict, object, object]]:
    """Both sides of the comparison `cmp` at up to `limit` assignments where every constraint is definitely
    true, smallest values first: [(assignment, left value, right value)]. Used to describe how the two sides
    of a false line differ. Anything that cannot be evaluated is left out; any failure gives []."""
    try:
        if not (isinstance(cmp, tuple) and cmp and cmp[0] == "cmp"):
            return []
        wanted = connected_vars(cmp, constraints)
        known = {v.name for v in variables}
        if wanted - known - set(model.fun_sigs) - set(model.py_funcs):
            return []
        variables = [v for v in variables if v.name in wanted]
        if len(variables) > max_vars:
            return []
        names = {v.name for v in variables}
        constraints = [c for c in constraints if free_vars(c) <= names]
        ev = Evaluator(model)
        model.work = 0
        model._memo = {}
        out = []
        for env in _assignments(variables):
            if model.work > MAX_WORK or len(out) >= limit:
                break
            if not all(ev.truth(c, env) is True for c in constraints):
                continue
            try:
                a = ev.value(cmp[2], env, {})
                b = ev.value(cmp[3], env, {})
            except Exception:  # noqa: BLE001 - undefined here: skip this point
                continue
            if isinstance(a, bool) or isinstance(b, bool) or not all(isinstance(x, (int, float, Fraction))
                                                                    for x in (a, b)):
                continue
            out.append((dict(env), a, b))
        return out
    except Exception:  # noqa: BLE001
        return []


def search(model: Model, variables: list[Var], target, constraints: list, avoid=None) -> Found | None:
    return search_detail(model, variables, target, constraints, avoid).found
