"""Lean agent: confirmed lines -> ProofSpec. Spec: docs/backend-plan.md, part 2.

The model is slow (about 8 tokens/s on CPU) and weak at Lean, so code does everything it can:
  1. chain expansion ("= x" continues the line above), in code;
  2. sorting out headings, prose and unreadable lines, in code (they never reach the model);
  3. ONE structured-output call writes binders, goal and, per line, kind + Lean;
  4. deterministic clean-up of what the model wrote (ceilings in ℕ, "Put k = e", real types, kinds), each rule
     written so that it never changes what the student wrote: when a rule cannot apply cleanly it does nothing,
     and Lean or the repair call gets the chance to object;
  5. readbacks, variables, title and goal_readback derived in code from the Lean (the readback says exactly what
     is checked; where the renderer does not know a construct, the student's own line is shown instead);
  6. guard + binder check + one Lean compile check (one `example ... := sorry` per statement, autoImplicit off);
  7. at most two repair calls for statements that failed or are missing; still failing -> lean = None.
Golden store, `only_steps` re-formalisation and a never-raising fallback complete the contract.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config, guard, lean_runner, llm
from .lean_runner import HEADER, run_lean
from .schemas import Line, ProofSpec, StepSpec, Variable

PROMPTS = Path(__file__).resolve().parent / "prompts"
MAX_MODEL_CALLS = 3

# Extra options for the compile check only. autoImplicit is off so a name the model forgot to bind is an
# error here instead of silently becoming a universally quantified variable.
CHECK_PRELUDE = "set_option autoImplicit false\n\n"


class LeanUnavailable(RuntimeError):
    """Lean could not give an answer (missing, timed out, crashed). The agent then falls back at once."""


# ------------------------------------------------------------------ text helpers

RELATIONS = ("<=", ">=", "≤", "≥", "⩽", "⩾", "≠", "=", "<", ">")
_REL_CHARS = set("=≤≥⩽⩾≠<>")
_OPEN, _CLOSE = "([{⌈⌊", ")]}⌉⌋"


def _depths(text: str) -> list[int]:
    """Bracket depth before each character."""
    out, depth = [], 0
    for ch in text:
        if ch in _CLOSE:
            depth = max(0, depth - 1)
        out.append(depth)
        if ch in _OPEN:
            depth += 1
    return out


def _match_close(s: str, i: int) -> int:
    """Index of the bracket closing the one opened at s[i]; -1 if none."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] in _OPEN:
            depth += 1
        elif s[j] in _CLOSE:
            depth -= 1
            if depth == 0:
                return j
    return -1


def _wrapped(e: str) -> bool:
    """Is the whole of `e` one bracket group, "( … )"?"""
    return e.startswith("(") and e.endswith(")") and _match_close(e, 0) == len(e) - 1


def _unwrap(e: str) -> str:
    e = e.strip()
    while _wrapped(e):
        e = e[1:-1].strip()
    return e


def _split_top(s: str, sep: str) -> list[str]:
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth -= 1
        if ch == sep and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    parts.append(cur.strip())
    return parts


def _top_level(s: str) -> str:
    """`s` with everything inside brackets blanked out."""
    return "".join(ch if d == 0 and ch not in _OPEN else "_" for ch, d in zip(s, _depths(s)))


def _search_top(pattern: re.Pattern, text: str, start: int = 0) -> re.Match | None:
    """First match of `pattern` at bracket depth 0."""
    depths = _depths(text)
    for m in pattern.finditer(text, start):
        if depths[m.start()] == 0:
            return m
    return None


def _relation_spans(text: str) -> list[tuple[int, int]]:
    """Top-level (outside brackets) relation symbols as (start, end) spans. `->`/`=>`/`→` are not relations."""
    spans, depth, i = [], 0, 0
    while i < len(text):
        ch = text[i]
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(0, depth - 1)
        elif depth == 0 and ch in _REL_CHARS:
            two = text[i : i + 2]
            if two in ("<=", ">="):
                spans.append((i, i + 2))
                i += 2
                continue
            if ch == ">" and i > 0 and text[i - 1] in "-=":  # -> or =>
                pass
            elif ch == "=" and i + 1 < len(text) and text[i + 1] == ">":  # =>
                pass
            else:
                spans.append((i, i + 1))
        i += 1
    return spans


def starts_with_relation(text: str) -> bool:
    t = text.lstrip()
    return bool(t) and any(t.startswith(r) for r in RELATIONS) and not t.startswith(("=>", "->"))


def has_relation(text: str) -> bool:
    return bool(_relation_spans(text))


# ------------------------------------------------------------------ 1. chain expansion

# Trailing words that mean "the next line continues my argument, not my expression".
_CONNECTIVE_END = re.compile(r"(,|:|\b(so|hence|thus|therefore|then|that|giving|gives|and|follows))\s*$", re.I)
_ARROW = re.compile(r"→|⇒|=>|->")
# Prose after the maths: cut the expression there (only outside brackets).
_PROSE_CUT = re.compile(
    r",\s|\s(for|so|hence|thus|which|because|since|as|by|holds|is|true|where|when|if|∀)\b|\s∀|\s\(?(LHS|RHS)\)?",
    re.I,
)
_MATH_WORDS = {"log", "ln", "sqrt", "exp", "sin", "cos", "tan", "max", "min", "mod", "choose", "div"}
_REASON = re.compile(r",?\s+(since|because)\b", re.I)
_LEADING_REASON = re.compile(r"^\s*(since|because|as)\b", re.I)


def _is_prose(inner: str) -> bool:
    return any(w.lower() not in _MATH_WORDS for w in re.findall(r"[A-Za-z]{2,}", inner))


def _strip_remarks(text: str) -> str:
    """Drop trailing bracketed remarks: "(LHS)", "(IH)", "(by IH, since k ≥ 1)". Function arguments stay."""
    t = text.strip().rstrip(" .;")
    while t.endswith(")"):
        depth, start = 0, -1
        for i in range(len(t) - 1, -1, -1):
            if t[i] == ")":
                depth += 1
            elif t[i] == "(":
                depth -= 1
                if depth == 0:
                    start = i
                    break
        if start < 0:
            break
        before = t[:start]
        if _is_prose(t[start + 1 : -1]) and (start == 0 or before.endswith(" ")):
            t = before.rstrip(" .;,")
        else:
            break
    return t


def _chain_source(text: str) -> str | None:
    """The part of an earlier line a chain can continue, or None if this line is to be skipped
    (it ends in a connective such as "…, so", or it is an implication "a ⇒ b")."""
    t = _strip_remarks(text)
    if not t or _CONNECTIVE_END.search(t) or _ARROW.search(t):
        return None
    if _LEADING_REASON.match(t):  # "Since X, Y": the chain is Y
        parts = _split_top(t, ",")
        if len(parts) < 2:
            return None
        t = ",".join(parts[1:]).strip()
    m = _search_top(_REASON, t)  # "Y, because X": the chain is Y
    if m:
        t = t[: m.start()].rstrip(" .;,")
    return t or None


def last_expression(text: str) -> str | None:
    """The expression after the last top-level relation, without trailing prose or remarks.

    None if the line ends in a connective ("..., so") or has no relation.
    """
    t = _strip_remarks(text)
    if not t or _CONNECTIVE_END.search(t):
        return None
    spans = _relation_spans(t)
    if not spans:
        return None
    m = _search_top(_PROSE_CUT, t, spans[0][1])  # "= 2 log₂ 2, which completes ..."
    if m:
        t = t[: m.start()].rstrip(" .;,")
        spans = [s for s in spans if s[1] <= len(t)]
        if not spans:
            return None
    expr = t[spans[-1][1] :].strip(" .;,")
    return expr or None


def expand_chains(texts: list[str]) -> list[str]:
    """Give every line that starts with a relation its left side: the last expression of the line it continues.

    That is the nearest earlier line that is not skipped (see `_chain_source`); its reasons ("since …",
    "because …") and bracketed remarks are cut off first. Line count and order never change.
    """
    out: list[str] = []
    for i, text in enumerate(texts):
        if starts_with_relation(text):
            lhs = None
            for j in range(i - 1, -1, -1):
                src = _chain_source(out[j])
                if src is None:
                    continue
                lhs = last_expression(src)
                break
            out.append(f"{lhs} {text.strip()}" if lhs else text.strip())
        else:
            out.append(text.strip())
    return out


# ------------------------------------------------------------------ 2. sorting lines in code


def _norm(s: str) -> str:
    return re.sub(r"[\s.,;:]+", "", s).lower()


