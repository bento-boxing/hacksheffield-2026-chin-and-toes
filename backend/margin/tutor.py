"""Tutor and critic: a failed step -> three hints that never give the fix. Spec: docs/backend-plan.md, part 4.

Pure functions: no HTTP, no storage, no global state.

- `make_hints` writes the ladder: one model call (role "tutor"), checked by the critic, regenerated at most
  twice with the critic's reasons fed back, then the deterministic template. The template is also used when
  the model is unreachable, raises anything, runs past `deadline_s`, or `config.HINTS_MODE == "template"`.
- `critique` is the critic, in code. It returns a list of plain-English problems; empty means accepted.
- `template_ladder` is the deterministic ladder; whatever it returns has passed the critic.
- `classify_mistake` and `practice_questions` are code only.

The critic's rules (each problem it reports starts with the rule's name):

  shape      exactly three hints, each non-empty, at most MAX_HINT_CHARS, and genuinely different (no two
             hints share a run of 7 words or are 75% the same word sequence)
  question   the last hint asks the student a question
  fix        wording that edits the proof or hands over the repair: an editing verb whose object is the proof
             ("replace the hypothesis", "add a base case", "change it", "rewrite line 2"); "you should / must /
             need to / you'll want to"; "X should be / should equal / needs to cover" (not inside a what/which/
             how question); "the correct/right X is"; "use ... instead"; "the fix"; "the missing reason is";
             "first ... then" recipes; "X, not Y" corrections; treating a case "separately"; naming the term
             that was lost or added ("you dropped the + 1", "the 1 went missing", "an extra 2k")
  fix_type   rules that depend on the kind of mistake: for a hypothesis used outside its range, no mention of
             base cases or where the induction starts; for dividing by something that could be 0, no
             "separately", "rule out", "only after", "exclude" or "the zero case"
  new_maths  every equation or inequality, every expression with an operator, every coefficient term such as
             "5k", and every function value such as "T(3)" must appear in the proof's lines, readbacks, this
             step's reason, counterexample or passes_with. Number words count as digits ("n equals three" is
             "n = 3"). In hint 3, a relation between the counterexample's own two values ("1 ≤ 0") is allowed.
  two_values two values for the same variable joined by "or"/"either" (the corrected conclusion "x = 0 or
             x = 1"), unless the proof itself says it
  lean       Lean syntax, tactic names, identifiers with "_" or dotted names, hypothesis names, the word Lean
  evidence   with a counterexample: the last hint shows it (the assignment and both values); hint 1 does not;
             hints 1 and 2 do not give the size of a difference ("exactly 1 more"), which is evidence too

For a false line the checker's reason names the failing link and its two expressions ("at k = 1, T(k) + 2k + 1
is 4 but k² + 2k is 3"), and how they differ when the numbers show a simple pattern ("exactly 1 more"); the
template reads them back with `checker.parse_false_reason`, so everything a hint quotes is on the student's
screen already.

Before any rule runs, text is normalised: compatibility forms (full-width "＝３", maths italic letters) become
plain characters, Cyrillic/Greek look-alike letters become Latin, invisible characters are removed.

Limits, stated honestly: this is a pattern-based critic. It catches the leak shapes listed above and the
test suite's attack ladders, but a determined paraphrase in plain words (for example describing the missing
base case without the words "base case", "start" or a number) can still get through. It cannot check that a
hint points at the right line, or that a hint is helpful, only that it does not leak.
"""

from __future__ import annotations

import difflib
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from . import config, llm
from .checker import NamedFailure, parse_false_reason, pretty_expr, readback_links
from .lean_agent import last_expression, starts_with_relation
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
    """Only the claim itself: drop a leading "For n ≥ 2 and k = ...:" / "for all k ≥ 1," clause and a trailing
    "for every k ≥ 1" / "for k = ..." clause, which are context, not the relation being claimed."""
    s = re.sub(r"^\s*for\b[^,:]*[,:]\s*", "", readback, flags=re.I)
    s = re.sub(r"\s*,?\s*\b(?:for|whenever)\s+(?:all|every|each|any|some)?\s*[A-Za-z]\b.*$", "", s, flags=re.I)
    return s or readback


def classify_mistake(step: StepResult) -> MistakeType | None:
    """Name the kind of mistake (for memory and for adapting hints), or None for a step with no mistake.

    Pure: it does not write `step.detail.mistake_type`; the caller stores the result.
    """
    if step.detail.overridden_by:
        return None
    if step.status == "not_justified":
        return "unjustified_step"
    if step.status == "missing_condition":
        # the zero condition first: "x != 0" is a division problem even when the step also used a hypothesis
        if step.passes_with and _ZERO_CONDITION.match(step.passes_with):
            return "division_by_possible_zero"
        mentions = bool(_HYPOTHESIS_WORDS.search(step.readback) or _HYPOTHESIS_WORDS.search(step.student_line))
        if step.detail.tactic == "hypothesis" or mentions:
            return "hypothesis_out_of_range"
        return None
    if step.status == "false":
        if step.detail.inconsistent:
            return None  # an assumption that contradicts the lines above: none of the five types
        claim = _claim_part(step.readback or step.student_line)
        claim = claim.replace("=>", "⇒").replace("->", "→").replace("!=", "≠")
        if _INEQUALITY.search(claim):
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
# The critic: normalising text
# =====================================================================================================

_CONFUSABLES = str.maketrans({
    # Cyrillic
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ԁ": "d", "һ": "h", "ԛ": "q", "ԝ": "w", "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H",
    "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X", "Ѕ": "S", "І": "I", "Ј": "J",
    # Greek capitals and omicron (lower-case Greek letters stay: they are real maths)
    "ο": "o", "Ο": "O", "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
    # dashes and minus
    "−": "-", "–": "-", "‒": "-",
})
_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)
_KEEP = set("ℕℤℚℝℂ")  # double-struck sets stay as they are (the Lean rule looks for them)


