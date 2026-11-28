"""Lean agent: confirmed lines -> ProofSpec. Spec: docs/backend-plan.md, part 2.

The model is slow (about 8 tokens/s on CPU) and weak at Lean, so code does everything it can:
  1. chain expansion ("= x" continues the line above), in code;
  2. sorting out headings, prose and unreadable lines, in code (they never reach the model);
  3. ONE structured-output call writes binders, goal and, per line, kind + Lean;
  4. readbacks, variables, title and goal_readback are derived in code from the Lean (so the readback a
     student sees is exactly what gets checked, and the model writes ~40% fewer tokens);
  5. guard + one Lean compile check (one `example ... := sorry` per statement, autoImplicit off);
  6. at most two repair calls for statements that failed; still failing -> lean = None.
Golden store, `only_steps` re-formalisation and a no-exception fallback complete the contract.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from . import config, guard, llm
from .lean_runner import HEADER, run_lean
from .schemas import Line, ProofSpec, StepSpec, Variable

PROMPTS = Path(__file__).resolve().parent / "prompts"
MAX_MODEL_CALLS = 3

# Extra options for the compile check only. autoImplicit is off so a name the model forgot to bind is an
# error here instead of silently becoming a universally quantified variable.
CHECK_PRELUDE = "set_option autoImplicit false\n\n"

# ------------------------------------------------------------------ 1. chain expansion

RELATIONS = ("<=", ">=", "≤", "≥", "⩽", "⩾", "≠", "=", "<", ">")
_REL_CHARS = set("=≤≥⩽⩾≠<>")
_OPEN, _CLOSE = "([{⌈⌊", ")]}⌉⌋"
# Trailing words that mean "the next line continues my argument, not my expression".
_CONNECTIVE_END = re.compile(r"(,|:|\b(so|hence|thus|therefore|then|that|giving|gives|and|follows))\s*$", re.I)
# A side remark justifying the chain, not a link in it.
_SIDE_REMARK = re.compile(r"\b(since|because)\b|→|⇒", re.I)
# Prose after the maths: cut the expression there.
_PROSE_CUT = re.compile(
    r",\s|\s(for|so|hence|thus|which|because|since|as|by|holds|is|true|where|when|if|∀)\b|\s∀|\s\(?(LHS|RHS)\)?",
    re.I,
)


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


def last_expression(text: str) -> str | None:
    """The expression after the last top-level relation, without trailing prose or labels.

    None if the line ends in a connective ("..., so") or has no relation: a following "= x" line then does not
    continue this one.
    """
    t = text.strip()
    t = re.sub(r"\s*\((LHS|RHS)\)\s*$", "", t, flags=re.I).rstrip(" .;")
    if not t or _CONNECTIVE_END.search(t):
        return None
    spans = _relation_spans(t)
    if not spans:
        return None
    # Cut prose that comes after the first relation ("= 2 log₂ 2, which completes ...").
    first_end = spans[0][1]
    m = _PROSE_CUT.search(t, first_end)
    if m:
        t = t[: m.start()].rstrip(" .;,")
        spans = [s for s in spans if s[1] <= len(t)]
        if not spans:
            return None
    expr = t[spans[-1][1] :].strip(" .;,")
    return expr or None


def expand_chains(texts: list[str]) -> list[str]:
    """Give every line that starts with a relation its left side: the last expression of the line it continues.

    The line it continues is the nearest earlier line that ends in an expression. Lines ending in "so", ","
    and the like, and side remarks ("since ...", "because ...", "... → ..."), are skipped. Line count and
    order never change.
    """
    out: list[str] = []
    for i, text in enumerate(texts):
        if starts_with_relation(text):
            lhs = None
            for j in range(i - 1, -1, -1):
                prev = out[j].strip().rstrip(" .;")
                if not prev or (_SIDE_REMARK.search(prev) and not starts_with_relation(texts[j])):
                    continue
                lhs = last_expression(prev)
                if lhs or not _CONNECTIVE_END.search(prev):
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


def restates_claim(text: str, claim: str) -> bool:
    raw = _claim_core(claim)
    core = _norm(raw)
    return (has_relation(raw) and len(core) >= 4 and core in _norm(text)
            and not re.search(r"\b(assum|suppose)", text, re.I))


def presort(lines: list[Line], expanded: list[str], claim: str) -> dict[int, str]:
    """Kinds decided in code: {n: "note" | "unreadable"}. Every other line goes to the model."""
    kinds: dict[int, str] = {}
    for line, text in zip(lines, expanded):
        if line.unreadable:
            kinds[line.n] = "unreadable"
        elif not has_relation(text) or (claim and restates_claim(text, claim)):
            kinds[line.n] = "note"
    return kinds


# ------------------------------------------------------------------ readbacks, variables (code, from the Lean)

_TYPES = {"ℕ": "nat", "ℤ": "int", "ℝ": "real"}


def split_binders(binders: str) -> list[str]:
    """Top-level bracket groups of a binder list, without their outer brackets."""
    groups, depth, start = [], 0, None
    for i, ch in enumerate(binders):
        if ch in "([{":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0 and start is not None:
                groups.append(binders[start:i].strip())
    return groups


def variables_from_binders(binders: str) -> list[Variable]:
    variables: dict[str, Variable] = {}
    hyps: list[str] = []
    for g in split_binders(binders):
        if ":" not in g:
            continue
        names, typ = g.split(":", 1)
        typ = typ.strip()
        if typ in _TYPES:
            for name in names.split():
                variables[name] = Variable(name=name, type=_TYPES[typ])
        else:
            hyps.append(typ)
    for h in hyps:
        h = h.replace(" ", "")
        for pat, bump in ((r"^(-?\d+)(≤|<)(\w+)$", None), (r"^(\w+)(≥|>)(-?\d+)$", "rev")):
            m = re.match(pat, h)
            if not m:
                continue
            if bump == "rev":
                var, op, c = m.group(1), m.group(2), int(m.group(3))
                strict = op == ">"
            else:
                c, op, var = int(m.group(1)), m.group(2), m.group(3)
                strict = op == "<"
            v = variables.get(var)
            if v and v.type in ("nat", "int"):
                lo = c + 1 if strict else c
                v.min = lo if v.min is None else max(v.min, lo)
    return list(variables.values())


def function_names(binders: str) -> list[str]:
    names = []
    for g in split_binders(binders):
        if ":" in g and "→" in g.split(":", 1)[1] and not g.split(":", 1)[1].strip().startswith("∀"):
            names += g.split(":", 1)[0].split()
    return names


def _strip_casts(s: str, types=None, keep_brackets: bool = False) -> str:
    """((e : ℕ) : ℝ) -> e ; (n : ℝ) -> n ; ↑x -> x. Keeps brackets only around compound expressions.
    `types` limits which ascriptions are removed (default all of ℕ ℤ ℝ)."""
    types = types or _TYPES
    if types is _TYPES:
        s = s.replace("↑", "")
    changed = True
    while changed:
        changed = False
        for i, ch in enumerate(s):
            if ch != "(":
                continue
            depth = 0
            for j in range(i, len(s)):
                if s[j] == "(":
                    depth += 1
                elif s[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
            inner = s[i + 1 : j]
            # top-level " : T" inside this group?
            d, colon = 0, -1
            for k, c in enumerate(inner):
                if c in "([{":
                    d += 1
                elif c in ")]}":
                    d -= 1
                elif c == ":" and d == 0:
                    colon = k
            if colon >= 0 and inner[colon + 1 :].strip() in types:
                body = inner[:colon].strip()
                simple = not keep_brackets and not any(
                    op in _top_level(body) for op in (" + ", " - ", " * ", " / ", " ^ ", " ≤ ", " = "))
                s = s[:i] + (body if simple else f"({body})") + s[j + 1 :]
                changed = True
                break
    return s


def _top_level(s: str) -> str:
    """`s` with everything inside brackets blanked out."""
    out, depth = [], 0
    for ch in s:
        if ch in "([{":
            depth += 1
            out.append(" ")
        elif ch in ")]}":
            depth -= 1
            out.append(" ")
        else:
            out.append(ch if depth == 0 else "_")
    return "".join(out)


def _ceil_div(m: re.Match) -> str:
    x, c, d = m.group(1), int(m.group(2)), int(m.group(3))
    if c == d - 1 and d > 1:
        return f"⌈({x})/{d}⌉" if " " in x else f"⌈{x}/{d}⌉"
    return m.group(0)


_SUPERS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


def lean_to_text(lean: str, functions: list[str] = ()) -> str:
    """A readable rendering of a Lean proposition for students: what exactly will be checked."""
    # ℕ ceilings as written by the notation sheet: "(n + 1 + 2) / 3" (a function argument or `: ℕ`) -> ⌈(n + 1)/3⌉
    s = re.sub(r"\(([^()]+) \+ (\d+)\) / (\d+)(?=\)| : ℕ\))", _ceil_div, lean)
    s = _strip_casts(s)
    m = re.match(r"^∀\s+([\w\s]+?)\s*(?::\s*[ℕℤℝ])?\s*,\s*(.*)$", s)
    if m:
        parts = _split_top(m.group(2), "→")
        conds, body = parts[:-1], parts[-1]
        s = f"for all {m.group(1).strip()}" + (f" with {', '.join(conds)}" if conds else "") + f": {body}"
    s = re.sub(r"Real\.logb\s+2\s+", "log₂ ", s)
    s = re.sub(r"Real\.logb\s+(\S+)\s+", r"log_\1 ", s)
    s = s.replace("Real.log ", "ln ").replace("Real.sqrt ", "√").replace("Real.pi", "π")
    s = re.sub(r"Nat\.choose\s+(\S+)\s+(\S+)", r"C(\1, \2)", s)
    for f in functions:
        s = re.sub(rf"\b{re.escape(f)}\s+([A-Za-z0-9_]+)\b", rf"{f}(\1)", s)
        s = re.sub(rf"\b{re.escape(f)}\s+\(", f"{f}(", s)
        s = re.sub(rf"\b{re.escape(f)}\s+(⌈[^⌉]*⌉)", rf"{f}(\1)", s)
    s = re.sub(r"\s*\^\s*(\d+)\b", lambda mm: mm.group(1).translate(_SUPERS), s)
    s = re.sub(r"\s*\^\s*", "^", s)
    s = s.replace(" * ", "·").replace(" ∧ ", ", and ")
    return re.sub(r"\s+", " ", s).strip()


def _split_top(s: str, sep: str) -> list[str]:
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    parts.append(cur.strip())
    return parts


def readback_for(kind: str, lean: str | None, text: str, functions: list[str]) -> str:
    if kind == "unreadable":
        return "This line could not be read."
    if kind == "note":
        return "No claim to check."
    if lean is None:
        return text  # translation failed: show what the student wrote, we checked nothing
    prefix = "Assumed: " if kind == "assumption" else ""
    return prefix + lean_to_text(lean, functions)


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
        m = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if m:
            d[key] = json.loads(f'"{m.group(1)}"')
    steps = []
    for m in re.finditer(r"\{[^{}]*\"n\"\s*:\s*\d+[^{}]*\}", text):
        try:
            steps.append(json.loads(m.group(0)))
        except ValueError:
            pass
    if steps:
        d["steps"] = steps
    return d if "binders" in d else None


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


# ------------------------------------------------------------------ 4b. types, in code

_ROUNDING = re.compile(r"[⌈⌉⌊⌋]|\bceil|\bfloor", re.I)


def wants_reals(context: str, texts: list[str]) -> bool:
    """A proof with no ceiling/floor is about real (rational) arithmetic: ½(3k²−k) is not floor division."""
    return not _ROUNDING.search(context + " " + " ".join(texts))


def realify_binders(binders: str) -> str:
    """(T : ℕ → ℕ) -> (T : ℕ → ℝ). The model often picks ℕ, which makes ½ and − truncate."""
    return re.sub(r"\(([\w\s]+?) : ℕ → ℕ\)", r"(\1 : ℕ → ℝ)", binders)


def realify(stmt: str, functions: list[str]) -> str:
    """Give each conjunct with no real anchor a real left side: `(a : ℝ) = b`, so literals and variables are
    cast at the leaves. Conjuncts mentioning a (now real-valued) function, ℝ, or starting with ∀ are kept."""
    parts = _split_top(stmt, "∧")
    out = []
    for p in parts:
        has_fn = any(re.search(rf"\b{re.escape(f)}\b", p) for f in functions)
        spans = _relation_spans(p)
        if "ℝ" in p or has_fn or p.startswith("∀") or not spans:
            out.append(p)
            continue
        i = spans[0][0]
        out.append(f"({p[:i].strip()} : ℝ) {p[i:].strip()}")
    return " ∧ ".join(out)


def fix_rounding(s: str) -> str:
    """⌈X / d⌉ -> (X + (d-1)) / d and ⌊X / d⌋ -> X / d, in ℕ. The model writes ⌈ ⌉ despite the notation
    sheet, and Lean reads it as Int.ceil, which does not fit a function on ℕ."""
    def repl(m: re.Match) -> str:
        open_, inner, close = m.group(1), m.group(2).strip(), m.group(3)
        mm = re.match(r"^(.*?)\s*/\s*(\d+)$", inner)
        if not mm or "/" in _top_level(mm.group(1)):
            return m.group(0)
        x, d = mm.group(1).strip(), int(mm.group(2))
        if x.startswith("(") and x.endswith(")") and _split_top(x[1:-1], ",") == [x[1:-1].strip()] \
                and _top_level(x[1:-1]).count("(") == 0 and x.count("(") == 1:
            x = x[1:-1].strip()
        body = f"({x} + {d - 1}) / {d}" if open_ == "⌈" and d > 1 else f"{x} / {d}"
        return f"({body})"
    s = re.sub(r"(⌈|⌊)([^⌈⌉⌊⌋]+)(⌉|⌋)", repl, s)
    return re.sub(r"\(\((\([^()]*\) / \d+|[^()]* / \d+)\)\)", r"(\1)", s)  # T ((…)) -> T (…)


_HYP_USE = re.compile(r"\bby (the )?(strong )?(induction|inductive) hypothesis|\bby (the )?hypothesis|\bby IH\b"
                      r"|\bapplying the (induction )?hypothesis", re.I)


def substitute_definitions(leans: dict[int, str], bound: set[str]) -> dict[int, str]:
    """"Put k = e": a conjunct `k = E` with k not bound anywhere is a definition, not a claim. Drop it and write
    (E : ℕ) for k on that line and every later one (what the notation sheet asks the model to do)."""
    subst: dict[str, str] = {}
    out: dict[int, str] = {}

    def apply(p: str, local: set[str]) -> str:
        for v, e in subst.items():
            if v not in local:  # never inside a ∀ that binds the same name
                p = re.sub(rf"(?<![\w.]){re.escape(v)}(?![\w.])", e, p)
        return p

    for n in sorted(leans):
        s = leans[n]
        local = set(re.findall(r"∀\s+(\w+)", s))
        kept = []
        for p in _split_top(s, "∧"):
            m = re.fullmatch(r"([A-Za-z]\w*)\s*=\s*(.+)", p)
            if m and m.group(1) not in bound | local and m.group(1) not in subst:
                e = apply(m.group(2).strip(), local)
                while _wrapped(e):
                    e = e[1:-1].strip()
                subst[m.group(1)] = e if e.endswith(": ℕ)") else f"({e} : ℕ)"
                continue
            kept.append(p)
        out[n] = " ∧ ".join(apply(p, local) for p in kept) if kept else s
    return out


def _wrapped(e: str) -> bool:
    """Is the whole of `e` one bracket group, "( … )"?"""
    if not (e.startswith("(") and e.endswith(")")):
        return False
    depth = 0
    for i, ch in enumerate(e):
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0:
            return i == len(e) - 1
    return False


def bound_names(binders: str) -> set[str]:
    names = set()
    for g in split_binders(binders):
        if ":" in g:
            names.update(g.split(":", 1)[0].split())
    return names


def _flat(s: str) -> str:
    return re.sub(r"[\s()·*,.]", "", s)


def states_goal(text: str, goal: str | None, functions: list[str]) -> bool:
    """Does the student's line contain the goal (as rendered for students)?"""
    if not goal:
        return False
    g = _flat(lean_to_text(goal, functions))
    return len(g) >= 5 and g in _flat(text)