def _claim_core(claim: str) -> str:
    """The claim without its quantifier: "T(n) ≤ 2 log₂ n for all n ≥ 2" -> "T(n) ≤ 2 log₂ n"."""
    return re.split(r"\s+(for\s+all|for\s+every|∀)|,\s*with\b", claim, maxsplit=1, flags=re.I)[0]


_MATH_BEFORE = set("+-−*·×/^=≤≥<>≠⇒→0123456789½√")
_MATH_AFTER = _MATH_BEFORE | set("(⌈⌊²³ⁿᵏ⁺⁻⁰¹⁴⁵⁶⁷⁸⁹")
_QUANT_NORM = re.compile(r"(∀|forall|forevery|forsome)[a-z]\w*(≥|>|∈|≤)?[\w⁺]*")


def restates_claim(text: str, claim: str) -> bool:
    """The line states the theorem itself and nothing else ("iii) T(n) ≤ 2 log₂ n  ∀n ≥ 2")."""
    raw = _claim_core(claim)
    if not has_relation(raw) or re.search(r"\b(assum|suppos)", text, re.I):
        return False
    core, line = _norm(raw), _norm(text)
    i = line.find(core)
    if len(core) < 4 or i < 0:
        return False
    before = line[i - 1] if i else ""
    after = line[i + len(core)] if i + len(core) < len(line) else ""
    if before in _MATH_BEFORE or after in _MATH_AFTER:  # "… = 2ⁿ − 1 + 1": more maths around the claim
        return False
    rest = _QUANT_NORM.sub("", line[:i] + " " + line[i + len(core) :])
    return not has_relation(rest)  # "T(k+1) = 2ᵏ⁺¹ − 1, so T(n) = 2ⁿ − 1" also makes a claim of its own


_QUANT_PHRASE = re.compile(r"\b(?:true\s+|holds\s+|valid\s+)?for\s+(?:all\s+|every\s+|some\s+)?[A-Za-z]\w*\s*(?:=|≥|>|≤|∈)\s*[\w+⁺]+"
                           r"|∀\s*[A-Za-z]\w*\s*(?:≥|>|≤|∈)\s*[\w⁺]+", re.I)


def maths_relation(text: str) -> bool:
    """A relation outside phrases like "true for n = 1" or "∀n ≥ 1" (which state no step)."""
    return has_relation(_QUANT_PHRASE.sub(" ", text))


def presort(lines: list[Line], expanded: list[str], claim: str) -> dict[int, str]:
    """Kinds decided in code: {n: "note" | "unreadable"}. Every other line goes to the model."""
    kinds: dict[int, str] = {}
    for line, text in zip(lines, expanded):
        if line.unreadable:
            kinds[line.n] = "unreadable"
        elif not has_relation(text) or (claim and restates_claim(text, claim)):
            kinds[line.n] = "note"
    return kinds


# ------------------------------------------------------------------ binders

_TYPES = {"ℕ": "nat", "ℤ": "int", "ℝ": "real"}
_FUN_TYPE = re.compile(r"[ℕℤℝ](→[ℕℤℝ])+")


def parse_binder_groups(binders: str) -> list[tuple[str, list[str], str]] | None:
    """[(bracket, names, type)] for a binder list, tolerant of spacing. None if it is not a binder list."""
    s, i, groups = binders.strip(), 0, []
    while i < len(s):
        if s[i].isspace():
            i += 1
            continue
        if s[i] not in "([{":
            return None
        j = _match_close(s, i)
        if j < 0:
            return None
        inner = s[i + 1 : j]
        colon = next((k for k, (c, d) in enumerate(zip(inner, _depths(inner))) if c == ":" and d == 0), -1)
        if colon < 0:
            return None
        names, typ = inner[:colon].split(), inner[colon + 1 :].strip()
        if not names or not typ:
            return None
        groups.append((s[i], names, typ))
        i = j + 1
    return groups or None


def format_binders(groups: list[tuple[str, list[str], str]]) -> str:
    close = {"(": ")", "[": "]", "{": "}"}
    return " ".join(f"{o}{' '.join(n)} : {t}{close[o]}" for o, n, t in groups)


def _groups(binders: str) -> list[tuple[str, list[str], str]]:
    return parse_binder_groups(binders or "") or []


def split_binders(binders: str) -> list[str]:
    return [f"{' '.join(n)} : {t}" for _, n, t in _groups(binders)]


def function_names(binders: str) -> list[str]:
    return [n for _, names, t in _groups(binders) if _FUN_TYPE.fullmatch(t.replace(" ", "")) for n in names]


def nat_function_names(binders: str) -> set[str]:
    return {n for _, names, t in _groups(binders) if _FUN_TYPE.fullmatch(t.replace(" ", ""))
            and t.replace(" ", "").startswith("ℕ") for n in names}


def bound_names(binders: str) -> set[str]:
    return {n for _, names, _ in _groups(binders) for n in names}


def _bound_of(h: str, variables: dict[str, Variable]) -> tuple[str, int] | None:
    """`2 ≤ n`, `n ≥ 2`, `0 < n`, `n > 1` -> ("n", lowest value) for an integer variable."""
    h = h.replace(" ", "")
    m = re.fullmatch(r"(-?\d+)(≤|<)([A-Za-z]\w*)", h)
    if m:
        c, op, var = int(m.group(1)), m.group(2), m.group(3)
    else:
        m = re.fullmatch(r"([A-Za-z]\w*)(≥|>)(-?\d+)", h)
        if not m:
            return None
        var, op, c = m.group(1), m.group(2), int(m.group(3))
    v = variables.get(var)
    if not v or v.type not in ("nat", "int"):
        return None
    return var, c + 1 if op in ("<", ">") else c


def variables_from_binders(binders: str) -> list[Variable]:
    variables: dict[str, Variable] = {}
    hyps = []
    for _, names, typ in _groups(binders):
        if typ.strip() in _TYPES:
            for name in names:
                variables[name] = Variable(name=name, type=_TYPES[typ.strip()])
        else:
            hyps.append(typ)
    for h in hyps:
        b = _bound_of(h, variables)
        if b:
            v = variables[b[0]]
            v.min = b[1] if v.min is None else max(v.min, b[1])
    return list(variables.values())


_CLAIM_BOUND = re.compile(r"(?:for\s+all|for\s+every|∀)\s*([A-Za-z]\w*)\s*(≥|>)\s*(\d+)", re.I)


def _is_definition(h: str, functions: set[str]) -> bool:
    """`F c = v`, or `∀ m : ℕ, cond → … → F (…) = …`: a defining fact of a function from the binders."""
    body = h.strip()
    m = re.match(r"^∀\s*[^,]+,\s*(.*)$", body)
    if m:
        body = _split_top(m.group(1), "→")[-1]
    m = re.match(r"^([A-Za-z]\w*)\b", body)
    if not m or m.group(1) not in functions:
        return False
    spans = _relation_spans(body)
    return len(spans) == 1 and body[spans[0][0] : spans[0][1]] == "="


def check_binders(binders: str, claim: str = "") -> str | None:
    """What the binders may say: variables, functions, a function's defining facts, lower bounds on variables.

    Nothing else (no `False`, no extra hypotheses), and the bound must be the claim's own: `(hn : 3 ≤ n)` for a
    claim "for all n ≥ 2" would silently prove the demo's faulty step. Returns a reason, or None if fine.
    """
    groups = parse_binder_groups(binders)
    if not groups:
        return "the binders must be bracketed groups like (n : ℕ)"
    functions, variables = set(), {}
    for _, names, typ in groups:
        t = typ.replace(" ", "")
        if t in _TYPES:
            for name in names:
                variables[name] = Variable(name=name, type=_TYPES[t])
        elif _FUN_TYPE.fullmatch(t):
            functions.update(names)
    for _, names, typ in groups:
        t = typ.replace(" ", "")
        if t in _TYPES or _FUN_TYPE.fullmatch(t):
            continue
        if re.search(r"\bFalse\b", typ):
            return f"the hypothesis ({' '.join(names)} : {typ}) is not allowed"
        if not (_is_definition(typ, functions) or _bound_of(typ, variables)):
            return (f"the hypothesis ({' '.join(names)} : {typ}) is neither a definition from the context nor "
                    "a lower bound on a variable; leave it out")
    m = _CLAIM_BOUND.search(claim or "")
    if m:
        want = int(m.group(3)) + (1 if m.group(2) == ">" else 0)
        mins = {v.name: v.min for v in variables_from_binders(binders) if v.min is not None}
        if not mins:
            return f"the claim is for {m.group(1)} ≥ {want}; the binders must state that bound"
        for name, lo in mins.items():
            if lo != want:
                return f"the binders assume {name} ≥ {lo}, but the claim is for {m.group(1)} ≥ {want}"
    return None