def _clean(s: str) -> str:
    """Compatibility forms -> plain (full-width, maths italic, ligatures), look-alikes -> Latin, invisibles out.
    Superscripts, subscripts and vulgar fractions are kept: they carry meaning (k², log₂, ½)."""
    s = s.translate(_INVISIBLE)
    out = []
    for ch in s:
        d = unicodedata.decomposition(ch)
        if ch not in _KEEP and d.startswith(("<wide>", "<narrow>", "<font>", "<compat>", "<noBreak>")):
            out.append(unicodedata.normalize("NFKC", ch))
        else:
            out.append(ch)
    return "".join(out).translate(_CONFUSABLES)


_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
_NUMWORD = r"\b(" + "|".join(_NUMBER_WORDS) + r")\b"


def _mathify(s: str) -> str:
    """Maths said in words -> symbols, so it is checked like digits: "n equals three" -> "n = 3",
    "five k" -> "5k"."""
    s = re.sub(r"\bis\s+equal\s+to\b|\bequals\b", "=", s, flags=re.I)
    s = re.sub(_NUMWORD + r"\s+([b-zB-HJ-Z])\b", lambda m: f"{_NUMBER_WORDS[m.group(1).lower()]}{m.group(2)}",
               s, flags=re.I)
    return re.sub(_NUMWORD, lambda m: str(_NUMBER_WORDS[m.group(1).lower()]), s, flags=re.I)


# =====================================================================================================
# The critic: wording rules
# =====================================================================================================

# What an editing verb must have as its object to count as editing the proof.
_OBJ = (r"(?:line\s*\d+|it\b|(?:the|your|this|that|a|an|another|one\s+more|an?\s+extra|extra|a\s+second|"
        r"a\s+separate|a\s+new)\s+(?:[\w-]+\s+)?(?:hypothes[ie]s|assumptions?|base\s+cases?|cases?|induction|"
        r"proof|claim|conclusion|conditions?|restrictions?|requirements?|inequality|equation|range|bound|"
        r"statement)\b)")
_EDIT_VERBS = (r"(?:write|add|replace|change|rewrite|insert|restrict|delete|remove|swap|extend|strengthen|weaken|"
               r"widen|narrow|amend|fix|correct|modify|edit|cross\s+out)")

# (pattern, why, modal): modal rules are skipped in a sentence that is a what/which/how/why question,
# so "What should be true of k for line 2 to apply?" is allowed and "n should be at least 3" is not.
_FIX_PATTERNS: list[tuple[str, str, bool]] = [
    (r"\byou(?:'ll|\s+will)\s+(?:want|need|have)\s+to\b", "tells the student what to do", False),
    (r"\byou\s+(?:should|must|need\s+to|have\s+to|ought\s+to|might\s+want\s+to)\b", "tells the student what to do",
     False),
    (rf"\b{_EDIT_VERBS}\s+{_OBJ}", "tells the student to edit the proof", False),
    (r"\bchange\b[^.?!]{0,40}?\b(?:on|in)\s+line\s*\d+\s+(?:to|into)\b", "says change ... to", False),
    (r"\bthe\s+(?:right|correct)\s+(?!side\b|hand\b|-hand\b)(?:[\w-]+\s+){0,2}?(?:is|are|would\s+be|reads|says)\b",
     "gives the correct version",
     False),
    (r"\bcorrect(?:ed|ion)\b", "talks about a corrected version", False),
    (r"\b(?:should|ought\s+to|must|needs?\s+to|has\s+to|have\s+to)\s+(?:be|read|say|equal|start|begin|cover|include|"
     r"have\s+been|hold\s+for|go)\b", "says what the proof should be", True),
    (r"\b(?:meant|supposed|intended)\s+to\s+(?:be|equal|say|read|give)\b|\bdid\s+you\s+mean\b",
     "suggests what the line was meant to be", False),
    (r"\b(?:use|write|put|have)\b[^.?!]{0,40}?\binstead\b", "proposes something to use instead", False),
    (r"\b(?:the|a|one|easy|simple|quick)\s+fix\b|\bto\s+fix\s+(?:this|it|the)\b|\bfix\s+(?:this|it)\s+by\b",
     "talks about the fix", False),
    (r"\bthe\s+(?:answer|solution|repair)\s+is\b", "gives the answer", False),
    (r"\bthe\s+missing\s+(?:[\w-]+\s+){0,2}?(?:is|are|was|would\s+be)\b", "names the missing piece", False),
    (r"\bfirst\b[^.?!]{0,60}?\bthen\b", "gives a recipe (first ... then)", False),
    (r"\badd(?:ing|ed)?\s+(?:a|an|the|another|one\s+more|an\s+extra|extra|a\s+separate|a\s+second|a\s+new)?\s*"
     r"(?:base\s+cases?|cases?|conditions?|assumptions?|hypothes[ie]s|restrictions?|requirements?)\b",
     "says to add a case or condition", False),
    (r"\b(?:extra|another|second|separate|new|additional|further|two|2)\s+base\s+cases?\b", "names a new base case",
     False),
    (r"\bbase\s+cases?\s+(?:for|at|of|when)\s+\w+\s*(?:=|≥|>|>=)", "names a new base case", False),
    (r"\b(?:start|begin)\s+(?:the\s+)?induction\s+(?:at|from)\b|\binduction\s+(?:should|must|could|ought\s+to|"
     r"needs\s+to)\s+(?:start|begin)\b", "says where the induction should start", False),
    (r"\b(?:consider(?:ed|ing)?|prov(?:e|ed|ing)|check(?:ed|ing)?|handl(?:e|ed|ing)|treat(?:ed|ing)?|"
     r"deal(?:t|ing)?\s+with|do(?:ing)?|cover(?:ed|ing)?|look(?:ed|ing)?\s+at)\b[^.?!]{0,40}?"
     r"\b(?:cases?|values?|zero|[a-zA-Z]\s*=\s*[-\w.]+)\b[^.?!]{0,15}?\bseparately\b",
     "says to treat a case separately", False),
    (r"\bas\s+a\s+special\s+case\b", "says to treat a special case", False),
    (r"\bif\s+you\s+(?:assume|restrict|require)\s+(?:a\s+|that\s+)?(?:larger|bigger|smaller|stronger|weaker|"
     r"different|wider|narrower|more|less|extra)\b", "suggests the repair as a question", False),
    (rf"\bif\s+you\s+{_EDIT_VERBS}\s+{_OBJ}", "suggests the repair as a question", False),
    (r"\btry\s+(?:restricting|requiring|adding|changing|replacing|starting|rewriting)\b", "suggests the repair",
     False),
    (r"\bmake\s+sure\s+(?:to|you)\s+(?:write|add|state|include|restrict|assume)\b|\bjust\s+(?:write|add|change|"
     r"use|assume|restrict)\b", "tells the student what to write", False),
]
_FIX_RE = [(re.compile(p, re.I), why, modal) for p, why, modal in _FIX_PATTERNS]

