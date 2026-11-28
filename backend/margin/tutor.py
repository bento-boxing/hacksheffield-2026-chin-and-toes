"""Tutor and critic: a failed step -> three hints that never give the fix. Spec: docs/backend-plan.md, part 4.

Pure functions: no HTTP, no storage, no global state.

- `make_hints` writes the ladder: one model call (role "tutor"), checked by the critic, regenerated at most
  twice with the critic's reasons fed back, then the deterministic template. The template is also used when
  the model is unreachable or `config.HINTS_MODE == "template"`.
- `critique` is the critic, in code. It returns a list of plain-English problems; empty means accepted.
- `classify_mistake` and `practice_questions` are code only.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import config, llm
from .schemas import CheckResult, HintLadder, MistakeType, StepResult, StudentProfile

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

# Statuses that get a full ladder. A `verified` step with `depends_on` gets a short template ladder that
# points at the line it rests on. Every other status has nothing for the student to find.
HINTABLE = ("false", "missing_condition", "not_justified")

MAX_ATTEMPTS = 3  # one model call plus at most two regenerations (plan, part 4.3)
MAX_HINT_CHARS = 300  # "one or two sentences"

MISTAKE_LABELS: dict[str, str] = {
    "hypothesis_out_of_range": "using a hypothesis outside the range it covers",
    "division_by_possible_zero": "dividing or cancelling by something that could be 0",
    "arithmetic_slip": "an arithmetic slip in an equation",
    "wrong_inequality": "an inequality that does not hold",
    "unjustified_step": "a step with no reason given",
}

# =====================================================================================================
# classify_mistake
# =====================================================================================================

_HYPOTHESIS_WORDS = re.compile(r"hypothes|\bIH\b|inductive assumption", re.I)
_ZERO_CONDITION = re.compile(r"^\s*[A-Za-z]\w*\s*(?:!=|≠|>)\s*0\s*$")
_INEQUALITY = re.compile(r"<=|>=|≤|≥|<|>|⩽|⩾")


def _claim_part(readback: str) -> str:
    """Drop a leading "For n ≥ 2 and k = ...:" context clause so only the claim itself is looked at."""
    m = re.match(r"^\s*for\b[^:]*:\s*(.*)$", readback, re.I | re.S)
    return m.group(1) if m else readback


def classify_mistake(step: StepResult) -> MistakeType | None:
    """Name the kind of mistake (for memory and for adapting hints), or None for a step with no mistake.

    Pure: it does not write `step.detail.mistake_type`; the caller stores the result.
    """
    if step.detail.overridden_by:
        return None
    if step.status == "not_justified":
        return "unjustified_step"
    if step.status == "missing_condition":
        mentions_hypothesis = bool(_HYPOTHESIS_WORDS.search(step.readback) or _HYPOTHESIS_WORDS.search(step.student_line))
        if step.detail.tactic == "hypothesis" or mentions_hypothesis:
            return "hypothesis_out_of_range"
        if step.passes_with and _ZERO_CONDITION.match(step.passes_with):
            return "division_by_possible_zero"
        return None
    if step.status == "false":
        if step.detail.inconsistent:
            return None  # an assumption that contradicts the lines above: none of the five types
        claim = _claim_part(step.readback or step.student_line)
        if _INEQUALITY.search(claim.replace("=>", "⇒").replace("->", "→")):
            return "wrong_inequality"
        if "=" in claim:
            return "arithmetic_slip"
        return None
    return None


# =====================================================================================================
# practice_questions
# =====================================================================================================

_PRACTICE: dict[str, list[str]] = {
    "hypothesis_out_of_range": [
        "Let S(1) = 0 and S(n) = S(⌊n/2⌋) + 1 for n ≥ 2. Prove S(n) ≤ log₂ n for all n ≥ 1 by strong induction. "
        "Each time you use the hypothesis, write down the value you use it at and check it is in range.",
        "You assume P(k) for all 2 ≤ k ≤ n and your step uses P(⌈(n+1)/2⌉). For which n is ⌈(n+1)/2⌉ < 2? "
        "What does that mean for your base cases?",
        "Prove that every integer n ≥ 2 is a product of primes. Where exactly do you use the induction "
        "hypothesis, and why is every value you use it at at least 2?",
    ],
    "division_by_possible_zero": [
        "Solve x³ = x over the real numbers. How many solutions are there, and which ones would you lose by "
        "dividing both sides by x?",
        "Find the mistake: a = b, so a² = ab, so a² − b² = ab − b², so (a + b)(a − b) = b(a − b), so a + b = b, "
        "so 2b = b, so 2 = 1.",
        "Solve (x − 2)(x + 1) = 4(x − 2). Before cancelling, ask what happens if x − 2 = 0.",
    ],
    "arithmetic_slip": [
        "Simplify ½(3k² − k) + 3k + 1 into a single bracket. Check your answer by putting k = 1 and k = 2 into "
        "both forms.",
        "Is (a + b)² = a² + b²? Test it with a = 1 and b = 1 before deciding.",
        "Expand (k + 1)³ − k³, then check your answer at k = 0, 1 and 2.",
    ],
    "wrong_inequality": [
        "Is 2ⁿ ≥ n² for all n ≥ 1? Test n = 1 to 5 before trying to prove anything.",
        "If a ≤ b, is −a ≤ −b? If 0 < a ≤ b, is 1/a ≤ 1/b? Try numbers first, then explain.",
        "Prove n! ≥ 2ⁿ for n ≥ 4. Which smaller n fail, and why does the induction still work from 4?",
    ],
    "unjustified_step": [
        "Prove that n² + n is even for every n ≥ 1, and next to each line name the rule or line it uses.",
        "A proof says: \"since n ≥ 3, n² ≥ 3n\". What is the missing reason, in one line?",
        "Prove 1 + 2 + ... + n = n(n + 1)/2 by induction, naming the earlier line each step uses.",
    ],
}


def practice_questions(mistake_type: str) -> list[str]:
    """Two or three fixed practice questions for a mistake type. No model call. Unknown type -> []."""
    return list(_PRACTICE.get(mistake_type, []))


# =====================================================================================================
# The critic
# =====================================================================================================
#
# A ladder is rejected if any of these rules fires. Each problem names the hint and the rule, so it can be
# logged, shown to a TA and fed back to the model.
#
#   shape        exactly three hints, each non-empty, all different, each at most MAX_HINT_CHARS
#   question     the last hint asks the student a question (it must end in their thinking, not ours)
#   fix          wording that tells the student what to write or hands over the repair
#   new_maths    an equation/inequality, or a non-trivial expression, that is not in the proof's own lines,
#                readbacks, this step's reason, counterexample or passes_with (so no corrected line can slip in)
#   lean         Lean syntax, tactic names or internal names
#   evidence     with a counterexample: the last hint shows it; hint 1 does not give it away yet
#
# Text inside quotation marks that is an exact quote of the proof is exempt from the "fix" rule, so a hint
# may quote a student line that happens to say "replace".

_FIX_PATTERNS: list[tuple[str, str]] = [
    (r"\byou\s+(?:should|must|need\s+to|have\s+to|ought\s+to|can|could|might\s+want\s+to)\s+(?:just\s+)?"
     r"(?:write|replace|change|add|insert|put|rewrite|restrict|start|begin|handle|treat|include|remove|delete"
     r"|swap|fix|correct|divide|multiply|cancel|assume)\b", "tells the student what to do to the proof"),
    (r"\b(?:replace|replacing|rewrite|rewriting)\b", "says replace/rewrite"),
    (r"\bchange\b[^.?!]{0,60}?\bto\b", "says change ... to"),
    (r"\bthe\s+correct\b|\bcorrect(?:ed|ion|ly\s+written)\b", "gives the correct version"),
    (r"\bthe\s+right\s+(?:line|version|answer|step|statement|inequality|equation|condition|range)\b",
     "gives the right version"),
    (r"\bshould\s+(?:be|read|say|have\s+been|have\s+said|instead)\b", "says what it should be"),
    (r"\binstead\b", "proposes something instead"),
    (r"\b(?:the|a|one|easy|simple)\s+fix\b|\bto\s+fix\s+(?:this|it|the)\b|\bfix\s+(?:this|it)\s+by\b",
     "talks about the fix"),
    (r"\bthe\s+(?:answer|solution|repair)\s+is\b", "gives the answer"),
    (r"\badd(?:ing)?\s+(?:a|an|the|another|one\s+more|an\s+extra|extra|a\s+separate|a\s+second|a\s+new)?\s*"
     r"(?:base\s+cases?|cases?|conditions?|assumptions?|hypothes[ie]s|restrictions?|requirements?)\b",
     "says to add a case or condition"),
    (r"\b(?:extra|another|second|separate|new|additional|further)\s+base\s+cases?\b", "names a new base case"),
    (r"\bbase\s+cases?\s+(?:for|at|of|when)\s+\w+\s*(?:=|≥|>|>=)", "names a new base case"),
    (r"\b(?:start|begin)s?\s+(?:the\s+)?(?:induction\s+)?(?:at|from)\b", "says where to start the induction"),
    (r"\b(?:handle|treat|deal\s+with|prove|check|cover|do)\b[^.?!]{0,40}?\bseparately\b",
     "says to treat a case separately"),
    (r"\bas\s+a\s+special\s+case\b", "says to treat a special case"),
    (r"\bif\s+you\s+(?:assume|restrict|require|add|change|replace|start|divide|cancel)\b",
     "suggests the repair as a question"),
    (r"\btry\s+(?:assuming|restricting|requiring|adding|changing|replacing|starting|writing)\b",
     "suggests the repair"),
    (r"\bmake\s+sure\s+(?:to|you)\s+(?:write|add|state|include|restrict|assume)\b", "tells the student what to write"),
    (r"\bjust\s+(?:write|add|change|use|assume|restrict)\b", "tells the student what to write"),
    (r"(?:^|[.!?]\s+|:\s*)(?:write|add|replace|change|rewrite|insert|restrict|delete|remove|swap|cross\s+out)\b",
     "gives an instruction to edit the proof"),
]
_FIX_RE = [(re.compile(p, re.I), why) for p, why in _FIX_PATTERNS]

_LEAN_PATTERNS: list[tuple[str, str]] = [
    (r":=", "Lean ':='"),
    (r"\bby\s+(?:norm_num|ring|omega|linarith|nlinarith|simp|decide|positivity|field_simp|exact|apply|intro|rw)\b",
     "a Lean tactic block"),
    (r"\b(?:norm_num|nlinarith|linarith|simp_all|field_simp|apply_assumption|omega|sorry|positivity|gcongr|logb)\b",
     "a Lean tactic or name"),
    (r"\b(?:Real|Nat|Int|Finset|Rat)\.\w", "a Lean library name"),
    (r"\bh[A-Z0-9]\w*\b|\bh(?![ei]\b)[a-z]\b|\bih\b", "a Lean hypothesis name"),
    (r"\(\s*\w+\s*:\s*[ℕℝℤℚ]\s*\)|:\s*[ℕℝℤℚ]\s*\)", "a Lean type ascription"),
    (r"[↑⟨⟩]|∀\s*\w+\s*,|\bfun\s+\w+\s*(?:=>|↦)", "Lean notation"),
    (r"\bLean\b|\btactics?\b|MARGIN|`", "talks about the checker's internals"),
]
_LEAN_RE = [(re.compile(p), why) for p, why in _LEAN_PATTERNS]

# ---------------------------------------------------------------- maths in free text

_REL = r"<=>|<=|>=|!=|==|≤|≥|≠|⩽|⩾|≈|<|>|="
_TOKEN_RE = re.compile(
    rf"(?P<rel>{_REL})"
    r"|(?P<num>\d+(?:\.\d+)?)"
    r"|(?P<word>[A-Za-z]+[₀-₉′]*)"
    r"|(?P<greek>[α-ωΑ-Ω])"
    r"|(?P<sym>[+\-−*/^·×÷()\[\]{}⌈⌉⌊⌋√∑Σ∏|!²³¹⁰⁴⁵⁶⁷⁸⁹⁺⁻ⁿ½⅓¼¾₀-₉′])"
    r"|(?P<space>\s+)"
    r"|(?P<other>.)",
    re.S,
)
_MATH_WORDS = {"log", "ln", "lg", "exp", "sqrt", "sin", "cos", "tan", "max", "min", "mod", "gcd", "lcm",
               "floor", "ceil", "lhs", "rhs"}
_NOT_VARIABLES = {"a", "A", "I"}  # English words that are also single letters
_REL_CANON = {"<=": "≤", "⩽": "≤", ">=": "≥", "⩾": "≥", "!=": "≠", "==": "=", "<=>": "⇔"}
_FLIP = {"≥": "≤", ">": "<"}
_SYMMETRIC = {"=", "≠", "≈"}
_OPERATOR_CHARS = set("+-*/^²³√⌈⌊∑Σ∏!½⅓¼¾ⁿ")
_SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_OPEN, _CLOSE = "([{⌈⌊", ")]}⌉⌋"


def _is_math_word(w: str) -> bool:
    base = w.rstrip("₀₁₂₃₄₅₆₇₈₉′")
    if len(base) == 1:
        return base not in _NOT_VARIABLES
    return base.lower() in _MATH_WORDS


def _strip_unmatched(s: str) -> str:
    """Remove brackets at the ends that have no partner inside the expression, and one fully wrapping pair."""
    changed = True
    while changed and s:
        changed = False
        depth, unmatched_close = 0, False
        for ch in s:
            if ch in _OPEN:
                depth += 1
            elif ch in _CLOSE:
                if depth == 0:
                    unmatched_close = True
                else:
                    depth -= 1
        if unmatched_close and s[-1] in _CLOSE:
            s, changed = s[:-1], True
        elif unmatched_close and s[0] in _CLOSE:
            s, changed = s[1:], True
        elif depth > 0 and s[0] in _OPEN:
            s, changed = s[1:], True
        elif depth > 0 and s[-1] in _OPEN:
            s, changed = s[:-1], True
    # one wrapping pair "(n+1)" -> "n+1", only if the first bracket closes at the very end
    if len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        depth = 0
        for i, ch in enumerate(s):
            depth += ch in _OPEN
            depth -= ch in _CLOSE
            if depth == 0 and i < len(s) - 1:
                break
        else:
            s = s[1:-1]
    return s


def _norm_expr(s: str) -> str:
    s = s.replace("−", "-").replace("–", "-")
    s = re.sub(r"\^\(?(\d+)\)?", lambda m: m.group(1).translate(_SUPERSCRIPT), s)
    s = s.replace("½", "1/2").replace("sqrt", "√").replace("log_2", "log₂")
    s = re.sub(r"[\s·×*]+", "", s)
    s = s.rstrip(".")
    return _strip_unmatched(s)


def _norm_text(s: str) -> str:
    """A whole source text, normalised the same way, for substring search."""
    s = s.replace("−", "-").replace("–", "-")
    s = re.sub(r"\^\(?(\d+)\)?", lambda m: m.group(1).translate(_SUPERSCRIPT), s)
    s = s.replace("½", "1/2").replace("sqrt", "√").replace("log_2", "log₂")
    return re.sub(r"[\s·×*]+", "", s)


@dataclass(frozen=True)
class _Atom:
    left: str
    op: str
    right: str
    raw: str  # as written, for messages

    def key(self) -> tuple[str, str, str]:
        left, op, right = self.left, self.op, self.right
        if op in _FLIP:
            left, op, right = right, _FLIP[op], left
        if op in _SYMMETRIC and left > right:
            left, right = right, left
        return left, op, right


def _chains(text: str) -> list[list[tuple[str, str]]]:
    """Maximal runs of maths tokens in prose. Each run is a list of (kind, text) with kind 'm', 'r' or 's'."""
    text = text.replace("<=>", " ⇔ ").replace("==>", " ⇒ ").replace("=>", " ⇒ ").replace("->", " → ")
    runs: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    for m in _TOKEN_RE.finditer(text):
        kind = m.lastgroup
        tok = m.group(0)
        if kind == "rel":
            cur.append(("r", _REL_CANON.get(tok, tok)))
        elif kind in ("num", "greek", "sym") or (kind == "word" and _is_math_word(tok)):
            cur.append(("m", tok))
        elif kind == "space":
            if cur:
                cur.append(("s", tok))
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    out = []
    for run in runs:
        while run and run[-1][0] == "s":
            run.pop()
        if run:
            out.append(run)
    return out


def _split_run(run: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """A run -> (operands as written, relation symbols between them)."""
    operands, ops, cur = [], [], []
    for kind, tok in run:
        if kind == "r":
            operands.append("".join(cur).strip())
            ops.append(tok)
            cur = []
        else:
            cur.append(tok)
    operands.append("".join(cur).strip())
    return operands, ops


def _maths(text: str) -> tuple[list[_Atom], list[str]]:
    """Relations (as atoms "a op b") and stand-alone expressions found in `text`."""
    atoms: list[_Atom] = []
    exprs: list[str] = []
    for run in _chains(text):
        operands, ops = _split_run(run)
        for o in operands:
            if o:
                exprs.append(o)
        for i, op in enumerate(ops):
            left, right = operands[i], operands[i + 1]
            raw = f"{left} {op} {right}".strip()
            atoms.append(_Atom(_norm_expr(left), op, _norm_expr(right), raw))
    return atoms, exprs


class _Sources:
    """Everything a hint may quote maths from."""

    def __init__(self, texts: list[str]):
        self.texts = [t for t in texts if t]
        self.atoms: set[tuple[str, str, str]] = set()
        self.partial: set[tuple[str, str, str]] = set()  # (side, op, operand) for atoms with one side
        self.ops: set[str] = set()
        for t in self.texts:
            for a in _maths(t)[0]:
                k = a.key()
                self.atoms.add(k)
                self.ops.add(k[1])
                self.partial.add(("L", k[1], k[0]))
                self.partial.add(("R", k[1], k[2]))
        self.blob = "\n".join(_norm_text(t) for t in self.texts)

    def has_atom(self, a: _Atom) -> bool:
        left, op, right = a.key()
        if left and right:
            return (left, op, right) in self.atoms
        if not left and not right:
            return op in self.ops
        side, val = ("L", left) if left else ("R", right)
        if op in _SYMMETRIC:
            return ("L", op, val) in self.partial or ("R", op, val) in self.partial
        return (side, op, val) in self.partial

    def has_expr(self, e: str) -> bool:
        return _norm_expr(e) in self.blob

    def has_quote(self, q: str) -> bool:
        n = _norm_text(q).strip(".,;:!?")
        return bool(n) and n in self.blob


def _sources(step: StepResult, proof: CheckResult) -> _Sources:
    texts: list[str] = []
    for s in proof.steps:
        texts += [s.student_line, s.readback]
    if not any(s.step == step.step for s in proof.steps):
        texts += [step.student_line, step.readback]
    texts += [step.reason, step.counterexample or "", step.passes_with or ""]
    return _Sources(texts)


def _evidence_atoms(counterexample: str | None) -> list[_Atom]:
    """The assignment part of a counterexample ("n = 2" in "n = 2: left side is 1, right side is 0")."""
    if not counterexample:
        return []
    head = counterexample.split(":", 1)[0]
    return [a for a in _maths(head)[0] if a.op == "=" and a.left and a.right]


_QUOTE_RE = re.compile(r"“([^”]*)”|\"([^\"]*)\"|‘([^’]*)’")


def critique(hints: list[str], step: StepResult, proof: CheckResult) -> list[str]:
    """The critic. Returns the problems found, in plain English; an empty list means the ladder is accepted."""
    problems: list[str] = []
    if not isinstance(hints, list) or len(hints) != 3:
        return [f"shape: need exactly 3 hints, got {len(hints) if isinstance(hints, list) else 'none'}"]
    clean = [h.strip() if isinstance(h, str) else "" for h in hints]
    for i, h in enumerate(clean, 1):
        if not h:
            problems.append(f"shape: hint {i} is empty")
        elif len(h) > MAX_HINT_CHARS:
            problems.append(f"shape: hint {i} is too long ({len(h)} characters, limit {MAX_HINT_CHARS})")
    keys = [re.sub(r"[\W_]+", " ", h.lower()).strip() for h in clean]
    if len(set(keys)) != len(keys):
        problems.append("shape: two hints are the same")
    if clean[2] and "?" not in clean[2]:
        problems.append("question: hint 3 must ask the student a question")

    src = _sources(step, proof)
    for i, h in enumerate(clean, 1):
        if not h:
            continue
        # quotes of the proof are exempt from the wording rule
        unquoted = _QUOTE_RE.sub(
            lambda m: " " if src.has_quote(next(g for g in m.groups() if g is not None)) else m.group(0), h)
        for rx, why in _FIX_RE:
            m = rx.search(unquoted)
            if m:
                problems.append(f"fix: hint {i} {why} (\"{m.group(0).strip(' .:!?')}\")")
                break
        for rx, why in _LEAN_RE:
            m = rx.search(h)
            if m:
                problems.append(f"lean: hint {i} contains {why} (\"{m.group(0)}\")")
                break
        atoms, exprs = _maths(h)
        for a in atoms:
            if not src.has_atom(a):
                problems.append(f"new_maths: hint {i} states \"{a.raw}\", which is not in the proof, the reason "
                                f"or the counterexample")
        for e in exprs:
            n = _norm_expr(e)
            if len(n) >= 3 and (set(n) & _OPERATOR_CHARS or "log" in n) and not src.has_expr(e):
                problems.append(f"new_maths: hint {i} writes \"{e}\", which is not in the proof, the reason or "
                                f"the counterexample")

    evidence = _evidence_atoms(step.counterexample)
    if evidence:
        keys1 = {a.key() for a in _maths(clean[0])[0]}
        keys3 = {a.key() for a in _maths(clean[2])[0]}
        missing = [a.raw for a in evidence if a.key() not in keys3]
        # "n = 2: left side is 1, right side is 0" -> hint 3 must also show the two values
        sides = re.search(r":\s*left side is (.+?), right side is (.+?)\.?\s*$", step.counterexample or "")
        for v in (sides.groups() if sides else ()):
            if not re.search(rf"(?<![\w.]){re.escape(v.strip())}(?![\w]|\.\d)", clean[2]):
                missing.append(f"the value {v.strip()}")
        if missing:
            problems.append(f"evidence: hint 3 must show the failing case ({', '.join(missing)})")
        early = [a.raw for a in evidence if a.key() in keys1]
        if early:
            problems.append(f"evidence: hint 1 gives away the failing case ({', '.join(early)}) too early")
    return problems


# =====================================================================================================
# Context shared by the template and the prompt
# =====================================================================================================


@dataclass
class _Ctx:
    step: StepResult
    k: int
    prev: StepResult | None  # the line just above
    hyp: StepResult | None  # the latest assumption above (the induction hypothesis, usually)
    before: list[StepResult]  # up to two lines just above
    mistake: str | None
    var: str  # the variable the failing case is about, or "the variables"
    assign: str | None  # "n = 2"
    left: str | None  # "1"
    right: str | None  # "0"
    rest: str | None  # the counterexample after the colon
    cond: str | None  # passes_with, pretty: "n ≥ 3"
    repeat: bool
    concrete: bool


def _pretty(cond: str | None) -> str | None:
    if not cond:
        return None
    return cond.replace(">=", "≥").replace("<=", "≤").replace("!=", "≠")


def adaptation(mistake: str | None, profile: StudentProfile | None, *, profile_includes_this_step: bool = True
               ) -> tuple[bool, bool]:
    """(repeat, concrete), decided in code.

    repeat: the profile shows this mistake type before this step. Part 6 counts mistakes after each check,
    before hints are asked for, so by default the current step is already in the count and "before" means
    a count of at least 2.
    concrete: the student usually opens all three hints (at least 2 earlier ladders, average >= 2.5).
    """
    if profile is None:
        return False, False
    seen = profile.mistake_counts.get(mistake, 0) if mistake else 0
    repeat = seen >= (2 if profile_includes_this_step else 1)
    concrete = profile.ladders_started >= 2 and profile.hints_used_total / profile.ladders_started >= 2.5
    return repeat, concrete


def _context(step: StepResult, proof: CheckResult, profile: StudentProfile | None, includes: bool) -> _Ctx:
    above = [s for s in proof.steps if s.step < step.step]
    prev = above[-1] if above else None
    hyp = next((s for s in reversed(above) if s.status == "assumption"), None)
    mistake = classify_mistake(step)
    repeat, concrete = adaptation(mistake, profile, profile_includes_this_step=includes)
    assign = left = right = rest = None
    var = "the variables"
    if step.counterexample:
        head, _, tail = step.counterexample.partition(":")
        assign, rest = head.strip(), tail.strip() or None
        m = re.match(r"\s*left side is (.+?), right side is (.+?)\.?\s*$", tail)
        if m:
            left, right = m.group(1).strip(), m.group(2).strip()
        mv = re.match(r"\s*([A-Za-z]\w*)\s*=", head)
        if mv:
            var = mv.group(1)
    if var == "the variables" and step.passes_with:
        mv = re.match(r"\s*([A-Za-z]\w*)", step.passes_with)
        if mv:
            var = mv.group(1)
    return _Ctx(step, step.step, prev, hyp, above[-2:], mistake, var, assign, left, right, rest,
                _pretty(step.passes_with), repeat, concrete)


# =====================================================================================================
# Template hints (deterministic; must always pass the critic)
# =====================================================================================================


def _evidence(c: _Ctx, of: str = "") -> str:
    """'Try n = 2: the left side of line 5 is 1 but the right side is 0.'"""
    if c.left is not None and c.right is not None:
        return f"Try {c.assign}: the left side{of} is {c.left} but the right side is {c.right}."
    if c.rest:
        return f"Try {c.assign}: {c.rest.rstrip('.')}."
    return f"Try {c.assign}."


def _quote_line(s: StepResult, limit: int = 110) -> str | None:
    t = s.student_line.strip()
    return t if len(t) <= limit else None


def _repeat_opening(c: _Ctx, action: str) -> str:
    return (f"Pattern spotted: you have made this kind of mistake before ({MISTAKE_LABELS[c.mistake]}). "
            f"Before reading on, {action}")


def _template_hints(c: _Ctx, proof: CheckResult) -> list[str]:
    k, st = c.k, c.step
    p = c.prev.step if c.prev else None
    from_prev = f"from line {p} to line {k}" if p else f"to line {k}"

    if st.status == "verified" and st.depends_on:
        j = ", ".join(str(d) for d in st.depends_on)
        lines = "line" if len(st.depends_on) == 1 else "lines"
        return [
            f"Line {k} is a valid step on its own, but it rests on {lines} {j}, which has a problem.",
            f"Look at {lines} {j} first. What does line {k} take from it?",
            f"Once {lines} {j} is sorted out, does line {k} still follow from it?",
        ]

    if st.status == "missing_condition" and c.mistake == "hypothesis_out_of_range":
        h = c.hyp.step if c.hyp else None
        src = f"from line {h}" if h else "from earlier in your proof"
        h1 = f"Line {k} uses your induction hypothesis {src}. Look closely at which values that hypothesis covers."
        quote = _quote_line(c.hyp) if c.hyp else None
        if quote:
            h2 = (f"Line {h} says: “{quote}” Is the value you use it at on line {k} inside that range for every "
                  f"{c.var} your proof allows?")
        else:
            h2 = (f"Your hypothesis only promises something for certain values. Is the value you use it at on "
                  f"line {k} inside that range for every {c.var} your proof allows?")
        if c.concrete:
            h1 = (f"Line {k} applies your hypothesis {src}. Check that every value it is applied to lies in the "
                  f"range that hypothesis allows.")
            h2 = (f"Work line {k} out by hand for the smallest {c.var} your proof allows. Does the hypothesis "
                  f"still apply there?")
        if c.repeat:
            h1 = _repeat_opening(c, f"work line {k} out by hand for the smallest {c.var} your proof allows.")
        tail = f" So line {k} only holds when {c.cond}." if c.cond else ""
        h3 = (f"{_evidence(c, f' of line {k}')}{tail} Which values of {c.var} does your argument really cover, "
              f"and what is left over?")
        return [h1, h2, h3]

    if st.status == "missing_condition" and c.mistake == "division_by_possible_zero":
        positive = bool(c.cond and ">" in c.cond and "≥" not in c.cond)
        h1 = f"Look at how you got {from_prev}. What did you do to both sides?"
        if positive:
            h2 = (f"Some steps, like dividing, taking a log or a square root, only work for positive values. Could "
                  f"{c.var} be 0 or negative here?")
        else:
            h2 = (f"Dividing or cancelling only works when the thing you divide by is not 0. Could it be 0 for "
                  f"some value of {c.var}?")
        if c.concrete:
            h1 = (f"Between line {p} and line {k} you divided both sides by something or cancelled a factor. "
                  f"What exactly was it?" if p else
                  f"To reach line {k} you divided both sides by something or cancelled a factor. What was it?")
            h2 = f"Could that be 0 for some {c.var}? Try a few small values of {c.var} by hand, positive, negative and zero."
        if c.repeat:
            h1 = _repeat_opening(c, f"try line {k} by hand with a few small values of {c.var}, including zero "
                                    f"and negative ones.")
        tail = f" So line {k} only holds when {c.cond}." if c.cond else ""
        q = (f"Does line {p} still hold at {c.assign}, and what does that tell you about line {k}?" if p and c.assign
             else f"What does your argument say about that case?")
        return [h1, h2, f"{_evidence(c, f' of line {k}')}{tail} {q}"]

    if st.status == "missing_condition":
        h1 = f"Look at line {k}: does it hold for every value of {c.var} you allow, or only for some?"
        h2 = (f"Line {k} holds when {c.cond}. What is different about the values of {c.var} outside that?"
              if c.cond else f"Which values of {c.var} could make line {k} fail?")
        if c.concrete:
            h1 = f"Line {k} fails for some values of {c.var}. Find them: try the smallest values your proof allows."
        if c.repeat and c.mistake:
            h1 = _repeat_opening(c, f"try line {k} by hand for the smallest {c.var} your proof allows.")
        if c.assign:
            h3 = f"{_evidence(c, f' of line {k}')} Which part of your argument breaks there?"
        else:
            h3 = (f"Pick a value of {c.var} that does not satisfy {c.cond} and work line {k} out by hand. What goes "
                  f"wrong?" if c.cond else f"Work line {k} out by hand for a small value. What goes wrong?")
        return [h1, h2, h3]

    if st.status == "false" and st.detail.inconsistent:
        h1 = f"Look at your assumption on line {k} next to the definitions and the lines above it."
        h2 = f"Can everything line {k} assumes be true at once? Test it at the smallest values it talks about."
        if c.concrete:
            h1 = (f"Line {k} assumes something that clashes with the definitions or the lines above. Test it at "
                  f"the smallest values it talks about.")
            h2 = f"Which values does line {k} make a claim about? Is it true for every one of them?"
        if c.assign:
            h3 = f"{_evidence(c)} Is that really what you meant line {k} to assume?"
        else:
            h3 = (f"Line {k} contradicts the lines above, so nothing can satisfy it. Which of the values it "
                  f"talks about did you not mean to include?")
        return [h1, h2, h3]

    if st.status == "false" and c.mistake == "arithmetic_slip":
        if p:
            h1 = f"Compare line {k} with line {p}: something changed between them that should not have."
        else:
            h1 = f"Look again at line {k}: are its two sides really equal?"
        h2 = f"Work out each side of line {k} separately, term by term. Which term is different on the two sides?"
        if c.concrete:
            h1 = (f"Line {k} claims to equal line {p}, but the two are not equal. Compare them one term at a time."
                  if p else f"The two sides of line {k} are not equal. Compare them one term at a time.")
            h2 = f"Put a small value of {c.var} into both sides of line {k}. Which term gives a different number?"
        if c.repeat:
            h1 = _repeat_opening(c, f"put a small value of {c.var} into both sides of line {k} and compare.")
        if c.assign:
            h3 = f"{_evidence(c)} Which term accounts for the difference?"
        else:
            h3 = f"Expand both sides of line {k} fully. Which term does not match?"
        return [h1, h2, h3]

    if st.status == "false":  # an inequality, or a claim we could not classify
        h1 = f"Look at line {k} and ask why it should follow from the line above it."
        h2 = f"Does line {k} hold for every value of {c.var} you allow? Check the step {from_prev}."
        if c.concrete:
            h1 = f"Line {k} does not hold for every {c.var}. Test the smallest values your proof allows."
            h2 = f"Which reason did you use for line {k}? Does it really give the inequality in that direction?"
        if c.repeat and c.mistake:
            h1 = _repeat_opening(c, f"test line {k} by hand for a few small values of {c.var}.")
        if c.assign:
            h3 = f"{_evidence(c)} Which step of your reasoning fails at that value?"
        else:
            h3 = f"Test line {k} at a few small values. Where does your reasoning break?"
        return [h1, h2, h3]

    # not_justified
    h1 = f"Line {k} may well be true, but the reason is not on the page. What takes you {from_prev}?"
    h2 = f"Name the rule or earlier line you used for line {k}. Is it one of the lines above, or something you have not stated yet?"
    if c.concrete:
        h1 = (f"The jump from line {p} to line {k} is where the reason is missing. What fact makes that jump work?"
              if p else f"Line {k} is where the reason is missing. What fact makes it work?")
        h2 = f"Try line {k} for one small value by hand. What made it true there, and does that work in general?"
    if c.repeat:
        h1 = _repeat_opening(c, f"try line {k} by hand for one small value, then ask why it holds in general.")
    h3 = (f"We found no value where line {k} fails, so the gap is the reason, not the claim. Which in-between "
          f"step would convince a reader who doubts line {k}?")
    return [h1, h2, h3]


def _generic_hints(c: _Ctx) -> list[str]:
    """Last resort if a template somehow fails the critic: no maths at all, so it always passes."""
    k = c.k
    h3 = f"Try line {k} at {c.assign}. Does it still hold there?" if c.assign else \
        f"Try line {k} with a small value by hand. Does it still hold?"
    return [f"Look again at line {k} and the line before it.",
            f"Which earlier line or rule does line {k} rely on, and does it really apply here?",
            h3]


def template_ladder(step: StepResult, proof: CheckResult, profile: StudentProfile | None = None, *,
                    profile_includes_this_step: bool = True) -> list[str]:
    """The deterministic ladder. Always passes the critic (falls back to a maths-free ladder if not)."""
    c = _context(step, proof, profile, profile_includes_this_step)
    hints = _template_hints(c, proof)
    if critique(hints, step, proof):
        hints = _generic_hints(c)
    return hints


# =====================================================================================================
# The model path
# =====================================================================================================

_SCHEMA = {
    "type": "object",
    "properties": {"look": {"type": "string"}, "check": {"type": "string"}, "evidence": {"type": "string"}},
    "required": ["look", "check", "evidence"],
}
_STATUS_WORDS = {
    "false": "does not hold",
    "missing_condition": "holds only under an extra condition",
    "not_justified": "not shown to follow from the lines above",
}


def _system_prompt() -> str:
    return (PROMPTS_DIR / "tutor_system.txt").read_text(encoding="utf-8").strip()


def build_prompt(step: StepResult, proof: CheckResult, profile: StudentProfile | None = None, *,
                 feedback: list[str] | None = None, profile_includes_this_step: bool = True) -> list[dict]:
    """The messages for the tutor call. Short on purpose: the model reads and writes at CPU speed."""
    c = _context(step, proof, profile, profile_includes_this_step)
    shown = {s.step for s in c.before}
    earlier = []
    if c.hyp and c.hyp.step not in shown:
        earlier.append(c.hyp)
    earlier += c.before
    u = [f"Problem line {c.k}: {step.student_line}",
         f"It says: {step.readback}",
         f"Verdict: {_STATUS_WORDS.get(step.status, step.status)}",
         f"Reason shown to the student: {step.reason}"]
    if step.counterexample:
        u.append(f"Failing case: {step.counterexample}")
    if c.cond:
        u.append(f"Holds only when: {c.cond}")
    if step.depends_on:
        u.append(f"It rests on line(s) {', '.join(map(str, step.depends_on))}, which have a problem.")
    if earlier:
        u.append("Lines above:")
        for s in earlier:
            tag = " (the student's assumption)" if s.status == "assumption" else ""
            u.append(f"  line {s.step}{tag}: {s.student_line}")
    if c.mistake:
        u.append(f"Kind of mistake: {MISTAKE_LABELS[c.mistake]}.")
    if c.repeat:
        u.append("The student has made this kind of mistake before: make hint 1 ask them to try a small case "
                 "by hand (do not give the failing case yet).")
    if c.concrete:
        u.append("This student usually needs all three hints: make hint 1 already name the exact thing to look "
                 "at on the line.")
    if feedback:
        u.append("Your last hints were rejected. Write new ones, and this time:")
        u += [f"- {line}" for line in _feedback_lines(feedback)]
    return [{"role": "system", "content": _system_prompt()}, {"role": "user", "content": "\n".join(u)}]


def _feedback_lines(problems: list[str]) -> list[str]:
    """Critic problems -> short instructions for the model's next attempt (deduplicated, at most 4)."""
    out: list[str] = []
    for p in problems:
        rule = p.split(":", 1)[0]
        quoted = re.findall(r"\"([^\"]+)\"", p)
        if rule == "new_maths" and quoted:
            line = f"do not write \"{quoted[0]}\"; ask the student to work it out instead"
        elif rule == "fix":
            line = "do not tell the student what to change; only ask questions" + (
                f" (you wrote \"{quoted[0]}\")" if quoted else "")
        elif rule == "lean":
            line = "use plain maths, no code or Lean names"
        elif rule == "question":
            line = "end the evidence hint with a question"
        elif rule == "evidence" and "too early" in p:
            line = "keep the failing case out of the look hint"
        elif rule == "evidence":
            line = "the evidence hint must state the failing case exactly as given"
        else:
            line = "give exactly three different short hints"
        if line not in out:
            out.append(line)
    return out[:4]