# ------------------------------------------------------------------ readbacks (code, from the Lean)


@dataclass
class _Ctx:
    known: bool = False  # binders were given and parsed
    functions: set = field(default_factory=set)
    nat_functions: set = field(default_factory=set)
    real_names: set = field(default_factory=set)  # real variables and real-valued functions


def render_context(binders: str | None = None, functions=()) -> _Ctx:
    groups = parse_binder_groups(binders or "") if binders else None
    if not groups:
        return _Ctx(functions=set(functions))
    ctx = _Ctx(known=True)
    for _, names, typ in groups:
        t = typ.replace(" ", "")
        if _FUN_TYPE.fullmatch(t):
            ctx.functions.update(names)
            if t.startswith("ℕ"):
                ctx.nat_functions.update(names)
            if t.endswith("ℝ"):
                ctx.real_names.update(names)
        elif t == "ℝ":
            ctx.real_names.update(names)
    return ctx


def _strip_casts(s: str, types=None, keep_brackets: bool = False) -> str:
    """((e : ℕ) : ℝ) -> e ; (n : ℝ) -> n ; ↑x -> x. Keeps brackets only around compound expressions.
    `types` limits which ascriptions are removed (default all of ℕ ℤ ℝ)."""
    types = types or _TYPES
    if types is _TYPES:
        s = s.replace("↑", "")
    start = 0
    while True:
        i = s.find("(", start)
        if i < 0:
            return s
        j = _match_close(s, i)
        if j < 0:
            return s
        inner = s[i + 1 : j]
        colon = next((k for k, (c, d) in enumerate(zip(inner, _depths(inner))) if c == ":" and d == 0), -1)
        if colon >= 0 and inner[colon + 1 :].strip() in types:
            body = inner[:colon].strip()
            simple = not keep_brackets and not any(
                op in _top_level(body) for op in (" + ", " - ", " * ", " / ", " ^ ", " ≤ ", " = "))
            s = s[:i] + (body if simple else f"({body})") + s[j + 1 :]
            start = i  # look again at the same place: the body may hold more casts
        else:
            start = i + 1


_LOW_PREC = re.compile(r"\s[+\-−]\s|[=≤≥<>≠]")


def _nat_divisions(s: str, ctx: _Ctx, in_nat: bool) -> str:
    """Show ℕ division as it is checked: ⌈x/d⌉ for (x + (d-1)) / d, ⌊a/b⌋ otherwise. A region is ℕ when it is
    ascribed `: ℕ`, is an argument of a function on ℕ, or (`in_nat`) the whole conjunct is natural numbers."""
    out, i = "", 0
    while i < len(s):
        ch = s[i]
        if ch == "(":
            j = _match_close(s, i)
            if j < 0:
                return s
            inner = s[i + 1 : j]
            colon = next((k for k, (c, d) in enumerate(zip(inner, _depths(inner))) if c == ":" and d == 0), -1)
            if colon >= 0:
                typ = inner[colon + 1 :].strip()
                new = _nat_divisions(inner[:colon].strip(), ctx, typ == "ℕ") + " : " + typ
            else:
                prev = re.search(r"([A-Za-z_]\w*)\s*$", out)
                arg_of_nat_fn = bool(prev and prev.group(1) in ctx.nat_functions)
                new = _nat_divisions(inner, ctx, in_nat or arg_of_nat_fn)
            out += "(" + new + ")"
            i = j + 1
        else:
            out += ch
            i += 1
    return _render_divs(out) if in_nat else out


def _render_divs(s: str) -> str:
    """Rewrite each top-level `L / R` of a ℕ expression as ⌈…⌉ or ⌊…⌋."""
    while True:
        depths = _depths(s)
        k = next((m.start() for m in re.finditer(r" / ", s) if depths[m.start()] == 0), -1)
        if k < 0:
            return s
        # left operand: back to the previous + − or relation at depth 0 (/ and * bind tighter)
        left_start = 0
        for m in _LOW_PREC.finditer(s[:k]):
            if depths[m.start()] == 0:
                left_start = m.end()
        left = s[left_start:k].strip()
        rest = s[k + 3 :]
        if rest.startswith("("):
            r_end = _match_close(rest, 0) + 1
        else:
            mm = re.match(r"[\w.]+", rest)
            r_end = mm.end() if mm else 0
        right = rest[:r_end]
        if not left or not right:
            return s
        lead = s[:left_start] + (" " if left_start and not s[:left_start].endswith(" ") else "")
        mm = re.fullmatch(r"\((.+) \+ (\d+)\)", left)
        if mm and right.isdigit() and int(mm.group(2)) == int(right) - 1 and int(right) > 1:
            x = mm.group(1).strip()
            new = f"⌈{'(' + x + ')' if ' ' in x else x}/{right}⌉"
        else:
            new = f"⌊{left}/{right}⌋"
        s = lead + new + rest[r_end:]


_SUPERS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_UNKNOWN_CHARS = re.compile(r"[∃¬→↦⇒λ%!∑∏∈↑:;{}\[\]#@$`?∘]|=>|->|\bfun\b")
_OK_WORDS = {"log₂", "ln", "C", "for", "all", "with", "and"}


def _readable(s: str, ctx: _Ctx) -> bool:
    """No Lean syntax left: only maths a student reads."""
    if _UNKNOWN_CHARS.search(s):
        return False
    for w in re.findall(r"[A-Za-z_][\w.']*", s):
        w = w.rstrip("⁰¹²³⁴⁵⁶⁷⁸⁹")  # k², 2ᵏ
        if re.fullmatch(r"[A-Za-z][₀-₉0-9']*", w) or w in _OK_WORDS or w in ctx.functions:
            continue
        if re.fullmatch(r"log_\d+", w):
            continue
        return False
    return True


def _render_conjunct(p: str, ctx: _Ctx) -> str | None:
    has_real = ("ℝ" in p or "Real." in p or "√" in p or "π" in p
                or any(re.search(rf"(?<![\w.]){re.escape(r)}(?![\w.])", p) for r in ctx.real_names))
    s = _nat_divisions(p, ctx, ctx.known and not has_real)
    s = _strip_casts(s)
    s = re.sub(r"Real\.logb\s+2\s+", "log₂ ", s)
    s = re.sub(r"Real\.logb\s+(\d+)\s+", r"log_\1 ", s)
    s = s.replace("Real.log ", "ln ").replace("Real.sqrt ", "√").replace("Real.pi", "π")
    s = re.sub(r"Nat\.choose\s+(\w+|\([^()]*\))\s+(\w+|\([^()]*\))", r"C(\1, \2)", s)
    for f in sorted(ctx.functions, key=len, reverse=True):
        s = re.sub(rf"(?<![\w.]){re.escape(f)}\s+([A-Za-z0-9_]+)\b", rf"{f}(\1)", s)
        s = re.sub(rf"(?<![\w.]){re.escape(f)}\s+\(", f"{f}(", s)
        s = re.sub(rf"(?<![\w.]){re.escape(f)}\s+([⌈⌊][^⌉⌋]*[⌉⌋])", rf"{f}(\1)", s)
    s = re.sub(r"\s*\^\s*(\d+)\b", lambda mm: mm.group(1).translate(_SUPERS), s)
    s = re.sub(r"\s*\^\s*", "^", s)
    s = re.sub(r"\s+", " ", s.replace(" * ", "·")).strip()
    return s if _readable(s, ctx) else None


def lean_to_text(lean: str, functions=(), *, binders: str | None = None) -> str | None:
    """A readable rendering of a Lean proposition for students: exactly what will be checked.

    None when the proposition uses a construct this renderer does not know (the caller then shows the student's
    own line). Pass `binders` so ℕ division can be told from real division."""
    ctx = render_context(binders, functions)
    s = lean.strip()
    m = re.match(r"^∀\s*\(?\s*([A-Za-z]\w*(?:\s+[A-Za-z]\w*)*)\s*(?::\s*([ℕℤℝ]))?\s*\)?\s*,\s*(.*)$", s)
    if m:
        names, body = m.group(1).split(), m.group(3)
        if m.group(2) == "ℝ":
            ctx = _Ctx(ctx.known, ctx.functions, ctx.nat_functions, ctx.real_names | set(names))
        parts = _split_top(body, "→")
        rendered = [_render_prop(p, ctx) for p in parts]
        if any(r is None for r in rendered):
            return None
        conds, concl = rendered[:-1], rendered[-1]
        return f"for all {' '.join(names)}" + (f" with {', '.join(conds)}" if conds else "") + f": {concl}"
    return _render_prop(s, ctx)