# Naming the term that was lost or added ("you dropped the + 1", "the 1 went missing", "an extra 2k"): that is
# the repair. Line numbers and assignments ("line 3", "k = 1") are blanked first so they do not count as terms.
# Saying how the two sides differ ("exactly 1 more") is evidence, not a named term, and is not caught here.
_LOSS = (r"(?:drop(?:ped|ping|s)?|lost|los(?:e|es|ing)|forg(?:o|e)t(?:ten|ting|s)?|(?:left|leav(?:e|es|ing))\s+"
         r"(?:it\s+)?out|omit(?:ted|ting|s)?|missed|missing|disappear(?:ed|s|ing)?|vanish(?:ed|es|ing)?|gone)")
_TERM = r"(?:[+\-−]\s*\d+(?:\.\d+)?[a-zA-Z²³]?|(?:(?<=\s)|^)\d+(?:\.\d+)?[a-zA-Z²³]?)(?![\w.)])"
_ART = r"(?:(?:the|a|an|that|this|your|its)\s+)?(?:term\s+)?"
_NAMED_TERM_RE = [re.compile(p, re.I) for p in (
    rf"\b{_LOSS}\b\s+{_ART}{_TERM}",  # "you dropped the + 1", "forgot a 1"
    rf"{_TERM}\s+(?:term\s+)?(?:(?:is|was|has|had|got|went|has\s+been|was\s+been)\s+)?{_LOSS}\b",  # "+1 went missing"
    rf"\b(?:extra|additional|spurious|stray|unwanted|surplus)\s+(?:term\s+)?{_TERM}",  # "an extra 2k"
    rf"{_TERM}\s+too\s+many\b",
)]
_LINE_REF_RE = re.compile(r"\blines?\s+\d+(?:\s*(?:,|and|to|or)\s*\d+)*|\b[a-zA-Z]\s*(?:=|≥|≤|>|<|≠)\s*-?\d+(?:\.\d+)?",
                          re.I)
# The size of the difference belongs in the last hint only.
_DIFF_SIZE_RE = re.compile(r"\bexactly\b[^.?!]{0,25}?\b(?:more|less|bigger|smaller|larger|greater|fewer)\b"
                           r"|\bdiffer(?:s|ence)?\s+(?:of|by)\s+(?:exactly\s+)?[-+−]?\d", re.I)
# "make five k, not six k", "≥, not =": a correction, unless the proof data itself says it
_NOT_Y_RE = re.compile(r"[^\s,.;:?!]+(?:\s+[^\s,.;:?!]+)?\s*,\s*not\s+(?!only\b|just\b|yet\b|necessarily\b|always\b"
                       r"|every\b|all\b|for\b|because\b|since\b|in\b|at\b|on\b)[^\s,.;:?!]+(?:\s+[^\s,.;:?!]+)?", re.I)
_WH_START = re.compile(r"^\W*(?:what|which|how|why|when|where|who)\b", re.I)

# Rules that depend on the kind of mistake.
_TYPE_PATTERNS: dict[str, list[tuple[str, str]]] = {
    "hypothesis_out_of_range": [
        (r"\bbase[\s-]*cases?\b", "mentions base cases (that is the repair here)"),
        (r"\b(?:start|starts|started|starting|begin|begins|began|beginning)\b",
         "mentions where the induction starts (that is the repair here)"),
        (r"\bone\s+later\b|\bnext\s+value\s+up\b|\b(?:one\s+)?(?:extra|more|another|additional)\s+(?:value|case|"
         r"starting)\b|\binduction\s+from\b", "points at an extra starting value (that is the repair here)"),
    ],
    "division_by_possible_zero": [
        (r"\bseparately\b|\bon\s+its\s+own\b", "says to treat the zero case on its own (that is the repair here)"),
        (r"\brul(?:e|ed|es|ing)\s+out\b|\bonly\s+after\b|\bexclud(?:e|ed|es|ing)\b|\bset\s+aside\b",
         "says to rule out zero first (that is the repair here)"),
        (r"\b(?:zero|0)\s+case\b|\bcase\s+(?:where|when)\s+\w+\s*(?:=|is)\s*(?:0|zero)\b",
         "names the zero case (that is the repair here)"),
    ],
}
_TYPE_RE = {t: [(re.compile(p, re.I), why) for p, why in ps] for t, ps in _TYPE_PATTERNS.items()}

_LEAN_PATTERNS: list[tuple[str, str]] = [
    (r":=", "Lean ':='"),
    (r"\bby\s+(?:norm_num|ring|omega|linarith|nlinarith|simp|decide|positivity|field_simp|exact|apply|intro|rw)\b",
     "a Lean tactic block"),
    (r"\b(?:norm_num|nlinarith|linarith|simp_all|field_simp|apply_assumption|omega|sorry|positivity|gcongr|logb)\b",
     "a Lean tactic or name"),
    (r"\b[A-Za-z]\w*_\w+\b", "an identifier with an underscore"),
    (r"\b[A-Za-z]\w+\.[A-Za-z]\w+", "a dotted (library) name"),
    (r"\bh[A-Z0-9]\w*\b|\bh(?![ei]\b)[a-z]\b|\bih\b", "a Lean hypothesis name"),
    (r"\(\s*\w+\s*:\s*[ℕℝℤℚ]\s*\)|:\s*[ℕℝℤℚ]\s*\)", "a Lean type ascription"),
    (r"[↑⟨⟩]|∀\s*\w+\s*,|\bfun\s+\w+\s*(?:=>|↦)", "Lean notation"),
    (r"\bLean\b|\btactics?\b|MARGIN", "talks about the checker's internals"),
]
_LEAN_RE = [(re.compile(p), why) for p, why in _LEAN_PATTERNS]