_PREFIX_RE = re.compile(r"^\s*(?:hint\s*\d\s*[:.)\-–]\s*|\d\s*[.)]\s*)", re.I)


def parse_reply(text: str) -> list[str] | None:
    """The model's JSON -> three hint strings, or None if it is not usable."""
    try:
        d = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(d, dict) and all(isinstance(d.get(k), str) for k in ("look", "check", "evidence")):
        raw = [d["look"], d["check"], d["evidence"]]
    elif isinstance(d, dict) and isinstance(d.get("hints"), list):
        raw = d["hints"]
    else:
        return None
    if not all(isinstance(h, str) for h in raw):
        return None
    return [_PREFIX_RE.sub("", re.sub(r"\s+", " ", h)).strip() for h in raw]


def make_hints(
    step: StepResult,
    proof: CheckResult,
    profile: StudentProfile | None = None,
    *,
    mode: str | None = None,  # "model" | "template"; default config.HINTS_MODE
    model: str | None = None,  # default config.TEXT_MODEL
    timeout: float = 180,
    profile_includes_this_step: bool = True,
    trace: list[dict] | None = None,  # if given, one entry per model attempt is appended (for the run log)
) -> HintLadder:
    """Write the 3-level hint ladder for one failed step.

    Raises ValueError for a step with nothing to hint at (verified without depends_on, assumption, note,
    unreadable, translation_failed).
    """
    start = time.perf_counter()
    if step.status not in HINTABLE and not (step.status == "verified" and step.depends_on):
        raise ValueError(f"no hints for a step with status {step.status!r}")
    mode = mode or config.HINTS_MODE
    template = template_ladder(step, proof, profile, profile_includes_this_step=profile_includes_this_step)
    if mode == "template" or step.status not in HINTABLE:
        return HintLadder(hints=template, source="template", seconds=time.perf_counter() - start)

    ctx = _context(step, proof, profile, profile_includes_this_step)
    rejections = 0
    feedback: list[str] | None = None
    for attempt in range(MAX_ATTEMPTS):
        messages = build_prompt(step, proof, profile, feedback=feedback,
                                profile_includes_this_step=profile_includes_this_step)
        entry: dict = {"attempt": attempt + 1}
        try:
            reply = llm.chat(model or config.TEXT_MODEL, messages, role="tutor", format=_SCHEMA,
                             options={"num_predict": 200, "temperature": 0 if attempt == 0 else 0.6,
                                      "seed": attempt},
                             timeout=timeout)
        except llm.LLMError as e:
            entry.update(outcome="model_error", error=str(e)[:200])
            if trace is not None:
                trace.append(entry)
            break
        entry.update(seconds=round(reply.seconds, 2), prompt_tokens=reply.prompt_tokens,
                     output_tokens=reply.output_tokens, cached=reply.cached)
        hints = parse_reply(reply.text)
        if hints and len(hints) == 3 and ctx.repeat:
            # The repeat is decided in code and said in code: the model does not reliably follow it.
            hints[0] = f"Pattern spotted: you have made this kind of mistake before ({MISTAKE_LABELS[ctx.mistake]}). {hints[0]}"
        problems = critique(hints, step, proof) if hints is not None else ["the reply was not three hints in JSON"]
        entry.update(hints=hints if hints is not None else reply.text[:300], problems=problems)
        if trace is not None:
            trace.append(entry)
        if not problems:
            return HintLadder(hints=hints, source="model", critic_rejections=rejections,
                              seconds=time.perf_counter() - start)
        rejections += 1
        feedback = problems
    return HintLadder(hints=template, source="template", critic_rejections=rejections,
                      seconds=time.perf_counter() - start)