def _render_prop(s: str, ctx: _Ctx) -> str | None:
    parts = [_render_conjunct(p, ctx) for p in _split_top(s, "∧")]
    return None if any(p is None for p in parts) else ", and ".join(parts)


def readback_for(kind: str, lean: str | None, text: str, binders: str = "") -> str:
    if kind == "unreadable":
        return "This line could not be read."
    if kind == "note":
        return "No claim to check."
    if lean is None:
        return text  # translation failed: show what the student wrote, we checked nothing
    r = lean_to_text(lean, binders=binders)
    if r is None:
        r = text  # a construct the renderer does not know: never show Lean syntax
    return ("Assumed: " if kind == "assumption" else "") + r


# ------------------------------------------------------------------ 3. the model call

STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "n": {"type": "integer"},
        "kind": {"type": "string", "enum": ["claim", "assumption", "note"]},
        "lean": {"type": "string"},
    },
    "required": ["n", "kind", "lean"],
}
FORMALISE_SCHEMA = {
    "type": "object",
    "properties": {
        "binders": {"type": "string"},
        "goal": {"type": "string"},
        "steps": {"type": "array", "items": STEP_SCHEMA},
    },
    "required": ["binders", "goal", "steps"],
}
REPAIR_SCHEMA = {
    "type": "object",
    "properties": {
        "binders": {"type": "string"},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"n": {"type": "integer"}, "lean": {"type": "string"}},
                "required": ["n", "lean"],
            },
        },
    },
    "required": ["binders", "steps"],
}


def _read(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8").strip()


def user_message(context: str, claim: str, numbered: list[tuple[int, str]]) -> str:
    out = [f"Context: {context or '(none)'}", f"Claim: {claim or '(not given)'}", "Lines:"]
    out += [f"{n}: {t}" for n, t in numbered]
    return "\n".join(out)


def build_messages(context: str, claim: str, numbered: list[tuple[int, str]]) -> list[dict]:
    messages = [{"role": "system", "content": _read("lean_system.md")}]
    for ex in json.loads(_read("lean_examples.json")):
        messages.append({"role": "user", "content": user_message(ex["context"], ex["claim"], ex["lines"])})
        messages.append({"role": "assistant", "content": json.dumps(ex["reply"], ensure_ascii=False)})
    messages.append({"role": "user", "content": user_message(context, claim, numbered)})
    return messages


def num_predict_for(n_lines: int) -> int:
    # binders + goal ~ 110 tokens; one step ~ 45 tokens (JSON keys + one Lean statement); margin for conjunctions.
    return min(1400, 160 + 60 * n_lines)


def parse_reply(text: str) -> dict[str, Any] | None:
    """Parse the model's JSON. A reply cut off by num_predict keeps its complete step objects."""
    try:
        d = json.loads(text)
        return d if isinstance(d, dict) else None
    except (ValueError, TypeError):
        pass
    d: dict[str, Any] = {}
    for key in ("binders", "goal"):
        m = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)"', text or "")
        if m:
            d[key] = json.loads(f'"{m.group(1)}"')
    steps = []
    for m in re.finditer(r"\{[^{}]*\"n\"\s*:\s*\d+[^{}]*\}", text or ""):
        try:
            steps.append(json.loads(m.group(0)))
        except ValueError:
            pass
    if steps:
        d["steps"] = steps
    return d if "binders" in d else None


def _steps_of(reply: dict) -> list[dict]:
    steps = reply.get("steps")
    return [s for s in steps if isinstance(s, dict) and isinstance(s.get("n"), int)] if isinstance(steps, list) else []


def _call(role: str, messages: list[dict], schema: dict, num_predict: int, trace: list | None) -> dict | None:
    try:
        reply = llm.chat(
            config.TEXT_MODEL,
            messages,
            role=role,
            format=schema,
            options={"temperature": 0, "num_predict": num_predict, "num_ctx": 8192},
            timeout=900,
        )
    except llm.LLMError as e:
        _log(trace, "model_error", role=role, error=str(e)[:300])
        return None
    parsed = parse_reply(reply.text)
    _log(trace, "model_call", role=role, seconds=round(reply.seconds, 1), prompt_tokens=reply.prompt_tokens,
         output_tokens=reply.output_tokens, cached=reply.cached, parsed=parsed is not None, raw=reply.text)
    return parsed


def _log(trace: list | None, event: str, **kw) -> None:
    if trace is not None:
        trace.append({"event": event, **kw})


# ------------------------------------------------------------------ 4. deterministic clean-up

_ROUNDING = re.compile(r"[⌈⌉⌊⌋]|\bceil|\bfloor", re.I)


def wants_reals(context: str, texts: list[str]) -> bool:
    """A proof with no ceiling/floor is about real (rational) arithmetic: ½(3k²−k) is not floor division."""
    return not _ROUNDING.search(context + " " + " ".join(texts))


def realify_binders(binders: str) -> str | None:
    """(T : ℕ → ℕ) -> (T : ℕ → ℝ), any spacing. None if the pass cannot be applied completely (a binder list it
    cannot read, or another function that would stay integer-valued): then it is not applied at all."""
    groups = parse_binder_groups(binders)
    if groups is None:
        return None
    new = []
    for o, names, typ in groups:
        t = typ.replace(" ", "")
        if t == "ℕ→ℕ":
            typ = "ℕ → ℝ"
        elif _FUN_TYPE.fullmatch(t) and not t.endswith("ℝ"):
            return None
        new.append((o, names, typ))
    return format_binders(new)


def realify(stmt: str, functions: list[str]) -> str:
    """Give each conjunct with no real anchor a real left side: `(a : ℝ) = b`, so literals and variables are
    cast at the leaves. Conjuncts mentioning a (now real-valued) function, ℝ, or starting with ∀/∃ are kept."""
    out = []
    for p in _split_top(stmt, "∧"):
        has_fn = any(re.search(rf"(?<![\w.]){re.escape(f)}(?![\w.])", p) for f in functions)
        spans = _relation_spans(p)
        if "ℝ" in p or has_fn or p.startswith(("∀", "∃")) or not spans:
            out.append(p)
            continue
        i = spans[0][0]
        out.append(f"({p[:i].strip()} : ℝ) {p[i:].strip()}")
    return " ∧ ".join(out)


_BINDER_SEG = re.compile(r"(∀|∃|fun|λ)\s*((?:\([^()]*\)\s*)+)")


def _strip_nat_ascriptions(s: str) -> str:
    """(e : ℕ) -> (e), except in binder positions such as `∀ (k : ℕ),` which keep their type."""
    kept: list[str] = []

    def hide(m: re.Match) -> str:
        kept.append(m.group(0))
        return f"\x00{len(kept) - 1}\x00"

    s = _BINDER_SEG.sub(hide, s)
    s = _strip_casts(s, types={"ℕ": "nat"}, keep_brackets=True)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], s)


def _real_pass(binders: str, goal: str | None, leans: dict[int, str]):
    """All or nothing: returns (binders, goal, leans) with real types, or None if it cannot be applied fully."""
    b = realify_binders(binders)
    if b is None:
        return None
    funcs = function_names(b)

    def fix(s: str) -> str:  # no rounding in this proof: (e : ℕ) would make ½ floor division
        return realify(_strip_nat_ascriptions(s), funcs)

    return b, (fix(goal) if goal else goal), {n: fix(s) for n, s in leans.items()}


def fix_rounding(s: str, nat_functions=()) -> str:
    """⌈X / d⌉ -> ((X + (d-1)) / d : ℕ) and ⌊X / d⌋ -> (X / d : ℕ). The model writes ⌈ ⌉ despite the notation
    sheet, and Lean reads it as Int.ceil, which does not fit a function on ℕ. The `: ℕ` ascription means a real X
    fails to elaborate (and goes to repair) instead of silently becoming a real fraction. Directly as the argument
    of a function on ℕ the ascription is redundant and dropped."""
    def repl(m: re.Match) -> str:
        open_, inner = m.group(1), m.group(2).strip()
        mm = re.match(r"^(.*?)\s*/\s*(\d+)$", inner)
        if not mm or "/" in _top_level(mm.group(1)):
            return m.group(0)
        x, d = mm.group(1).strip(), int(mm.group(2))
        if _wrapped(x):
            x = x[1:-1].strip()
        body = f"({x} + {d - 1}) / {d}" if open_ == "⌈" and d > 1 else (f"({x}) / {d}" if " " in x else f"{x} / {d}")
        return f"({body} : ℕ)"

    s = re.sub(r"(⌈|⌊)([^⌈⌉⌊⌋]+)(⌉|⌋)", repl, s)
    for f in nat_functions:  # T (((m + 2) / 3 : ℕ)) -> T ((m + 2) / 3)
        out, i = "", 0
        for m in re.finditer(rf"(?<![\w.]){re.escape(f)}\s+\(", s):
            a = m.end() - 1
            b = _match_close(s, a)
            inner = s[a + 1 : b] if b > 0 else ""
            if b > 0 and _wrapped(inner) and inner[1:-1].rstrip().endswith(": ℕ"):
                body = inner[1:-1].rstrip()[: -len(": ℕ")].strip()
                out += s[i:a] + f"({body})"
                i = b + 1
        s = out + s[i:]
    return s