# =====================================================================================================
# The critic: maths in free text
# =====================================================================================================

_REL = r"<=>|<=|>=|!=|==|≤|≥|≠|⩽|⩾|≈|<|>|="
_TOKEN_RE = re.compile(
    rf"(?P<rel>{_REL})"
    r"|(?P<num>\d+(?:\.\d+)?)"
    r"|(?P<word>[A-Za-z]+[₀-₉′]*)"
    r"|(?P<greek>[α-ωΑ-Ω])"
    r"|(?P<sym>[+\-*/^·×÷()\[\]{}⌈⌉⌊⌋√∑Σ∏|!²³¹⁰⁴⁵⁶⁷⁸⁹⁺⁻ⁿ½⅓¼¾₀-₉′])"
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
_TERM_RE = re.compile(r"(?<![\w.])\d+(?:\.\d+)?[a-zA-Z](?![a-zA-Z(])")  # 5k, 3n
_FUNC_VALUE_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]\(\s*-?\d[\d.]*\s*\)")  # T(3)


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


def _norm_text(s: str) -> str:
    s = re.sub(r"\^\(?(\d+)\)?", lambda m: m.group(1).translate(_SUPERSCRIPT), s)
    s = s.replace("½", "1/2").replace("sqrt", "√").replace("log_2", "log₂")
    return re.sub(r"[\s·×*]+", "", s)


def _norm_expr(s: str) -> str:
    return _strip_unmatched(_norm_text(s).rstrip("."))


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
        kind, tok = m.lastgroup, m.group(0)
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


def _maths(text: str) -> tuple[list[_Atom], list[str]]:
    """Relations (as atoms "a op b") and stand-alone expressions found in `text`."""
    atoms: list[_Atom] = []
    exprs: list[str] = []
    for run in _chains(text):
        operands, ops, cur = [], [], []
        for kind, tok in run:
            if kind == "r":
                operands.append("".join(cur).strip())
                ops.append(tok)
                cur = []
            else:
                cur.append(tok)
        operands.append("".join(cur).strip())
        exprs += [o for o in operands if o]
        for i, op in enumerate(ops):
            left, right = operands[i], operands[i + 1]
            atoms.append(_Atom(_norm_expr(left), op, _norm_expr(right), f"{left} {op} {right}".strip()))
    return atoms, exprs


class _Sources:
    """Everything a hint may quote maths from, normalised the same way as the hints."""

    def __init__(self, texts: list[str]):
        self.texts = [_mathify(_clean(t)) for t in texts if t]
        self.atoms: set[tuple[str, str, str]] = set()
        self.partial: set[tuple[str, str, str]] = set()
        self.ops: set[str] = set()
        for t in self.texts:
            for a in _maths(t)[0]:
                k = a.key()
                self.atoms.add(k)
                self.ops.add(k[1])
                self.partial.add(("L", k[1], k[0]))
                self.partial.add(("R", k[1], k[2]))
        self.blob = "\n".join(_norm_text(t) for t in self.texts)
        self.lower = "\n".join(re.sub(r"\s+", " ", t.lower()) for t in self.texts)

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

    def has_words(self, q: str) -> bool:
        return re.sub(r"\s+", " ", q.lower()).strip(" .,;:!?") in self.lower


def _sources(step: StepResult, proof: CheckResult) -> _Sources:
    texts: list[str] = []
    for s in proof.steps:
        texts += [s.student_line, s.readback]
    if not any(s.step == step.step for s in proof.steps):
        texts += [step.student_line, step.readback]
    texts += [step.reason, step.counterexample or "", step.passes_with or ""]
    return _Sources(texts)


def _parse_counterexample(cx: str | None) -> tuple[list[_Atom], list[str]]:
    """("n = 2: left side is 1, right side is 0") -> ([n = 2], ["1", "0"])."""
    if not cx:
        return [], []
    cx = _clean(cx)
    head = cx.split(":", 1)[0]
    atoms = [a for a in _maths(head)[0] if a.op == "=" and a.left and a.right]
    sides = re.search(r":\s*left side is (.+?), right side is (.+?)\.?\s*$", cx)
    return atoms, [v.strip() for v in sides.groups()] if sides else []


_QUOTE_RE = re.compile(r"“([^”]*)”|\"([^\"]*)\"|‘([^’]*)’")
_SENTENCE_RE = re.compile(r"[^.?!]+[.?!]?")
_TWO_VALUES_RE = re.compile(r"\b([a-zA-Z])\s+(?:\w+\s+){0,2}?(?:be|=)\s+(-?\d[\d.]*)\s*,?\s*(?:or|and)\s+(-?\d[\d.]*)\b")
_EITHER_RE = re.compile(r"\beither\s+[a-zA-Z]\s*=\s*-?\d", re.I)


def _words(h: str) -> list[str]:
    return re.findall(r"\w+", h.lower())


def _near_duplicates(hints: list[str]) -> list[tuple[int, int]]:
    out = []
    for i in range(3):
        for j in range(i + 1, 3):
            a, b = _words(hints[i]), _words(hints[j])
            if not a or not b:
                continue
            sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
            run = sm.find_longest_match(0, len(a), 0, len(b)).size
            if a == b or run >= 7 or sm.ratio() >= 0.75:
                out.append((i + 1, j + 1))
    return out