# ------------------------------------------------------------------ 5/6. guard + compile check


def _clean_lean(s: Any) -> str | None:
    if not isinstance(s, str):
        return None
    s = " ".join(s.split())  # one line, single spaces
    return s or None


def lint(stmt: str) -> str | None:
    """A model slip that elaborates but is not what the student wrote: a conjunct `A = A`.
    (Only `=`: a student may really write "2ⁿ ≤ 2ⁿ".)"""
    for part in _split_top(stmt, "∧"):
        spans = _relation_spans(part)
        if len(spans) == 1 and part[spans[0][0] : spans[0][1]] == "=":
            i, j = spans[0]
            if _flat(_strip_casts(part[:i])) == _flat(_strip_casts(part[j:])):
                return f"'{part}' says the same thing on both sides; state the line's own relations"
    return None


def compile_check(binders: str, statements: dict[str, str], trace: list | None = None) -> tuple[str | None, dict[str, str]]:
    """Guard, then one Lean run. Returns (binders_error, {key: error}) for the statements that failed.

    Keys are arbitrary labels ("goal", "3", ...). Each statement is its own top-level `example`, so an error
    stays with its statement.
    """
    errors: dict[str, str] = {}
    b_problem = guard.validate_binders(binders)
    if b_problem:
        return f"guard: {b_problem}", {k: "binders rejected" for k in statements}
    for k, s in statements.items():
        p = guard.validate_lean_prop(s) or lint(s)
        if p:
            errors[k] = f"guard: {p}"
    to_run = {k: s for k, s in statements.items() if k not in errors}
    src = HEADER + CHECK_PRELUDE
    first = src.count("\n") + 1
    rows = [f"example {binders} : True := trivial"]
    keys = ["__binders__"]
    for k, s in to_run.items():
        rows.append(f"example {binders} : {s} := sorry")
        keys.append(k)
    run = run_lean(src + "\n".join(rows) + "\n")
    _log(trace, "lean_run", seconds=round(run.seconds, 1), statements=len(to_run), errors=len(run.errors),
         timed_out=run.timed_out)
    if run.timed_out:
        return "lean timed out", {k: "lean timed out" for k in statements}
    by_key: dict[str, list[str]] = {}
    for m in run.errors:
        idx = m.line - first
        key = keys[idx] if 0 <= idx < len(keys) else "__binders__"
        by_key.setdefault(key, []).append(m.text)
    if "__binders__" in by_key:
        msg = _short_error(by_key["__binders__"])
        return msg, {k: "binders failed" for k in statements}
    for k, msgs in by_key.items():
        errors[k] = _short_error(msgs)
    if run.exit_code != 0 and not run.errors:  # crashed without messages
        return f"lean failed: {run.raw[:200]}", {k: "lean failed" for k in statements}
    if errors:
        _log(trace, "compile_errors", errors=errors)
    return None, errors