_HYP_USE = re.compile(r"\bby (the )?(strong )?(induction|inductive) hypothesis|\bby (the )?hypothesis|\bby IH\b"
                      r"|\bapplying the (induction )?hypothesis", re.I)
_ASSUME_WORD = re.compile(r"\b(assum\w*|suppos\w*|let)\b", re.I)
_DEF_WORD = re.compile(r"\b(put|let|set|define|take|write|choose)\b", re.I)


def _ascription(inner: str) -> str | None:
    """The type in "e : T" (top-level colon), else None."""
    colon = next((k for k, (c, d) in enumerate(zip(inner, _depths(inner))) if c == ":" and d == 0), -1)
    return inner[colon + 1 :].strip() if colon >= 0 else None


def _local_names(s: str) -> set[str]:
    """Names bound inside a statement by ∀ / ∃ / fun."""
    names = set()
    for m in re.finditer(r"(?:∀|∃|fun|λ)\s*([^,]+?)\s*(?:,|=>|↦)", s):
        seg = re.sub(r":[^()]*", " ", m.group(1))  # drop types
        names.update(re.findall(r"[A-Za-z]\w*", seg))
    return names


def substitute_definitions(leans: dict[int, str], bound: set[str], texts: dict[int, str] | None = None
                           ) -> tuple[dict[int, str], dict[int, tuple[str, str]]]:
    """"Put k = e": a conjunct `k = E` with k not bound anywhere is a definition, not a claim. Drop it and write
    (E : ℕ) for k on that line and every later one (what the notation sheet asks the model to do).

    A second `k = E'` on a line that says put/let/set/... ends the first definition and starts a new one; without
    such a word it is a claim about k. Returns (statements, {line: (k, E)} for lines that only define)."""
    subst: dict[str, str] = {}
    out: dict[int, str] = {}
    only_defs: dict[int, tuple[str, str]] = {}

    def apply(p: str, local: set[str]) -> str:
        for v, e in subst.items():
            if v not in local:  # never inside a ∀/∃ that binds the same name
                p = re.sub(rf"(?<![\w.]){re.escape(v)}(?![\w.])", lambda _m: e, p)
        return p

    for n in sorted(leans):
        s = leans[n]
        local = _local_names(s)
        kept, defined = [], []
        for p in _split_top(s, "∧"):
            m = re.fullmatch(r"([A-Za-z]\w*)\s*=\s*(.+)", p)
            v = m.group(1) if m else None
            redefine = v in subst and (texts is None or bool(_DEF_WORD.search(texts.get(n, ""))))
            if m and v not in bound | local and (v not in subst or redefine):
                e = apply(m.group(2).strip(), local)
                while _wrapped(e) and not _ascription(e[1:-1]):  # ((x)) -> x, but keep (x : ℕ) whole
                    e = e[1:-1].strip()
                subst.pop(v, None)
                subst[v] = e if _wrapped(e) and _ascription(e[1:-1]) == "ℕ" else f"({e} : ℕ)"
                defined.append((v, subst[v]))
                continue
            kept.append(p)
        if kept:
            out[n] = " ∧ ".join(apply(p, local) for p in kept)
        elif defined:
            only_defs[n] = defined[-1]
        else:
            out[n] = s
    return out, only_defs


def _nows(s: str) -> str:
    return re.sub(r"[\s·*]", "", s)


def states_goal(text: str, goal: str | None, binders: str = "") -> bool:
    """Does the student's line state exactly the goal? ("So T(n+1) ≤ 2 log₂(n+1), which completes …")

    The line is cut where prose starts and a leading "So/Hence/Thus/Therefore/∴" is dropped; then it must equal the
    goal's readback, ignoring only spaces, `·` and `*`."""
    if not goal:
        return False
    t = _strip_remarks(text)
    spans = _relation_spans(t)
    if not spans:
        return False
    m = _search_top(_PROSE_CUT, t, spans[0][1])
    if m:
        t = t[: m.start()]
    t = re.sub(r"^\s*(?:(?:so|hence|thus|therefore|then)\b\s*,?|∴)\s*", "", t.strip(), flags=re.I)
    g = lean_to_text(goal, binders=binders)
    return g is not None and _nows(t) == _nows(g)


def _types(real: bool, binders: str, goal: str | None, leans: dict[int, str], texts: dict[int, str] | None = None):
    """Deterministic clean-up of what the model wrote: ⌈ ⌉ in ℕ, "Put k = e", real types.
    Returns (binders, goal, leans, only_definition_lines)."""
    nat_fns = nat_function_names(binders)
    binders = fix_rounding(binders, nat_fns)
    goal = fix_rounding(goal, nat_fns) if goal else goal
    leans, only_defs = substitute_definitions({n: fix_rounding(s, nat_fns) for n, s in leans.items()},
                                              bound_names(binders), texts)
    if real:
        done = _real_pass(binders, goal, leans)
        if done is not None:
            binders, goal, leans = done
    return binders, goal, leans, only_defs


# ------------------------------------------------------------------ 5/6. guard + compile check


def _clean_lean(s: Any) -> str | None:
    if not isinstance(s, str):
        return None
    s = " ".join(s.split())  # one line, single spaces
    return s or None


def lint(stmt: str) -> str | None:
    """A model slip that elaborates but cannot be what the student wrote: a conjunct `A = A` (the same text on both
    sides, brackets included). Only `=`: a student may really write "2ⁿ ≤ 2ⁿ"."""
    for part in _split_top(stmt, "∧"):
        spans = _relation_spans(part)
        if len(spans) == 1 and part[spans[0][0] : spans[0][1]] == "=":
            i, j = spans[0]
            if _nows(_unwrap(_strip_casts(part[:i]))) == _nows(_unwrap(_strip_casts(part[j:]))):
                return (f"'{part}' has the same expression on both sides, so it is not what the line says. "
                        "Translate the line exactly as written, keeping any mistake in it")
    return None


_SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def _student_numbers(text: str) -> Counter:
    t = _QUANT_PHRASE.sub(" ", _strip_remarks(text))
    t = re.sub(r"log[₀-₉]+", "log", t)  # the base of a log is not a literal of the step
    t = re.sub(r"(?<=[A-Za-z])[₀-₉]+", "", t)  # c₁, n₀ are names (Lean writes them the same way), not numbers
    # an exponent is its own number: 1² is 1 and 2, not 12; k¹⁰ is 10
    t = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: " " + m.group(0).translate(_SUP_DIGITS) + " ", t)
    t = t.replace("½", " 2 ")
    return Counter(re.findall(r"\d+", t))


def _model_sides(lean: str) -> list[str] | None:
    """The sides of the model's statement as the student's chain a = b = c: [a, b, c]. None if a conjunct does not
    have exactly one relation."""
    s = re.sub(r"Real\.logb\s+\d+", "log", lean)
    s = re.sub(r"\(([^()]+) \+ (\d+)\) / (\d+)",  # (x + 2) / 3 is how the sheet writes ⌈x/3⌉
               lambda m: f"({m.group(1)}) / {m.group(3)}" if int(m.group(2)) == int(m.group(3)) - 1 else m.group(0), s)
    sides: list[str] = []
    for p in _split_top(s, "∧"):
        sp = _relation_spans(p)
        if len(sp) != 1:
            return None
        a, b = p[: sp[0][0]].strip(), p[sp[0][1] :].strip()
        if sides and _nows(_unwrap(_strip_casts(a))) == _nows(_unwrap(_strip_casts(sides[-1]))):
            sides.append(b)  # a = b ∧ b = c is the student's a = b = c: b counts once
        else:
            sides += [a, b]
    return sides


def _side_numbers(side: str) -> Counter:
    return Counter(re.findall(r"\d+", _strip_casts(side)))


def _model_numbers(lean: str) -> Counter | None:
    sides = _model_sides(lean)
    return None if sides is None else _side_numbers(" ".join(sides))


def _numbers_phrase(c: Counter) -> str:
    nums = sorted(c.elements(), key=lambda x: (int(x), x))
    if len(nums) == 1:
        return f"the number {nums[0]}"
    return "the numbers " + ", ".join(nums[:-1]) + f" and {nums[-1]}"