def critique(hints: list[str], step: StepResult, proof: CheckResult) -> list[str]:
    """The critic. Returns the problems found, in plain English; an empty list means the ladder is accepted."""
    if not isinstance(hints, list) or len(hints) != 3:
        return [f"shape: need exactly 3 hints, got {len(hints) if isinstance(hints, list) else 'none'}"]
    raw = [h.strip() if isinstance(h, str) else "" for h in hints]
    clean = [_clean(h) for h in raw]
    problems: list[str] = []
    for i, h in enumerate(raw, 1):
        if not h:
            problems.append(f"shape: hint {i} is empty")
        elif len(h) > MAX_HINT_CHARS:
            problems.append(f"shape: hint {i} is too long ({len(h)} characters, limit {MAX_HINT_CHARS})")
    for i, j in _near_duplicates(clean):
        problems.append(f"shape: hints {i} and {j} say nearly the same thing")
    if clean[2] and "?" not in clean[2]:
        problems.append("question: hint 3 must ask the student a question")

    src = _sources(step, proof)
    mistake = classify_mistake(step)
    cx_atoms, cx_values = _parse_counterexample(step.counterexample)
    cx_value_set = {_norm_expr(v) for v in cx_values}
    for i, h in enumerate(clean, 1):
        if not h:
            continue
        # quotes of the proof are exempt from the wording rules
        unquoted = _QUOTE_RE.sub(
            lambda m: " " if src.has_quote(next(g for g in m.groups() if g is not None)) else m.group(0), h)
        found = None
        for sentence in _SENTENCE_RE.findall(unquoted):
            for rx, why, modal in _FIX_RE:
                if modal and _WH_START.match(sentence):
                    continue
                m = rx.search(sentence)
                if m:
                    found = (why, m.group(0))
                    break
            if found:
                break
        if not found:
            blanked = _LINE_REF_RE.sub(" ", unquoted)
            for rx in _NAMED_TERM_RE:
                m = rx.search(blanked)
                if m:
                    found = ("names the term that was lost or added", m.group(0))
                    break
        if not found:
            for m in _NOT_Y_RE.finditer(unquoted):
                if not src.has_quote(m.group(0)) and not src.has_words(m.group(0)):
                    found = ("corrects something (\"X, not Y\")", m.group(0))
                    break
        if found:
            problems.append(f"fix: hint {i} {found[0]} (\"{found[1].strip(' .:!?')}\")")
        for rx, why in _TYPE_RE.get(mistake or "", []):
            m = rx.search(unquoted)
            if m:
                problems.append(f"fix_type: hint {i} {why} (\"{m.group(0)}\")")
                break
        for rx, why in _LEAN_RE:
            m = rx.search(h)
            if m:
                problems.append(f"lean: hint {i} contains {why} (\"{m.group(0)}\")")
                break

        hm = _mathify(h)
        atoms, exprs = _maths(hm)
        for a in atoms:
            if src.has_atom(a):
                continue
            if i == 3 and a.left in cx_value_set and a.right in cx_value_set:
                continue  # "At n = 2, line 5 says 1 ≤ 0": built only from the counterexample's own values
            problems.append(f"new_maths: hint {i} states \"{a.raw}\", which is not in the proof, the reason or "
                            f"the counterexample")
        for e in exprs:
            n = _norm_expr(e)
            if len(n) >= 3 and (set(n) & _OPERATOR_CHARS or "log" in n) and not src.has_expr(e):
                problems.append(f"new_maths: hint {i} writes \"{e}\", which is not in the proof, the reason or "
                                f"the counterexample")
        for rx, what in ((_TERM_RE, "the term"), (_FUNC_VALUE_RE, "the value")):
            for m in rx.finditer(hm):
                if _norm_text(m.group(0)) not in src.blob:
                    problems.append(f"new_maths: hint {i} names {what} \"{m.group(0)}\", which is not in the proof, "
                                    f"the reason or the counterexample")

        for sentence in _SENTENCE_RE.findall(hm):
            if src.has_words(sentence) or src.has_quote(sentence):
                continue
            values: dict[str, set[str]] = {}
            for a in _maths(sentence)[0]:
                if a.op == "=" and re.fullmatch(r"[a-zA-Z]", a.left) and re.fullmatch(r"-?\d[\d.]*", a.right):
                    values.setdefault(a.left, set()).add(a.right)
            for m in _TWO_VALUES_RE.finditer(sentence):
                values.setdefault(m.group(1), set()).update({m.group(2), m.group(3)})
            joined = re.search(r"\b(?:or|either|both)\b", sentence, re.I)
            two = [v for v, vals in values.items() if len(vals) >= 2]
            if (joined and two) or _EITHER_RE.search(sentence):
                problems.append(f"two_values: hint {i} offers two values for {two[0] if two else 'a variable'} "
                                f"(the corrected conclusion)")
                break

    for i in (1, 2):
        m = _DIFF_SIZE_RE.search(clean[i - 1])
        if m:
            problems.append(f"evidence: hint {i} gives the size of the difference (\"{m.group(0)}\") too early")
    if cx_atoms:
        keys1 = {a.key() for a in _maths(_mathify(clean[0]))[0]}
        keys3 = {a.key() for a in _maths(_mathify(clean[2]))[0]}
        missing = [a.raw for a in cx_atoms if a.key() not in keys3]
        for v in cx_values:
            if not re.search(rf"(?<![\w.]){re.escape(v)}(?![\w]|\.\d)", clean[2]):
                missing.append(f"the value {v}")
        if missing:
            problems.append(f"evidence: hint 3 must show the failing case ({', '.join(missing)})")
        early = [a.raw for a in cx_atoms if a.key() in keys1]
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
    var: str  # the variable to talk about, or "the variables"
    assign: str | None  # "n = 2"
    left: str | None  # "1"
    right: str | None  # "0"
    rest: str | None  # the counterexample after the colon
    cond: str | None  # passes_with, pretty: "n ≥ 3"
    repeat: bool
    concrete: bool
    # A false line whose failing link the checker named (from its reason): the two expressions and their values
    named: NamedFailure | None = None
    carried: StepResult | None = None  # the earlier line whose last expression the failing link starts from
    chain: bool = False  # the line holds more than one relation ("= k² + 2k = (k+1)²")
    fx: str | None = None  # a function value in the failing link that the hypothesis line talks about: "T(k)"

    @property
    def small(self) -> str:
        return "small values" if self.var == "the variables" else f"a small value of {self.var}"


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
    """Uses only lines with a smaller step number than `step`, so a step that is not in `proof` still works."""
    above = [s for s in proof.steps if s.step < step.step]
    prev = above[-1] if above else None
    hyp = next((s for s in reversed(above) if s.status == "assumption"), None)
    mistake = classify_mistake(step)
    repeat, concrete = adaptation(mistake, profile, profile_includes_this_step=includes)
    assign = left = right = rest = None
    var = "the variables"
    if step.passes_with:
        mv = re.match(r"\s*([A-Za-z]\w*)", step.passes_with)
        if mv:
            var = mv.group(1)
    if step.counterexample:
        head, _, tail = step.counterexample.partition(":")
        assign, rest = head.strip(), tail.strip() or None
        m = re.match(r"\s*left side is (.+?), right side is (.+?)\.?\s*$", tail)
        if m:
            left, right = m.group(1).strip(), m.group(2).strip()
        mv = re.match(r"\s*([A-Za-z]\w*)\s*=", head)
        if mv and var == "the variables":
            var = mv.group(1)
    c = _Ctx(step, step.step, prev, hyp, above[-2:], mistake, var, assign, left, right, rest,
             _pretty(step.passes_with), repeat, concrete)
    if step.status == "false" and not step.detail.inconsistent:
        c.named = parse_false_reason(step.reason, step.counterexample)
    if c.named:
        c.carried = _carried_from(step, above, c.named)
        c.chain = len(readback_links(step.readback) or []) > 1
        if hyp is not None:
            said = _flat(hyp.readback) + "\n" + _flat(hyp.student_line)
            c.fx = next((f for f in _FUNC_APP.findall(c.named.left) if _flat(f) in said), None)
    return c