def _short_error(msgs: list[str]) -> str:
    text = msgs[0].split("\n\n")[0]  # drop the pretty-printed context after the first paragraph
    return " ".join(text.split())[:300]


# ------------------------------------------------------------------ 7. golden store


def _collapse(s: str) -> str:
    return " ".join(s.split())


def golden_lookup(lines: list[Line], golden_dir: Path | None = None) -> ProofSpec | None:
    d = golden_dir or (config.FIXTURES_DIR / "proofs")
    if not d.is_dir():
        return None
    want = [_collapse(l.text) for l in lines]
    for f in sorted(d.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if [_collapse(t) for t in data.get("lines", [])] == want and "spec" in data:
            spec = ProofSpec.model_validate(data["spec"])
            return spec.model_copy(update={"source": "golden", "attempts": 0})
    return None


# ------------------------------------------------------------------ assembling


def fallback_spec(lines: list[Line], kinds: dict[int, str], expanded: list[str], claim: str = "",
                  attempts: int = 0) -> ProofSpec:
    """No usable model output: every claim is untranslated (lean None); notes and unreadable lines kept."""
    steps = []
    for line, text in zip(lines, expanded):
        kind = kinds.get(line.n, "claim")
        steps.append(StepSpec(step=line.n, student_line=line.text, kind=kind, lean=None,
                              readback=readback_for(kind, None, text, [])))
    return ProofSpec(title=claim, binders="", steps=steps, source="fallback", attempts=attempts,
                     goal_readback=claim)


def _assemble(lines, expanded, kinds, binders, goal, leans, claim, attempts) -> ProofSpec:
    funcs = function_names(binders)
    steps = []
    for line, text in zip(lines, expanded):
        kind = kinds.get(line.n, "claim")
        lean = leans.get(line.n) if kind in ("claim", "assumption") else None
        steps.append(StepSpec(step=line.n, student_line=line.text, kind=kind, lean=lean,
                              readback=readback_for(kind, lean, text, funcs)))
    return ProofSpec(
        title=claim,
        binders=binders,
        variables=variables_from_binders(binders),
        goal=goal,
        goal_readback=lean_to_text(goal, funcs) if goal else claim,
        steps=steps,
        source="model",
        attempts=attempts,
    )


def _types(real: bool, binders: str, goal: str | None, leans: dict[int, str]):
    """Deterministic clean-up of what the model wrote: ⌈ ⌉ in ℕ, "Put k = e" substitution, real types."""
    binders = fix_rounding(binders)
    goal = fix_rounding(goal) if goal else goal
    leans = substitute_definitions({n: fix_rounding(s) for n, s in leans.items()}, bound_names(binders))
    if not real:
        return binders, goal, leans
    binders = realify_binders(binders)
    funcs = function_names(binders)

    def fix(s: str) -> str:  # no rounding in this proof: (e : ℕ) would make ½ floor division
        return realify(_strip_casts(s, types={"ℕ": "nat"}, keep_brackets=True), funcs)

    return binders, (fix(goal) if goal else goal), {n: fix(s) for n, s in leans.items()}


def _repair_loop(binders, goal, leans, texts, context, claim, calls, trace, real=False):
    """Compile-check, then repair failures with at most MAX_MODEL_CALLS - calls more model calls.

    Returns (binders, goal, leans, calls). Statements that still fail are dropped (lean None / goal None).
    """
    while True:
        statements = {str(n): s for n, s in leans.items()}
        if goal:
            statements["goal"] = goal
        b_err, errs = compile_check(binders, statements, trace)
        if not b_err and not errs:
            return binders, goal, leans, calls
        if calls >= MAX_MODEL_CALLS:
            break
        failing = list(statements) if b_err else list(errs)
        msg = [f"Binders: {binders}"]
        if b_err:
            msg.append(f"Binders error: {b_err}")
        msg.append(f"Context: {context}\nClaim: {claim}\nStatements:")
        for k in failing:
            label = "goal" if k == "goal" else f"line {k}: {texts.get(int(k), '')}"
            e = errs.get(k, "")
            msg.append(f"n={0 if k == 'goal' else k} ({label})\n  lean: {statements[k]}\n  error: {e}")
        messages = [{"role": "system", "content": _read("lean_repair.md")},
                    {"role": "user", "content": "\n".join(msg)}]
        calls += 1
        fixed = _call("lean_repair", messages, REPAIR_SCHEMA, 80 + 70 * len(failing), trace)
        if not fixed:
            break
        before = (binders, goal, dict(leans))
        nb = _clean_lean(fixed.get("binders"))
        if nb:
            binders = nb
        for st in fixed.get("steps", []) or []:
            if not isinstance(st, dict):
                continue
            nl = _clean_lean(st.get("lean"))
            n = st.get("n")
            if nl is None or not isinstance(n, int):
                continue
            if n == 0 and "goal" in failing:
                goal = nl
            elif str(n) in failing and n in leans:
                leans[n] = nl
        binders, goal, leans = _types(real, binders, goal, leans)
        if (binders, goal, leans) == before:  # the repair changed nothing: another identical call is pointless
            _log(trace, "repair_no_change")
            break
    # Out of calls: drop what still fails.
    if b_err:
        return binders, None, {}, calls
    for k in errs:
        if k == "goal":
            goal = None
        else:
            leans.pop(int(k), None)
    return binders, goal, leans, calls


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
    """Formalise a whole proof.

    `context`: the definitions the question gives (e.g. "T(1) = 1, T(n) = T(⌈n/3⌉) + 1").
    `claim`: what is to be proved (e.g. "T(n) ≤ 2 log₂ n for all n ≥ 2").
    `only_steps` + `previous`: re-formalise just those steps of an earlier ProofSpec (the supervisor's one retry).
    `golden_dir`: where the golden store lives (default fixtures/proofs). `trace`: if a list, events
    (model calls with seconds/tokens, Lean runs) are appended to it for the run log.
    """
    start = time.perf_counter()
    expanded = expand_chains([l.text for l in lines])
    kinds = presort(lines, expanded, claim)
    _log(trace, "presort", notes=sorted(n for n, k in kinds.items() if k == "note"),
         unreadable=sorted(n for n, k in kinds.items() if k == "unreadable"))

    if only_steps and previous is not None:
        return _reformalise(lines, expanded, context, claim, only_steps, previous, trace)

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
    reply = _call("lean", messages, FORMALISE_SCHEMA, num_predict_for(len(to_send)), trace)
    calls = 1
    binders = _clean_lean(reply.get("binders")) if reply else None
    if not reply or not binders:
        return fallback_spec(lines, kinds, expanded, claim, attempts=calls)

    sent = {n for n, _ in to_send}
    leans: dict[int, str] = {}
    for st in reply.get("steps", []) or []:
        if not isinstance(st, dict) or st.get("n") not in sent:
            continue
        n, kind = st["n"], st.get("kind")
        if kind == "note":
            kinds[n] = "note"
            continue
        kinds[n] = "assumption" if kind == "assumption" else "claim"
        lean = _clean_lean(st.get("lean"))
        if lean:
            leans[n] = lean
    for n in sent:
        kinds.setdefault(n, "claim")  # the model skipped it: a claim we could not translate
    goal = _clean_lean(reply.get("goal"))

    texts = dict(to_send)
    real = wants_reals(context, [l.text for l in lines])
    binders, goal, leans = _types(real, binders, goal, leans)
    funcs = function_names(binders)
    for n in sent:
        # "By the induction hypothesis, T(k) ≤ ..." USES the hypothesis: it is a claim to check, never assumed.
        if kinds[n] == "assumption" and _HYP_USE.search(texts[n]):
            kinds[n] = "claim"
            _log(trace, "kind_fixed", n=n, to="claim")
        # The model called the line a note, but it states the goal ("So T(n+1) ≤ 2 log₂(n+1), which ...").
        if kinds[n] == "note" and goal and states_goal(texts[n], goal, funcs):
            kinds[n], leans[n] = "claim", goal
            _log(trace, "kind_fixed", n=n, to="claim (goal)")
    binders, goal, leans, calls = _repair_loop(binders, goal, leans, texts, context, claim, calls, trace, real)
    if not binders or (not leans and not goal):
        spec = fallback_spec(lines, kinds, expanded, claim, attempts=calls)
    else:
        spec = _assemble(lines, expanded, kinds, binders, goal, leans, claim, calls)
    _log(trace, "done", seconds=round(time.perf_counter() - start, 1), model_calls=calls,
         translated=sum(1 for s in spec.steps if s.lean), failed=sum(
             1 for s in spec.steps if s.kind in ("claim", "assumption") and s.lean is None))
    return spec


def _reformalise(lines, expanded, context, claim, only_steps, previous: ProofSpec, trace) -> ProofSpec:
    """One model call for just `only_steps`, under the previous binders; one compile check; no repair."""
    wanted = [l for l in lines if l.n in set(only_steps)]
    if not wanted or not previous.binders:
        return previous
    texts = {l.n: t for l, t in zip(lines, expanded)}
    numbered = [(l.n, texts[l.n]) for l in wanted]
    messages = build_messages(context, claim, numbered)
    messages[-1]["content"] += (
        f"\nThe binders are fixed: {previous.binders}\nTranslate only lines {', '.join(str(l.n) for l in wanted)}. "
        "Reply with the same binders and goal."
    )
    reply = _call("lean", messages, FORMALISE_SCHEMA, num_predict_for(len(wanted)), trace)
    attempts = previous.attempts + 1
    if not reply:
        return previous.model_copy(update={"attempts": attempts})
    new: dict[int, str] = {}
    for st in reply.get("steps", []) or []:
        if isinstance(st, dict) and st.get("n") in {l.n for l in wanted}:
            lean = _clean_lean(st.get("lean"))
            if lean and st.get("kind") != "note":
                new[st["n"]] = lean
    if new and wants_reals(context, [l.text for l in lines]):
        new = {n: realify(s, function_names(previous.binders)) for n, s in new.items()}
    if new:
        _, errs = compile_check(previous.binders, {str(n): s for n, s in new.items()}, trace)
        new = {n: s for n, s in new.items() if str(n) not in errs}
    funcs = function_names(previous.binders)
    steps = []
    for s in previous.steps:
        if s.step in new:
            s = s.model_copy(update={"lean": new[s.step],
                                     "readback": readback_for(s.kind, new[s.step], texts.get(s.step, ""), funcs)})
        steps.append(s)
    return previous.model_copy(update={"steps": steps, "attempts": attempts})