def _difference(want: Counter, got: Counter, subject: str = "it", past: bool = False) -> str:
    """What the statement has that the line does not, and the reverse, in words for the repair call."""
    extra, missing = got - want, want - got
    parts = []
    if extra:
        parts.append(f"{'added' if past else 'adds'} {_numbers_phrase(extra)}, which the line does not have")
    if missing:
        parts.append(f"{'left' if past else 'leaves'} out {_numbers_phrase(missing)}, which the line has")
    return f"{subject} " + " and ".join(parts)


def _student_sides(text: str) -> list[str]:
    t = _QUANT_PHRASE.sub(" ", text)
    spans = _relation_spans(t)
    cuts = [0] + [p for sp in spans for p in sp] + [len(t)]
    return [t[cuts[i] : cuts[i + 1]].strip(" .;,") for i in range(0, len(cuts), 2)]


def _distance(a: Counter, b: Counter) -> int:
    return sum(((a - b) + (b - a)).values())


def _mismatch(variants: list[tuple[str, Counter]], got: Counter, lean: str) -> str:
    """The specific difference between the student's line and the statement: side by side where the two chains
    line up ("where the line has `k² + 2k`, the statement has `k ^ 2 + 2 * k + 1`: it adds the number 1"),
    otherwise number by number. Uses the reading of the line (with or without heading/reasons) closest to it."""
    text, want = min(variants, key=lambda v: _distance(got, v[1]))
    sides, theirs = _model_sides(lean) or [], _student_sides(text)
    if len(sides) == len(theirs) > 1:
        pairs = [(a, b) for a, b in zip(theirs, sides) if _student_numbers(a) != _side_numbers(b)]
        if pairs and all(a for a, _ in pairs):
            return "; ".join(f"where the line has `{a}`, the statement has `{b}`: "
                             + _difference(_student_numbers(a), _side_numbers(b)) for a, b in pairs)
    return f"the statement does not use the same numbers as the line: {_difference(want, got)}"


def _faithfulness_variants(text: str, lean: str) -> tuple[Counter, list[tuple[str, Counter]]] | None:
    """(the statement's numbers, the readings of the line with their numbers), or None if not compared."""
    if re.search(r"\b(LHS|RHS)\b", text) or lean.lstrip().startswith(("∀", "∃")):
        return None
    got = _model_numbers(lean)
    if got is None:
        return None
    variants: list[tuple[str, Counter]] = []
    t = _strip_remarks(text)
    for h in sorted({t, re.sub(r"^[A-Za-z][^:()]*:\s*", "", t)}):
        variants.append((h, _student_numbers(h)))
        src = _chain_source(h)
        if src:
            variants.append((src, _student_numbers(src)))
    return got, variants


def faithfulness_problem(text: str, lean: str) -> str | None:
    """Silent rewrites: the model's statement (as it wrote it, before any clean-up) must use the same number
    literals as the student's line, with or without its heading and its reasons ("since …"). Lines about LHS/RHS
    and ∀-statements (an induction hypothesis gains the claim's bound) are not compared.

    The problem names the difference (which side, which numbers), so the repair call knows what to undo."""
    found = _faithfulness_variants(text, lean)
    if found is None:
        return None
    got, variants = found
    if any(got == c for _, c in variants):
        return None
    return (f"this statement does not say what the student's line says: {_mismatch(variants, got, lean)}. "
            "The student may have made a mistake on this line: that is for the checker to find. State exactly what "
            "is written, term by term, without simplifying or correcting anything, even if it is wrong")


def faithfulness_note(n: int, text: str, lean: str) -> str:
    """For a fresh translation of an unfaithful line: that it is to be kept as written, mistake included, and which
    numbers the rejected translation added or left out. No Lean (it would steer the model back to it) and no
    fragment of the line: measured 29 Nov, naming "`k² + 2k`" made the model translate only that part of the line
    and drop its second relation, while this wording kept the whole line and the slip."""
    found = _faithfulness_variants(text, lean)
    what = ""
    if found:
        got, variants = found
        want = min((c for _, c in variants), key=lambda c: _distance(got, c))
        what = _difference(want, got, "an earlier translation", past=True) if want != got else ""
    return (f"Line {n} may have a mistake in it. Translate all of it exactly as written, every relation and every "
            "term, keeping the mistake" + (f": {what}." if what else "."))


def code_check(binders: str, statements: dict[str, str], trace: list | None = None, *,
               claim: str | None = None) -> tuple[str | None, dict[str, str]]:
    """The part of `compile_check` that needs no Lean: guard, binder check (when `claim` is given) and lint.
    Same return shape as `compile_check`."""
    b_problem = guard.validate_binders(binders) or (check_binders(binders, claim) if claim is not None else None)
    if b_problem:
        _log(trace, "binders_rejected", reason=b_problem)
        return f"binders: {b_problem}", {k: "binders rejected" for k in statements}
    errors: dict[str, str] = {}
    for k, s in statements.items():
        p = guard.validate_lean_prop(s) or lint(s)
        if p:
            errors[k] = p
    return None, errors


def compile_check(binders: str, statements: dict[str, str], trace: list | None = None, *,
                  claim: str | None = None) -> tuple[str | None, dict[str, str]]:
    """Guard, binder check (when `claim` is given), then one Lean run.

    Returns (binders_error, {key: error}) for the statements that failed. Keys are arbitrary labels ("goal",
    "3", ...). Each statement is its own top-level `example`, so an error stays with its statement.
    Raises LeanUnavailable if Lean is missing, times out or crashes without messages.
    """
    b_err, errors = code_check(binders, statements, trace, claim=claim)
    if b_err:
        return b_err, errors
    to_run = {k: s for k, s in statements.items() if k not in errors}
    src = HEADER + CHECK_PRELUDE
    first = src.count("\n") + 1
    rows = [f"example {binders} : True := trivial"]
    keys = ["__binders__"]
    for k, s in to_run.items():
        rows.append(f"example {binders} : {s} := sorry")
        keys.append(k)
    try:
        run = run_lean(src + "\n".join(rows) + "\n")
    except Exception as e:  # lake missing, OS error, ...
        raise LeanUnavailable(f"could not run Lean: {e!r}") from e
    _log(trace, "lean_run", seconds=round(run.seconds, 1), statements=len(to_run), errors=len(run.errors),
         timed_out=run.timed_out)
    if run.timed_out:
        raise LeanUnavailable("Lean timed out")
    if run.exit_code != 0 and not run.errors:
        raise LeanUnavailable(f"Lean failed without messages: {run.raw[:200]}")
    by_key: dict[str, list[str]] = {}
    for m in run.errors:
        idx = m.line - first
        key = keys[idx] if 0 <= idx < len(keys) else "__binders__"
        by_key.setdefault(key, []).append(m.text)
    if "__binders__" in by_key:
        return _short_error(by_key["__binders__"]), {k: "binders failed" for k in statements}
    for k, msgs in by_key.items():
        errors[k] = _short_error(msgs)
    if errors:
        _log(trace, "compile_errors", errors=errors)
    return None, errors


def _short_error(msgs: list[str]) -> str:
    text = msgs[0].split("\n\n")[0]  # drop the pretty-printed context after the first paragraph
    return " ".join(text.split())[:300]


# ------------------------------------------------------------------ 7. golden store


_HYPHENS = str.maketrans({"-": "−", "\u2010": "−", "\u2011": "−"})  # keyboard hyphen, HYPHEN, NON-BREAKING HYPHEN


def golden_key(s: str) -> str:
    """What a stored proof's line is matched on: the text with every space removed and a hyphen read as a minus
    sign. A handwriting reader writes `r(k)=3ᵏ−1` where the stored line has `r(k) = 3ᵏ − 1`, and a keyboard types
    `-` for `−`. Nothing else is ignored (both decided 29 Nov): not dashes, brackets or other look-alikes."""
    return "".join(s.split()).translate(_HYPHENS)