_FUNC_APP = re.compile(r"(?<![A-Za-z])[A-Za-z]\([^()]*\)")  # T(k), f(n+1)


def _flat(s: str | None) -> str:
    """An expression for comparison: no spaces or multiplication dots, one wrapping bracket pair dropped."""
    return re.sub(r"[\s·×*]+", "", pretty_expr(s or ""))


def _carried_from(step: StepResult, above: list[StepResult], named: NamedFailure) -> StepResult | None:
    """The line the failing link continues from: line k starts with a relation ("= k² + 2k = …") and the link's
    first expression is where the nearest line above it (notes skipped) ends. The slip is then in the step
    between the two lines."""
    if not starts_with_relation(step.student_line):
        return None
    want = _flat(named.left)
    for s in reversed(above):
        if s.status in ("note", "unreadable"):
            continue
        ends = {_flat(last_expression(t) or "") for t in (s.student_line, _claim_part(s.readback))}
        return s if want and want in ends else None
    return None


# =====================================================================================================
# Template hints (deterministic; template_ladder only returns ladders that pass the critic)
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


def _pick(c: _Ctx, base: tuple[str, str], concrete: tuple[str, str], repeat_h1: str | None) -> tuple[str, str]:
    """Hints 1 and 2 by profile. Repeat wins hint 1 and keeps the plain hint 2 (the concrete hint 2 assumes the
    concrete hint 1 and would repeat the repeat opening); concrete alone changes both."""
    if c.repeat and repeat_h1:
        return repeat_h1, base[1]
    if c.concrete:
        return concrete
    return base


def _named_evidence_hint(c: _Ctx, question: str) -> str:
    """Hint 3 for a false line whose failing link is named: the two expressions and their values, then the
    pattern of the difference when the checker found one (both quoted from the reason), then the question."""
    nf = c.named
    options = []
    if nf.pattern:
        options.append(f"{nf.evidence()} {nf.pattern} {question}")
        options.append(f"{nf.evidence()} For every {nf.who} we tried, the difference is exactly {nf.amount}. "
                       f"{question}")
    options.append(f"{nf.evidence()} {question}")
    return next((o for o in options if len(o) <= MAX_HINT_CHARS), options[-1])


def _named_slip_hints(c: _Ctx) -> list[str]:
    """A false equation whose failing link is named: point at that link, then at the two expressions, then
    show the values and how the two expressions differ. Never the corrected expression or the missing term."""
    k, nf = c.k, c.named
    A, B = nf.left, nf.right
    p = c.carried.step if c.carried else None
    compare = "Expand both and compare them term by term: what changed?"
    if p:
        h1 = (f"Line {k} rewrites the right-hand side of line {p}. Check that every term made it across "
              f"unchanged, and that nothing new appeared.")
        if c.fx and c.hyp:
            h2 = f"In line {k}, {A} became {B}. Put in what line {c.hyp.step} says about {c.fx}, then count the " \
                 f"terms before and after."
        else:
            h2 = f"In line {k}, {A} became {B}. {compare}"
        conc1 = f"Between line {p} and line {k}, {A} became {B}. Compare them one term at a time."
    elif c.chain:
        h1 = f"Line {k} makes more than one claim in a row. Check each step of it on its own."
        h2 = f"In line {k}, {A} became {B}. {compare}"
        conc1 = f"In line {k}, {A} became {B}, and those two are not equal. Compare them one term at a time."
    else:
        h1 = f"Look again at line {k}: are its two sides really equal?"
        h2 = f"Expand {A} and {B} fully and compare them term by term. Which terms do not match?"
        conc1 = f"The two sides of line {k}, {A} and {B}, are not equal. Compare them one term at a time."
    h1, h2 = _pick(
        c,
        (h1, h2),
        (conc1, f"Put {c.small} into {A} and into {B}. Which term gives a different number?"),
        _repeat_opening(c, f"put {c.small} into {A} and into {B}, and compare."))
    if nf.pattern and nf.direction:
        what = f"a difference of exactly {nf.amount}"
        if not re.fullmatch(r"[\d.]+", nf.amount):
            what = f"a difference that grows with {nf.who}"
        question = (f"Where between line {p} and line {k} could {what} come from?" if p else
                    f"Which term could make {what}?")
    else:
        question = "Which term accounts for the difference?"
    return [h1, h2, _named_evidence_hint(c, question)]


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
        quote = _quote_line(c.hyp) if c.hyp else None
        base2 = (f"Line {h} says: “{quote}” Is the value you use it at on line {k} inside that range for every "
                 f"{c.var} your proof allows?" if quote else
                 f"Your hypothesis only promises something for certain values. Is the value you use it at on "
                 f"line {k} inside that range for every {c.var} your proof allows?")
        h1, h2 = _pick(
            c,
            (f"Line {k} uses your induction hypothesis {src}. Look closely at which values that hypothesis covers.",
             base2),
            (f"Line {k} applies your hypothesis {src}. Check that every value it is applied to lies in the range "
             f"that hypothesis allows.",
             f"Work line {k} out by hand for the smallest {c.var} your proof allows. Does the hypothesis still "
             f"apply there?"),
            _repeat_opening(c, f"work line {k} out by hand for the smallest {c.var} your proof allows."))
        tail = f" So line {k} only holds when {c.cond}." if c.cond else ""
        h3 = (f"{_evidence(c, f' of line {k}')}{tail} Which values of {c.var} does your argument really cover, "
              f"and what is left over?")
        return [h1, h2, h3]

    if st.status == "missing_condition" and c.mistake == "division_by_possible_zero":
        positive = bool(c.cond and ">" in c.cond and "≥" not in c.cond)
        if positive:
            base2 = (f"Some steps, like dividing or taking a square root, only work for positive values. Could "
                     f"{c.var} be 0 or negative here?")
        else:
            base2 = (f"Dividing or cancelling only works when the thing you divide by is not 0. Could it be 0 for "
                     f"some value of {c.var}?")
        conc1 = (f"Between line {p} and line {k} you divided both sides by something or cancelled a factor. What "
                 f"exactly was it?" if p else
                 f"To reach line {k} you divided both sides by something or cancelled a factor. What was it?")
        h1, h2 = _pick(
            c,
            (f"Look at how you got {from_prev}. What did you do to both sides?", base2),
            (conc1, f"Could the thing you divided or cancelled by be 0 for some {c.var}? Try a few values of "
                    f"{c.var} by hand, positive, negative and zero."),
            _repeat_opening(c, f"try line {k} by hand with a few small values of {c.var}, including zero and "
                               f"negative ones."))
        tail = f" So line {k} only holds when {c.cond}." if c.cond else ""
        q = (f"Does line {p} still hold at {c.assign}, and what does that tell you about line {k}?" if p and c.assign
             else "What does your argument say about that case?")
        return [h1, h2, f"{_evidence(c, f' of line {k}')}{tail} {q}"]

    if st.status == "missing_condition":
        h1, h2 = _pick(
            c,
            (f"Look at line {k}: does it hold for every value of {c.var} you allow, or only for some?",
             f"Line {k} holds when {c.cond}. What is different about the values of {c.var} outside that?"
             if c.cond else f"Which values of {c.var} could make line {k} fail?"),
            (f"Line {k} fails for some values of {c.var}. Find them: try the smallest values your proof allows.",
             f"Line {k} holds when {c.cond}. What is different about the values of {c.var} outside that?"
             if c.cond else f"Which values of {c.var} could make line {k} fail?"),
            _repeat_opening(c, f"try line {k} by hand for the smallest {c.var} your proof allows.")
            if c.mistake else None)
        if c.assign:
            h3 = f"{_evidence(c, f' of line {k}')} Which part of your argument breaks there?"
        else:
            h3 = (f"Pick a value of {c.var} that does not satisfy {c.cond} and work line {k} out by hand. What goes "
                  f"wrong?" if c.cond else f"Work line {k} out by hand for a small value. What goes wrong?")
        return [h1, h2, h3]

    if st.status == "false" and st.detail.inconsistent:
        h1, h2 = _pick(
            c,
            (f"Look at your assumption on line {k} next to the definitions and the lines above it.",
             f"Can everything line {k} assumes be true at once? Test it at the smallest values it talks about."),
            (f"Line {k} assumes something that clashes with the definitions or the lines above. Test it at the "
             f"smallest values it talks about.",
             f"Which values does line {k} make a claim about? Is it true for every one of them?"),
            None)
        if c.assign:
            h3 = f"{_evidence(c)} Is that really what you meant line {k} to assume?"
        else:
            h3 = (f"Line {k} contradicts the lines above, so nothing can satisfy it. Which of the values it talks "
                  f"about did you not mean to include?")
        return [h1, h2, h3]

    if st.status == "false" and c.mistake == "arithmetic_slip" and c.named:
        return _named_slip_hints(c)

    if st.status == "false" and c.mistake == "arithmetic_slip":
        h1, h2 = _pick(
            c,
            (f"Compare line {k} with line {p}: something changed between them that should not have." if p else
             f"Look again at line {k}: are its two sides really equal?",
             f"Work out each side of line {k} separately, term by term. Which term is different on the two sides?"),
            (f"Line {k} claims to equal line {p}, but the two are not equal. Compare them one term at a time." if p
             else f"The two sides of line {k} are not equal. Compare them one term at a time.",
             f"Put {c.small} into both sides of line {k}. Which term gives a different number?"),
            _repeat_opening(c, f"put {c.small} into both sides of line {k} and compare."))
        h3 = (f"{_evidence(c)} Which term accounts for the difference?" if c.assign else
              f"Expand both sides of line {k} fully. Which term does not match?")
        return [h1, h2, h3]

    if st.status == "false":  # an inequality, or a claim we could not classify
        h1, h2 = _pick(
            c,
            (f"Look at line {k} and ask why it should follow from the line above it.",
             f"Does line {k} hold for every value of {c.var} you allow? Check the step {from_prev}."),
            (f"Line {k} does not hold for every {c.var}. Test the smallest values your proof allows.",
             f"Which reason did you use for line {k}? Does it really give the inequality in that direction?"),
            _repeat_opening(c, f"test line {k} by hand for a few small values of {c.var}.") if c.mistake else None)
        if c.named:
            h3 = _named_evidence_hint(c, "Which step of your reasoning fails at that value?")
        elif c.assign:
            h3 = f"{_evidence(c)} Which step of your reasoning fails at that value?"
        else:
            h3 = f"Test line {k} at a few small values. Where does your reasoning break?"
        return [h1, h2, h3]

    # not_justified
    h1, h2 = _pick(
        c,
        (f"Line {k} may well be true, but the reason is not on the page. What takes you {from_prev}?",
         f"Name the rule or earlier line you used for line {k}. Is it one of the lines above, or something you have "
         f"not stated yet?"),
        (f"The jump from line {p} to line {k} is where the reason is missing. What fact makes that jump work?" if p
         else f"Line {k} is where the reason is missing. What fact makes it work?",
         f"Try line {k} for one small value by hand. What made it true there, and does that work in general?"),
        _repeat_opening(c, f"try line {k} by hand for one small value, then ask why it holds in general."))
    h3 = (f"We found no value where line {k} fails, so the claim may well be true and the gap is in the reason. "
          f"Which in-between step would convince a reader who doubts line {k}?")
    return [h1, h2, h3]