def golden_lookup(lines: list[Line], golden_dir: Path | None = None) -> ProofSpec | None:
    """The stored formalisation of the proof whose lines are these lines, spacing aside, or None. Each step's
    `student_line` is the line as the student confirmed it, not the stored copy."""
    d = golden_dir or (config.FIXTURES_DIR / "proofs")
    if not d.is_dir():
        return None
    want = [golden_key(l.text) for l in lines]
    for f in sorted(d.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if [golden_key(t) for t in data.get("lines", [])] != want or "spec" not in data:
                continue
            spec = ProofSpec.model_validate(data["spec"])
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if [st.step for st in spec.steps] != list(range(1, len(lines) + 1)):
            continue
        steps = [st.model_copy(update={"student_line": ln.text}) for st, ln in zip(spec.steps, lines)]
        return spec.model_copy(update={"source": "golden", "attempts": 0, "steps": steps})
    return None


# ------------------------------------------------------------------ assembling


def fallback_spec(lines: list[Line], kinds: dict[int, str], expanded: list[str], claim: str = "",
                  attempts: int = 0) -> ProofSpec:
    """No usable model output: every claim is untranslated (lean None); notes and unreadable lines kept."""
    steps = []
    for line, text in zip(lines, expanded):
        kind = kinds.get(line.n, "claim")
        steps.append(StepSpec(step=line.n, student_line=line.text, kind=kind, lean=None,
                              readback=readback_for(kind, None, text)))
    return ProofSpec(title=claim, binders="", steps=steps, source="fallback", attempts=attempts,
                     goal_readback=claim)


def _definition_readback(v: str, e: str, binders: str, text: str) -> str:
    r = lean_to_text(f"{v} = {e}", binders=binders)
    return f"{v} stands for {r.split('=', 1)[1].strip()}" if r else text


def _assemble(lines, expanded, kinds, binders, goal, leans, claim, attempts, note_readbacks=None) -> ProofSpec:
    note_readbacks = note_readbacks or {}
    steps = []
    for line, text in zip(lines, expanded):
        kind = kinds.get(line.n, "claim")
        lean = leans.get(line.n) if kind in ("claim", "assumption") else None
        rb = note_readbacks.get(line.n) if kind == "note" and line.n in note_readbacks else \
            readback_for(kind, lean, text, binders)
        steps.append(StepSpec(step=line.n, student_line=line.text, kind=kind, lean=lean, readback=rb))
    goal_rb = lean_to_text(goal, binders=binders) if goal else None
    return ProofSpec(
        title=claim,
        binders=binders,
        variables=variables_from_binders(binders),
        goal=goal,
        goal_readback=goal_rb or claim,
        steps=steps,
        source="model",
        attempts=attempts,
    )


def _retranslate(ns: list[int], rejected: dict[int, str], binders: str, texts: dict[int, str], context: str,
                 claim: str, trace) -> dict[int, str]:
    """One model call with the full prompt for just lines `ns`, under fixed binders, each with a note on what the
    rejected translation changed. The lines above a slip make the model expect what the line "should" say; on its
    own the line is translated as written (the supervisor's retry showed this, 29 Nov). Earlier "Put k = e" lines
    are sent too, so the definitions can be substituted. Returns {n: lean} as the model wrote it."""
    last = max(ns)
    defs = [n for n, t in texts.items() if n < last and n not in ns and _DEF_WORD.search(t)
            and re.search(r"[A-Za-z]\w*\s*=", t)]
    numbered = sorted([(n, texts[n]) for n in ns + defs])
    messages = build_messages(context, claim, numbered)
    messages[-1]["content"] += (
        f"\nThe binders are fixed: {binders}\nTranslate only lines {', '.join(str(n) for n, _ in numbered)}. "
        "Reply with the same binders and goal.\n" + "\n".join(faithfulness_note(n, texts[n], rejected[n]) for n in ns))
    reply = _call("lean_repair", messages, FORMALISE_SCHEMA, num_predict_for(len(numbered)), trace)
    out = {}
    for st in _steps_of(reply or {}):
        lean = _clean_lean(st.get("lean"))
        if st["n"] in ns and lean and st.get("kind") != "note":
            out[st["n"]] = lean
    return out


def _repair_loop(binders, goal, leans, kinds, texts, context, claim, state, trace, real=False, unfaithful=None):
    """Compile-check, then repair failures, unfaithful and missing statements with the model calls left (at most
    MAX_MODEL_CALLS in all). Returns (binders, goal, leans, only_defs). Statements that still fail are dropped.

    When an unfaithful or missing statement already makes a repair call certain, the first Lean run is put off
    until after that call: the code-only checks (guard, binders, lint) still run first so their problems go into
    the same call, and Lean then checks everything once, repaired statements included. Nothing is returned without
    a Lean run on the statements as they are."""
    only_defs: dict[int, tuple[str, str]] = {}
    unfaithful = dict(unfaithful or {})
    retranslated: set[str] = set()  # lines that had their one fresh translation
    first = True
    while True:
        statements = {str(n): s for n, s in leans.items()}
        if goal:
            statements["goal"] = goal
        missing = sorted(n for n, k in kinds.items() if k in ("claim", "assumption") and n in texts
                         and n not in leans and n not in only_defs)
        repair_certain = bool(missing or any(k in statements for k in unfaithful))
        lean_checked = not (first and repair_certain and state["calls"] < MAX_MODEL_CALLS and lean_runner.ANSWERED)
        first = False
        if lean_checked:
            b_err, code_errs = compile_check(binders, statements, trace, claim=claim)
        else:
            b_err, code_errs = code_check(binders, statements, trace, claim=claim)
            _log(trace, "lean_deferred", reason="a repair call is needed anyway: Lean checks after it")
        named = {k: v for k, v in unfaithful.items() if k in statements}
        # a binders error marks every statement "binders rejected": a line's own problem says more
        errs = {**code_errs, **named} if b_err else {**named, **code_errs}
        if not b_err and not errs and not missing:
            return binders, goal, leans, only_defs
        if state["calls"] >= MAX_MODEL_CALLS:
            break
        failing = list(statements) if b_err else list(errs)
        # Unfaithful lines first: a fresh translation of just those lines, away from the lines around them.
        again = [] if b_err else sorted(int(k) for k in unfaithful if k in statements and k not in code_errs
                                        and k not in retranslated)
        if again:
            state["calls"] += 1
            retranslated.update(str(n) for n in again)
            before = (binders, goal, dict(leans))
            got = _retranslate(again, {n: statements[str(n)] for n in again}, binders, texts, context, claim, trace)
            for n, nl in got.items():
                leans[n] = nl
                problem = faithfulness_problem(texts.get(n, ""), nl)
                if problem:
                    unfaithful[str(n)] = problem
                else:
                    unfaithful.pop(str(n), None)
            binders, goal, leans, defs = _types(real, binders, goal, leans, texts)
            only_defs.update(defs)
            if (binders, goal, leans) == before and not [k for k in failing if k not in retranslated] and not missing:
                _log(trace, "repair_no_change")
                break
            continue
        if not missing and all(k in retranslated for k in failing):
            break  # only lines a fresh translation could not keep faithful: a repair of the same text will not
        failing = [k for k in failing if k not in retranslated or k in code_errs]
        msg = [f"Binders: {binders}"]
        if b_err:
            msg.append(f"Binders error: {b_err}")
        msg.append(f"Context: {context}\nClaim: {claim}\nStatements:")
        for k in failing:
            label = "goal" if k == "goal" else f"line {k}: {texts.get(int(k), '')}"
            msg.append(f"n={0 if k == 'goal' else k} ({label})\n  lean: {statements[k]}\n  error: {errs.get(k, '')}")
        for n in missing:
            msg.append(f"n={n} (line {n}: {texts[n]})\n  lean: (none)\n  error: no statement was given for this line")
        messages = [{"role": "system", "content": _read("lean_repair.md")},
                    {"role": "user", "content": "\n".join(msg)}]
        state["calls"] += 1
        fixed = _call("lean_repair", messages, REPAIR_SCHEMA, 80 + 70 * (len(failing) + len(missing)), trace)
        if not fixed:
            break
        before = (binders, goal, dict(leans))
        nb = _clean_lean(fixed.get("binders"))
        if nb:
            binders = nb
        for st in _steps_of(fixed):
            nl, n = _clean_lean(st.get("lean")), st["n"]
            if nl is None:
                continue
            if n == 0 and "goal" in failing:
                goal = nl
            elif (str(n) in failing and n in leans) or n in missing:
                leans[n] = nl
                problem = faithfulness_problem(texts.get(n, ""), nl)
                if problem:
                    unfaithful[str(n)] = problem
                else:
                    unfaithful.pop(str(n), None)
        binders, goal, leans, defs = _types(real, binders, goal, leans, texts)
        only_defs.update(defs)
        if (binders, goal, leans) == before:  # the repair changed nothing: another identical call is pointless
            _log(trace, "repair_no_change")
            break
    if not lean_checked:  # the repair call failed or changed nothing: Lean has not seen these statements yet
        b_err, errs = compile_check(binders, statements, trace, claim=claim)
        errs = {**{k: v for k, v in unfaithful.items() if k in statements}, **errs}
    # Out of calls: drop what still fails.
    if b_err:
        return None, None, {}, only_defs
    for k in errs:
        if k == "goal":
            goal = None
        else:
            leans.pop(int(k), None)
    return binders, goal, leans, only_defs


def formalise(
    lines: list[Line],
    context: str = "",
    claim: str = "",
    *,
    only_steps: list[int] | None = None,
    previous: ProofSpec | None = None,
    golden_dir: Path | None = None,
    trace: list | None = None,
) -> ProofSpec:
    """Formalise a whole proof. Never raises: on any failure the result is a `fallback` spec.

    `context`: the definitions the question gives (e.g. "T(1) = 1, T(n) = T(⌈n/3⌉) + 1").
    `claim`: what is to be proved (e.g. "T(n) ≤ 2 log₂ n for all n ≥ 2").
    `only_steps` + `previous`: re-formalise just those steps of an earlier ProofSpec (the supervisor's one retry).
    `golden_dir`: where the golden store lives (default fixtures/proofs). `trace`: if a list, events
    (model calls with seconds/tokens, Lean runs) are appended to it for the run log.
    """
    state = {"calls": 0}
    try:
        return _formalise(lines, context, claim, only_steps, previous, golden_dir, trace, state)
    except Exception as e:  # noqa: BLE001 - the contract is "never an exception"
        _log(trace, "error", error=f"{type(e).__name__}: {e}"[:300])
        if only_steps and previous is not None:
            return previous.model_copy(update={"attempts": previous.attempts + state["calls"]})
        try:
            expanded = expand_chains([l.text for l in lines])
            kinds = presort(lines, expanded, claim)
        except Exception:  # noqa: BLE001
            expanded, kinds = [l.text for l in lines], {}
        return fallback_spec(lines, kinds, expanded, claim, attempts=state["calls"])


def _formalise(lines, context, claim, only_steps, previous, golden_dir, trace, state) -> ProofSpec:
    start = time.perf_counter()
    expanded = expand_chains([l.text for l in lines])
    kinds = presort(lines, expanded, claim)
    _log(trace, "presort", notes=sorted(n for n, k in kinds.items() if k == "note"),
         unreadable=sorted(n for n, k in kinds.items() if k == "unreadable"))

    if only_steps and previous is not None:
        return _reformalise(lines, expanded, context, claim, only_steps, previous, trace, state)

    if config.GOLDEN:
        spec = golden_lookup(lines, golden_dir)
        if spec is not None:
            _log(trace, "golden_hit")
            return spec

    to_send = [(l.n, t) for l, t in zip(lines, expanded) if l.n not in kinds]
    if not to_send:
        return _assemble(lines, expanded, kinds, binders="", goal=None, leans={}, claim=claim, attempts=0) \
            .model_copy(update={"source": "fallback"})

    messages = build_messages(context, claim, to_send)
    state["calls"] += 1
    reply = _call("lean", messages, FORMALISE_SCHEMA, num_predict_for(len(to_send)), trace)
    binders = _clean_lean(reply.get("binders")) if reply else None
    if not reply or not binders:
        return fallback_spec(lines, kinds, expanded, claim, attempts=state["calls"])

    sent = {n for n, _ in to_send}
    texts = dict(to_send)
    leans: dict[int, str] = {}
    for st in _steps_of(reply):
        n, kind = st["n"], st.get("kind")
        if n not in sent:
            continue
        kinds[n] = kind if kind in ("note", "assumption") else "claim"
        lean = _clean_lean(st.get("lean"))
        if lean and kinds[n] != "note":
            leans[n] = lean
    for n in sent:
        kinds.setdefault(n, "claim")  # the model skipped it: a claim still to translate
    goal = _clean_lean(reply.get("goal"))
    # Checked on the model's own text, before any clean-up of ours.
    unfaithful = {str(n): p for n, s in leans.items() if (p := faithfulness_problem(texts[n], s))}
    if unfaithful:
        _log(trace, "unfaithful", lines=sorted(int(k) for k in unfaithful))

    real = wants_reals(context, [l.text for l in lines])
    binders, goal, leans, only_defs = _types(real, binders, goal, leans, texts)
    for n in sent:
        t = texts[n]
        # "By the induction hypothesis, T(k) ≤ ..." USES the hypothesis: a claim to check. But "By the inductive
        # hypothesis, assume ..." is the student's own assumption and stays one.
        if kinds[n] == "assumption" and _HYP_USE.search(t) and not _ASSUME_WORD.search(t):
            kinds[n] = "claim"
            _log(trace, "kind_fixed", n=n, to="claim")
        # A line the model called a note but which makes a mathematical claim is checked like any other.
        if kinds[n] == "note" and maths_relation(t) and not restates_claim(t, claim):
            kinds[n] = "claim"
            if goal and states_goal(t, goal, binders):
                leans[n] = goal
            _log(trace, "kind_fixed", n=n, to="claim (goal)" if n in leans else "claim (to repair)")

    binders, goal, leans, more_defs = _repair_loop(binders, goal, leans, kinds, texts, context, claim, state,
                                                   trace, real, unfaithful)
    only_defs.update(more_defs)
    note_readbacks = {}
    for n, (v, e) in only_defs.items():  # "Put k = ⌈(n+1)/3⌉." alone: nothing to check
        kinds[n] = "note"
        leans.pop(n, None)
        note_readbacks[n] = _definition_readback(v, e, binders or "", texts.get(n, ""))
    if not binders or (not leans and not goal):
        spec = fallback_spec(lines, kinds, expanded, claim, attempts=state["calls"])
    else:
        spec = _assemble(lines, expanded, kinds, binders, goal, leans, claim, state["calls"], note_readbacks)
    _log(trace, "done", seconds=round(time.perf_counter() - start, 1), model_calls=state["calls"],
         translated=sum(1 for s in spec.steps if s.lean), failed=sum(
             1 for s in spec.steps if s.kind in ("claim", "assumption") and s.lean is None))
    return spec


def _reformalise(lines, expanded, context, claim, only_steps, previous: ProofSpec, trace, state) -> ProofSpec:
    """One model call for just `only_steps`, under the previous binders; the same clean-up as `formalise`; one
    compile check; no repair. Earlier "Put k = e" lines are sent too, so the definitions can be substituted."""
    want = set(only_steps)
    wanted = [l for l in lines if l.n in want]
    if not wanted or not previous.binders:
        return previous
    texts = {l.n: t for l, t in zip(lines, expanded)}
    last = max(want)
    defs = [l for l in lines if l.n < last and l.n not in want and _DEF_WORD.search(texts[l.n])
            and re.search(r"[A-Za-z]\w*\s*=", texts[l.n])]
    numbered = sorted([(l.n, texts[l.n]) for l in wanted + defs])
    messages = build_messages(context, claim, numbered)
    messages[-1]["content"] += (
        f"\nThe binders are fixed: {previous.binders}\nTranslate only lines {', '.join(str(n) for n, _ in numbered)}. "
        "Reply with the same binders and goal."
    )
    state["calls"] += 1
    reply = _call("lean", messages, FORMALISE_SCHEMA, num_predict_for(len(numbered)), trace)
    attempts = previous.attempts + 1
    if not reply:
        return previous.model_copy(update={"attempts": attempts})
    sent = {n for n, _ in numbered}
    raw = {}
    for st in _steps_of(reply):
        lean = _clean_lean(st.get("lean"))
        if st["n"] in sent and lean and st.get("kind") != "note":
            raw[st["n"]] = lean
    # The same guard as in `formalise`, on the model's own text: a corrected line never reaches the checker.
    unfaithful = sorted(n for n, s in raw.items() if n in want and faithfulness_problem(texts.get(n, ""), s))
    if unfaithful:
        _log(trace, "unfaithful", lines=unfaithful)
        raw = {n: s for n, s in raw.items() if n not in unfaithful}
    nat_fns = nat_function_names(previous.binders)
    fixed, _ = substitute_definitions({n: fix_rounding(s, nat_fns) for n, s in raw.items()},
                                      bound_names(previous.binders), texts)
    new = {n: s for n, s in fixed.items() if n in want}
    if new and wants_reals(context, [l.text for l in lines]):
        done = _real_pass(previous.binders, None, new)
        if done is not None:
            new = done[2]
    if new:
        try:
            _, errs = compile_check(previous.binders, {str(n): s for n, s in new.items()}, trace)
        except LeanUnavailable as e:
            _log(trace, "error", error=str(e))
            return previous.model_copy(update={"attempts": attempts})
        new = {n: s for n, s in new.items() if str(n) not in errs}
    steps = []
    for s in previous.steps:
        if s.step in new:
            s = s.model_copy(update={"lean": new[s.step],
                                     "readback": readback_for(s.kind, new[s.step], texts.get(s.step, ""),
                                                              previous.binders)})
        steps.append(s)
    return previous.model_copy(update={"steps": steps, "attempts": attempts})