def _generic_hints(c: _Ctx) -> list[str]:
    """Second choice if a template fails the critic: no maths of its own, evidence quoted from the checker."""
    k = c.k
    h3 = (f"{_evidence(c, f' of line {k}')} Does line {k} still hold there?" if c.assign else
          f"Try line {k} with a small value by hand. Does it still hold?")
    return [f"Look again at line {k} and the line before it.",
            f"Which earlier line or rule does line {k} rely on, and does it really apply here?",
            h3]


def _minimal_hints(c: _Ctx, step: StepResult) -> list[str]:
    """Last resort: the counterexample quoted verbatim (always found in the sources)."""
    k = c.k
    h3 = (f"Here is where it fails: {step.counterexample.rstrip('.')}. What goes wrong at that point?"
          if step.counterexample else f"Work line {k} out by hand for one value. What do you find?")
    return [f"Look at line {k}.", f"What does line {k} rely on?", h3]


def template_ladder(step: StepResult, proof: CheckResult, profile: StudentProfile | None = None, *,
                    profile_includes_this_step: bool = True) -> list[str]:
    """The deterministic ladder. Tries the specific template, then a generic one, then a minimal one, and
    returns the first that passes the critic (the minimal one if, against expectation, none does)."""
    c = _context(step, proof, profile, profile_includes_this_step)
    candidates = [_template_hints(c, proof), _generic_hints(c), _minimal_hints(c, step)]
    for hints in candidates:
        if not critique(hints, step, proof):
            return hints
    return candidates[-1]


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
    """The messages for the tutor call. Short on purpose: the model reads and writes at CPU speed.
    A repeat is not mentioned: the code adds the "Pattern spotted" opening itself."""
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
        elif rule in ("fix", "fix_type", "two_values"):
            line = "do not tell the student what to change or what the answer is; only ask questions" + (
                f" (you wrote \"{quoted[0]}\")" if quoted else "")
        elif rule == "lean":
            line = "use plain maths, no code or Lean names"
        elif rule == "question":
            line = "end the evidence hint with a question"
        elif rule == "evidence" and "too early" in p:
            line = "keep the failing case out of the look hint"
        elif rule == "evidence":
            line = "the evidence hint must copy the failing case exactly as given"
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
    except (json.JSONDecodeError, TypeError, ValueError):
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
    mode: str | None = None,  # "model" | "template"; default config.HINTS_MODE (anything else means "model")
    model: str | None = None,  # default config.TEXT_MODEL
    timeout: float = 120,  # per model call, capped by what is left of deadline_s
    deadline_s: float = 150,  # for the whole ladder; once it passes, no new call starts and the template is used
    profile_includes_this_step: bool = True,
    trace: list[dict] | None = None,  # if given, one entry per model attempt is appended (for the run log)
) -> HintLadder:
    """Write the 3-level hint ladder for one failed step.

    Raises ValueError only for a step with nothing to hint at (verified without depends_on, assumption, note,
    unreadable, translation_failed). For any hintable step it always returns a ladder: every failure on the
    model path (unreachable, timeout, bad reply, any exception) falls back to the template.

    `step` need not be one of `proof.steps`: the ladder is built from `step` itself, the lines of `proof` with a
    smaller step number serve as "the lines above", and `step`'s own line and readback are added to what the
    critic accepts as quotable.

    The deadline bounds the model calls themselves; waiting for the shared model slot inside `llm.chat` cannot
    be interrupted from here.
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
        entry: dict = {"attempt": attempt + 1}
        remaining = deadline_s - (time.perf_counter() - start)
        if remaining < 5:
            entry["outcome"] = "deadline"
            if trace is not None:
                trace.append(entry)
            break
        try:
            messages = build_prompt(step, proof, profile, feedback=feedback,
                                    profile_includes_this_step=profile_includes_this_step)
            reply = llm.chat(model or config.TEXT_MODEL, messages, role="tutor", format=_SCHEMA,
                             options={"num_predict": 200, "temperature": 0 if attempt == 0 else 0.6,
                                      "seed": attempt},
                             timeout=min(timeout, remaining))
        except Exception as e:  # noqa: BLE001 - any failure of the model path means: use the template
            entry.update(outcome="model_error", error=f"{type(e).__name__}: {e}"[:200])
            if trace is not None:
                trace.append(entry)
            break
        entry.update(seconds=round(reply.seconds, 2), prompt_tokens=reply.prompt_tokens,
                     output_tokens=reply.output_tokens, cached=reply.cached)
        try:
            hints = parse_reply(reply.text)
            # the critic judges the model's own text; the repeat opening is added after (and not counted)
            problems = critique(hints, step, proof) if hints is not None else ["the reply was not three hints in JSON"]
        except Exception as e:  # noqa: BLE001
            hints, problems = None, [f"the reply could not be checked ({type(e).__name__})"]
        entry.update(hints=hints if hints is not None else reply.text[:300], problems=problems)
        if trace is not None:
            trace.append(entry)
        if not problems:
            if ctx.repeat:
                hints = [f"Pattern spotted: you have made this kind of mistake before "
                         f"({MISTAKE_LABELS[ctx.mistake]}). {hints[0]}"] + hints[1:]
            return HintLadder(hints=hints, source="model", critic_rejections=rejections,
                              seconds=time.perf_counter() - start)
        rejections += 1
        feedback = problems
    return HintLadder(hints=template, source="template", critic_rejections=rejections,
                      seconds=time.perf_counter() - start)
