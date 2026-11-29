"""Checker: ProofSpec -> per-step verdicts. Deterministic code, no model. Spec: docs/backend-plan.md, part 1.

At most three Lean runs per proof:
- pass A: a probe that prints every statement for numeric search, a consistency check of the binders, the goal
  from all steps, every claim (each part of a conjunction) as its own `example` with the binders and every
  earlier usable step as hypotheses, and a consistency check per assumption.
- pass B (only if something failed): goal and dependency checks first, then side conditions (each with a
  vacuity and an "already implied" check), then the relation check.
- pass C (rare): dependency checks past a step that only holds through a problem line, and the goal check
  when the lines it may use are only known then; or a rerun of pass A without statements that did not elaborate.

Evidence only: an example counts as passed when its own `MARGIN:<tactic>` trace is on its line and it has no
error. Silence (Lean stopped at its error limit, crashed or timed out) is "unknown", never "passed".
"""

from __future__ import annotations

import itertools
import os
import re
import time
from dataclasses import dataclass, field

from . import guard, numeric
from .lean_runner import HEADER, run_lean
from .schemas import TACTICS, CheckResult, ProofSpec, Status, StepDetail, StepResult, StepSpec

# ---------------------------------------------------------------- Lean text

OPTIONS = """set_option autoImplicit false
set_option linter.all false
set_option linter.unusedTactic false
set_option linter.unreachableTactic false
set_option linter.unusedSimpArgs false
set_option linter.style.longLine false
set_option pp.numericTypes true
set_option pp.coercions.types true
set_option pp.fieldNotation false
"""

# Side goals for the log entries: positivity, casts of ℕ division, a little nonlinear arithmetic with √2, √3.
# Each cascade entry must close the goal completely; `trace` names the entry (a word from schemas.TACTICS).
MACROS = r"""macro "margin_side" : tactic => `(tactic| first
  | positivity
  | (norm_num; done)
  | (apply Nat.cast_pos.mpr; omega)
  | (exact le_trans Nat.cast_div_le (le_of_eq (by push_cast; ring)))
  | (norm_cast; omega)
  | linarith
  | (rify at *; nlinarith [Real.sq_sqrt (show (0:ℝ) ≤ 2 by norm_num), Real.sqrt_nonneg 2,
      Real.sq_sqrt (show (0:ℝ) ≤ 3 by norm_num), Real.sqrt_nonneg 3]))

macro "margin_core" : tactic => `(tactic| first
  | (norm_num; done; trace "MARGIN:norm_num")
  | (ring1; trace "MARGIN:ring")
  | (omega; trace "MARGIN:omega")
  | (linarith; trace "MARGIN:linarith")
  | (positivity; trace "MARGIN:positivity")
  | (assumption; trace "MARGIN:hypothesis")
  | (apply_assumption <;> omega; done; trace "MARGIN:hypothesis")
  | ((first
      | refine mul_left_cancel₀ (‹_› : (_ : ℝ) ≠ 0) ?_
      | refine mul_left_cancel₀ (‹_› : (_ : ℤ) ≠ 0) ?_
      | refine mul_left_cancel₀ (‹_› : (_ : ℕ) ≠ 0) ?_);
     (try ring_nf); (try ring_nf at *); (first | assumption | linarith); trace "MARGIN:cancel")
  | (field_simp; ring1; trace "MARGIN:field_simp")
  -- ℕ subtraction such as 2 ^ (n - 1): write n = 1 + m (or 2 + m) using a hypothesis, then algebra.
  -- (`rfl` patterns do not survive macro hygiene, hence the explicit subst.)
  | ((first
      | (obtain ⟨_, hsub⟩ := Nat.exists_eq_add_of_le ‹(1 : ℕ) ≤ _›; subst hsub)
      | (obtain ⟨_, hsub⟩ := Nat.exists_eq_add_of_le ‹(2 : ℕ) ≤ _›; subst hsub));
     simp only [Nat.add_sub_cancel_left] at *;
     (first | ring1 | (field_simp; ring1) | linarith); trace "MARGIN:ring")
  | (have : (0:ℝ) < Real.log 2 := Real.log_pos (by norm_num);
     simp (disch := positivity) only [Real.logb, Real.log_mul, Real.log_div, Real.log_sqrt, Real.log_pow];
     field_simp; ring1; trace "MARGIN:log")
  | (gcongr <;> margin_side; done; trace "MARGIN:log")
  -- an inequality between logs of numbers, e.g. 2 ≤ 2 log₂ 3: unfold logb, clear log 2, compare the logs
  | (have : (0:ℝ) < Real.log 2 := Real.log_pos (by norm_num);
     simp only [Real.logb]; field_simp; gcongr <;> margin_side; done; trace "MARGIN:log")
  | ((set_option maxHeartbeats 20000 in nlinarith); trace "MARGIN:nlinarith")
  | (decide; trace "MARGIN:decide")
  -- entries that rewrite with every hypothesis come last: a looping rewrite aborts the whole cascade
  | ((push_cast [*] <;> (first
      | (refine le_trans (add_le_add ‹_› le_rfl) ?_; gcongr <;> margin_side)
      | (refine le_trans ‹_› ?_; gcongr <;> margin_side))); done; trace "MARGIN:log")
  -- the same without conditional rewrites: once a line like 2 ≤ ⌈(n+1)/3⌉ is known, `[*]` would unfold the
  -- recurrence one level further and the earlier line no longer matches
  | ((push_cast (disch := fail) [*] <;> (first
      | (refine le_trans (add_le_add ‹_› le_rfl) ?_; gcongr <;> margin_side)
      | (refine le_trans ‹_› ?_; gcongr <;> margin_side))); done; trace "MARGIN:log")
  | (apply_assumption <;> norm_num [*]; done; trace "MARGIN:hypothesis")
  | (norm_num [*]; done; trace "MARGIN:norm_num")
  | (simp_all; done; trace "MARGIN:simp"))

macro "margin_defn" : tactic => `(tactic| ((try intros); first
  | (assumption; trace "MARGIN:definition")
  | (apply_assumption only [*] <;> omega; done; trace "MARGIN:definition")))

macro "margin_auto" : tactic => `(tactic| ((try intros); (try subst_vars); (try casesm* _ ∧ _); first
  | margin_core
  | (apply And.intro <;> ((repeat' apply And.intro) <;> margin_core))
  | fail "MARGIN:none"))
"""


PREAMBLE = HEADER + OPTIONS + "\n" + MACROS + "\n"
PASS_B_HEARTBEATS = 100000
LEAN_TIMEOUT = 240
# Runs per proof. Normally at most 3 (pass A, B, C). A long proof (more than MAX_EXAMPLES examples) needs a
# second run for pass A, and a statement that does not elaborate costs a partial rerun of pass A (only what it
# touched, also at most two runs); the hard ceiling for any proof is MAX_RUNS.
MAX_RUNS = 6
PASS_A_RUNS = 2
# Lean stops at 100 errors and is silent after that. Every example can produce an error, so a run holds at
# most this many examples (and whatever it does not report counts as unknown, never as passed).
MAX_EXAMPLES = 60
# Which entry to report when a conjunction was closed by several: the most telling one first.
_TACTIC_PRIORITY = ("hypothesis", "cancel", "log", "field_simp", "nlinarith", "linarith", "omega", "ring",
                    "positivity", "simp", "decide", "norm_num")
_TRACE = re.compile(r"MARGIN:(\w+)")

# ---------------------------------------------------------------- building and running Lean files


@dataclass
class _Ex:
    tag: tuple
    hyps: list[tuple[str, str]]
    concl: str
    proof: str
    heartbeats: int | None = None


class _File:
    """A Lean source being built, remembering what each line is for."""

    def __init__(self):
        self.lines = PREAMBLE.split("\n")
        if self.lines and self.lines[-1] == "":
            self.lines.pop()
        self.preamble_end = len(self.lines)
        self.roles: dict[int, tuple] = {}
        self.proof_line: dict[tuple, int] = {}

    def add(self, text: str, role=None):
        self.lines.append(text)
        if role is not None:
            self.roles[len(self.lines)] = role

    def example(self, ex: _Ex, binders: str):
        tag = ex.tag
        if ex.heartbeats:
            self.add(f"set_option maxHeartbeats {ex.heartbeats} in", (tag, "proof"))
        self.add(f"example {binders}".rstrip(), (tag, "binders"))
        for name, text in ex.hyps:
            self.add(f"    ({name} : {text})", (tag, "hyp", name))
        self.add(f"    : {ex.concl}", (tag, "stmt"))
        self.add(f"    := by {ex.proof}", (tag, "proof"))
        self.proof_line[tag] = len(self.lines)

    def source(self) -> str:
        return "\n".join(self.lines) + "\n"


@dataclass
class _Outcome:
    # "pass": its own MARGIN trace is there and no error; "fail": an error on its lines; "unknown": neither
    # (Lean stopped, crashed, timed out, or said nothing). Unknown is never treated as passed.
    state: str = "unknown"
    tactics: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # on the proof line
    stmt_error: str | None = None
    binder_error: str | None = None
    hyp_errors: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state == "pass"

    @property
    def failed(self) -> bool:
        return self.state == "fail"

    @property
    def tactic(self) -> str | None:
        for t in _TACTIC_PRIORITY:
            if t in self.tactics:
                return t
        return None


@dataclass
class _RunInfo:
    timed_out: bool = False
    incomplete: bool = False  # something was not reported (timeout, crash, error limit)
    seconds: float = 0.0


RUN_LOG: list[float] = []  # seconds of each Lean run in this process (for measurements)


def _run(examples: list[_Ex], binders: str, timeout: float = LEAN_TIMEOUT) -> tuple[dict, _RunInfo]:
    """Run the examples in one Lean file. Evidence-based: an example passes only on its own trace."""
    f = _File()
    for ex in examples:
        f.example(ex, binders)
    src = f.source()
    dump = os.environ.get("MARGIN_CHECKER_DUMP")
    if dump:
        with open(os.path.join(dump, f"pass_{len(RUN_LOG)}.lean"), "w", encoding="utf-8") as fh:
            fh.write(src)
    run = run_lean(src, timeout=timeout)
    RUN_LOG.append(run.seconds)
    info = _RunInfo(timed_out=run.timed_out, seconds=run.seconds)
    out = {ex.tag: _Outcome() for ex in examples}
    errs: dict[tuple, bool] = {}
    # Where reporting stopped being trustworthy: Lean's error limit, a crash, a broken preamble.
    cut = None
    preamble_broken = False
    for msg in run.messages:
        if "maximum number of errors" in msg.text:
            last = max((m.line for m in run.messages), default=msg.line)
            cut = min(cut if cut is not None else last, msg.line, last)
        if msg.severity == "error" and msg.line <= f.preamble_end:
            preamble_broken = True
    if run.exit_code < 0 and not run.timed_out:
        last = max((m.line for m in run.messages), default=0)
        cut = last if cut is None else min(cut, last)
    for msg in run.messages:
        role = f.roles.get(msg.line)
        if role is None:
            continue
        o = out[role[0]]
        if msg.severity == "information":
            o.tactics += _TRACE.findall(msg.text)
        elif msg.severity == "error":
            kind = role[1]
            errs[role[0]] = errs.get(role[0], False) or kind != "hyp"
            if kind == "proof":
                o.errors.append(msg.text)
            elif kind == "stmt":
                o.stmt_error = o.stmt_error or msg.text
            elif kind == "binders":
                o.binder_error = o.binder_error or msg.text
            elif kind == "hyp":
                o.hyp_errors.setdefault(role[2], msg.text)
    for ex in examples:
        o = out[ex.tag]
        if run.timed_out or preamble_broken or (cut is not None and f.proof_line[ex.tag] >= cut):
            o.state = "unknown"
        elif errs.get(ex.tag):
            o.state = "fail"
        elif o.tactics:
            o.state = "pass"
        else:
            o.state = "unknown"
        if o.state == "unknown":
            info.incomplete = True
    return out, info


class _Runs:
    """Lean runs for one proof, within the budget."""

    def __init__(self, binders: str):
        self.binders = binders
        self.count = 0
        self.timed_out = False

    @property
    def left(self) -> int:
        return 0 if self.timed_out else MAX_RUNS - self.count

    def run(self, examples: list[_Ex], max_runs: int = 1) -> tuple[dict, _RunInfo]:
        """Run the examples in chunks of at most MAX_EXAMPLES, using at most `max_runs` runs; whatever does not
        fit is left unknown (never passed)."""
        out: dict = {}
        info = _RunInfo()
        used = 0
        for i in range(0, len(examples), MAX_EXAMPLES):
            if self.left <= 0 or used >= max_runs:
                for ex in examples[i:]:
                    out[ex.tag] = _Outcome()
                info.incomplete = True
                break
            o, inf = _run(examples[i:i + MAX_EXAMPLES], self.binders)
            self.count += 1
            used += 1
            out.update(o)
            info.seconds += inf.seconds
            info.incomplete |= inf.incomplete
            if inf.timed_out:
                info.timed_out = self.timed_out = True
        return out, info


class LeanUnavailable(RuntimeError):
    """Lean (or our tactic macros) does not work on this machine: checks would all come out unchecked."""


def warm_up() -> float:
    """Run a trivial check once (about 25 s when cold), so the first real check does not pay for it, and
    to prove Lean works. Call at server start-up.

    Returns the seconds taken. Raises LeanUnavailable unless the run was clean: no timeout, exit code 0, no
    error, and the cascade's own trace came back (so mathlib loaded and our macros compiled)."""
    run = run_lean(PREAMBLE + "example : (1 : ℕ) + 1 = 2 := by margin_auto\n", timeout=LEAN_TIMEOUT)
    traced = any(m.severity == "information" and "MARGIN:" in m.text for m in run.messages)
    if run.timed_out or run.exit_code != 0 or run.errors or not traced:
        why = "timed out" if run.timed_out else (
            run.errors[0].text if run.errors else (run.raw or f"exit code {run.exit_code}, no result"))
        raise LeanUnavailable(f"Lean warm-up failed: {why[:500]}")
    return run.seconds


# ---------------------------------------------------------------- guard


def _binders_problem(spec: ProofSpec) -> str | None:
    return guard.validate_binders(spec.binders)


def validate_spec(spec: ProofSpec) -> dict[int, str]:
    """Problems found by the guard, as {step: reason}. Key 0 = the binders or the goal. Empty = all fine."""
    problems: dict[int, str] = {}
    try:
        b = _binders_problem(spec)
        if b:
            problems[0] = f"binders: {b}"
        if spec.goal is not None:
            g = guard.validate_lean_prop(spec.goal)
            if g:
                problems[0] = (problems[0] + "; " if 0 in problems else "") + f"goal: {g}"
        for s in spec.steps:
            if s.kind in ("claim", "assumption") and s.lean is not None:
                p = guard.validate_lean_prop(s.lean)
                if p:
                    problems[s.step] = p
    except Exception as e:  # never crash on odd input
        problems[0] = f"could not check: {type(e).__name__}"
    return problems


# ---------------------------------------------------------------- reasons

_VERIFIED_REASON = {
    "norm_num": "Arithmetic.",
    "ring": "Algebra: both sides expand to the same thing.",
    "omega": "Integer arithmetic.",
    "linarith": "Follows from the lines above by combining inequalities.",
    "nlinarith": "Follows from the lines above by combining inequalities.",
    "hypothesis": "Uses an earlier line, and its conditions hold.",
    "log": "Log rules.",
    "cancel": "Cancels a factor that is not zero.",
    "field_simp": "Algebra with fractions: both sides simplify to the same thing.",
    "positivity": "Every part of it is positive.",
    "simp": "Follows from the lines above by simplifying.",
    "decide": "Checked directly.",
}


def _lines_text(steps: list[int]) -> str:
    if len(steps) == 1:
        return f"line {steps[0]}, which has"
    return "lines " + ", ".join(str(s) for s in steps[:-1]) + f" and {steps[-1]}, which have"


def reason_for(
    status: Status,
    *,
    tactic: str | None = None,
    depends_on: list[int] | None = None,
    passes_with: str | None = None,
    counterexample: str | None = None,
    inconsistent: bool = False,
    relation: str | None = None,
    definition: bool = False,
) -> str:
    """The student-facing `reason` text for a step. One place, so the checker and a TA override agree.
    `definition`: a `hypothesis` step closed by one of the question's own facts (e.g. the definition of T),
    not by an earlier line of the student's."""
    if status == "verified":
        if depends_on:
            return f"A valid step, but it rests on {_lines_text(sorted(depends_on))} a problem."
        if definition and tactic == "hypothesis":
            return "Uses the definition, and its conditions hold."
        return _VERIFIED_REASON.get(tactic or "", "Follows from the lines above.")
    if status == "false":
        if inconsistent:
            return "This assumption cannot hold: it contradicts the lines above."
        # No relation sentence here, even when Lean confirmed the line with ≤ or ≥ in place of =: on a line with
        # a counterexample the mistake is usually something else (a dropped term), and the hint would steer the
        # student towards the wrong edit. The TA sees it in detail.lean_message.
        if counterexample:
            return f"This does not hold: {counterexample}."
        return "This does not hold."
    if status == "missing_condition":
        text = f"This only holds when {_pretty_condition(passes_with)}." if passes_with else \
            "This only holds under an extra condition."
        if counterexample:
            text += f" For example it fails at {counterexample}."
        return text
    if status == "not_justified":
        if inconsistent:
            return ("We could not check this line: the facts given in the question contradict each other, "
                    "so anything would follow from them.")
        text = "We could not confirm this follows from the lines above. Add a step explaining why."
        if relation:
            text += f" We could only confirm it with {relation} in place of =."
        return text
    if status == "assumption":
        return "This is your assumption. It is taken as given."
    if status == "note":
        return "No claim to check on this line."
    if status == "unreadable":
        return "This line could not be read."
    if status == "translation_failed":
        return ("We could not turn this line into something we can check. That is our limitation, "
                "not a mistake of yours.")
    return "No verdict for this line."


def _pretty_condition(passes_with: str | None) -> str:
    if not passes_with:
        return ""
    return passes_with.replace(">=", "≥").replace("!=", "≠")


# ---------------------------------------------------------------- side conditions

_LOWER = [  # (pattern, var group, bound group, strict)
    (re.compile(r"\(\s*\w+\s*:\s*(\d+)\s*≤\s*(\w+)\s*\)"), 2, 1, False),
    (re.compile(r"\(\s*\w+\s*:\s*(\w+)\s*≥\s*(\d+)\s*\)"), 1, 2, False),
    (re.compile(r"\(\s*\w+\s*:\s*(\d+)\s*<\s*(\w+)\s*\)"), 2, 1, True),
    (re.compile(r"\(\s*\w+\s*:\s*(\w+)\s*>\s*(\d+)\s*\)"), 1, 2, True),
]


def _given_min(spec: ProofSpec, name: str, vtype: str) -> tuple[int | None, bool, bool]:
    """What the binders already give for a variable: (lower bound, bound is strict, known non-zero)."""
    lo, strict = None, False
    for v in spec.variables:
        if v.name == name and v.min is not None:
            lo = v.min
    for pat, gv, gb, is_strict in _LOWER:
        for m in pat.finditer(spec.binders):
            if m.group(gv) != name:
                continue
            bound = int(m.group(gb))
            if is_strict and vtype in ("nat", "int"):
                bound, is_strict = bound + 1, False
            if lo is None or bound > lo or (bound == lo and is_strict):
                lo, strict = bound, is_strict
    nonzero = bool(re.search(rf"\(\s*\w+\s*:\s*{re.escape(name)}\s*≠\s*0\s*\)", spec.binders))
    return lo, strict, nonzero


def _candidates(spec: ProofSpec, var: numeric.Var) -> list[tuple[str, str, str]]:
    """(lean condition, passes_with text, text for numeric) in the fixed order, minus what is already given."""
    lo, strict, nonzero = _given_min(spec, var.name, var.type)
    out = []
    for op, c in (("≠", 0), ("≥", 1), (">", 0), ("≥", 2), ("≥", 3)):
        if var.type == "nat" and (op, c) in (("≠", 0), (">", 0)):
            continue  # same as v ≥ 1 on ℕ
        if lo is not None:
            if op == "≥" and c <= lo:
                continue
            if op == ">" and (c < lo or (c == lo and strict)):
                continue
            if op == "≠" and (lo > 0 or (lo == 0 and strict)):
                continue
        if nonzero and op == "≠":
            continue
        grammar = {"≠": "!=", "≥": ">=", ">": ">"}[op]
        out.append((f"{var.name} {op} {c}", f"{var.name} {grammar} {c}", f"{var.name} {op} {c}"))
    return out


def _split_eq(text: str) -> tuple[str, str] | None:
    """`lhs = rhs` at the top level (exactly one `=`, no connectives), else None."""
    depth = 0
    hits = []
    for i, ch in enumerate(text):
        if ch in "([{⌈⌊|":
            if ch == "|":
                continue
            depth += 1
        elif ch in ")]}⌉⌋":
            depth -= 1
        elif depth == 0:
            if ch in "∧∨↔→∀∃¬,<>≤≥≠":
                return None
            if ch == "=" and text[i - 1:i] not in (":", "=", "!", "<", ">") and text[i + 1:i + 2] != "=":
                hits.append(i)
    if len(hits) != 1:
        return None
    i = hits[0]
    return text[:i].strip(), text[i + 1:].strip()



# ---------------------------------------------------------------- text helpers

_NUMERAL = re.compile(r"^\(?\s*-?\d+(\.\d+)?\s*(:\s*[ℕℤℝℚ]\s*)?\)?$")
_IDENT = re.compile(r"[A-Za-z_α-ωΑ-Ωϕ][\w'₀-₉]*")
_INT = re.compile(r"(?<![\w.])\d+(?![\w.])")


def _top_split(text: str, sep: str) -> list[str]:
    parts, depth, cur = [], 0, ""
    for ch in text:
        if ch in "([{⌈⌊":
            depth += 1
        elif ch in ")]}⌉⌋":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def _has_top(text: str, chars: str) -> bool:
    depth = 0
    for ch in text:
        if ch in "([{⌈⌊":
            depth += 1
        elif ch in ")]}⌉⌋":
            depth -= 1
        elif depth == 0 and ch in chars:
            return True
    return False


def _conj_parts(text: str) -> list[str]:
    """`A ∧ B ∧ C` at the top level as [A, B, C]; anything else as [text]."""
    t = text.strip()
    if t.startswith(("∀", "∃", "¬")) or _has_top(t, "→↔∨"):
        return [text]
    parts = [p.strip() for p in _top_split(t, "∧")]
    return parts if len(parts) > 1 and all(parts) else [text]


def _premises(text: str) -> list[str]:
    """The premises of a top-level implication `P → Q → R` (here [P, Q]); [] if it is not one."""
    t = text.strip()
    if t.startswith(("∀", "∃")) or not _has_top(t, "→"):
        return []
    parts = [p.strip() for p in _top_split(t, "→")]
    return parts[:-1] if all(parts) else []


def _idents(text: str) -> set[str]:
    return set(_IDENT.findall(text or ""))


def _orient(text: str) -> str:
    """As a hypothesis, `2 = 2 * Real.logb 2 2` makes every `simp [*]` rewrite 2 forever. Turn equations with a
    bare numeral on the left round (same meaning) in the hypotheses we hand to the cascade. Never used for
    anything shown to the student: the probe and all wording use the line as written."""
    if text.lstrip().startswith(("∀", "∃")):
        return text
    parts = _top_split(text, "∧")
    changed = False
    for i, part in enumerate(parts):
        split = _split_eq(part)
        if split and _NUMERAL.match(split[0]) and not _NUMERAL.match(split[1]):
            parts[i] = f" {split[1]} = {split[0]} "
            changed = True
    return "∧".join(parts).strip() if changed else text


def _binder_groups(binders: str) -> list[tuple[list[str], str]]:
    """[(names, type)] for each top-level `(names : type)` group."""
    out, depth, start = [], 0, None
    for i, ch in enumerate(binders):
        if ch in "([{⌈⌊":
            if depth == 0:
                start = i
            depth += 1
        elif ch in ")]}⌉⌋":
            depth -= 1
            if depth == 0 and start is not None and binders[start] in "({":
                inner = binders[start + 1:i]
                names, sep, typ = inner.partition(":")
                if sep:
                    out.append((names.split(), typ.strip()))
    return out


def _witnesses(binders: str, extra_text: str = "") -> list[str]:
    """Values to instantiate a ∀-hypothesis at when looking for a contradiction: small numbers, the numbers
    the question itself uses (bounds, function facts), and its variables."""
    out: list[str] = []
    for v in ["0", "1", "2", "3"] + _INT.findall(binders) + _INT.findall(extra_text):
        if v not in out:
            out.append(v)
    for names, typ in _binder_groups(binders):
        if typ in ("ℕ", "ℤ", "ℝ"):
            for n in names:
                if n not in out:
                    out.append(n)
    return out[:12]


_PLAIN_TYPE = re.compile(r"^(?:(?:ℕ|ℤ|ℝ|ℚ|Prop|Type)\s*(?:→\s*)?)+$")


def _fact_names(binders: str) -> list[str]:
    """Names of the binders that are facts without a ∀ (e.g. hT1 : T 1 = 1, hn : 2 ≤ n)."""
    return [n for names, typ in _binder_groups(binders)
            if not _PLAIN_TYPE.match(typ) and not typ.startswith("∀") for n in names]


def _contradiction_tactic(names: list[str], witnesses: list[str], facts: list[str]) -> str:
    """Derive False: instantiate each ∀-hypothesis at the witnesses and simplify with the plain facts (not
    with `[*]`: a recurrence used as a rewrite rule can loop and abort the whole attempt), then plain
    arithmetic. Traced, so only a real proof counts."""
    simp = f"norm_num [{', '.join(facts)}] at margin_w" if facts else "norm_num at margin_w"
    alts = [f"(have margin_w := {h} {w}; {simp}; (first | done | omega | linarith))"
            for h in names for w in witnesses]
    alts += ["(linarith; done)", "(omega; done)", "(simp_all; done)"]
    return "((first | " + " | ".join(alts) + '); trace "MARGIN:contradiction")'


def _claim_tactic(step_names: list[str]) -> str:
    """First try to close the claim from the question's own facts alone (the student's lines cleared): if
    that works, the reason can say it uses the definition. Then the full cascade."""
    clear = f"clear {' '.join(reversed(step_names))}; " if step_names else ""
    return f"first | ({clear}margin_defn) | margin_auto"


def _variables(spec: ProofSpec, var_types: dict[str, str]) -> list[numeric.Var]:
    out = []
    seen = set()
    for v in spec.variables:
        out.append(numeric.Var(v.name, v.type, v.min))
        seen.add(v.name)
    for name, t in var_types.items():
        if name not in seen:
            lo, strict, _ = _given_min(spec, name, t)
            out.append(numeric.Var(name, t, lo if lo is not None and not strict else None))
    return out


# ---------------------------------------------------------------- main


def check_proof(spec: ProofSpec) -> CheckResult:
    """Check every step with Lean, assuming the earlier steps hold. One StepResult per StepSpec, in order.
    Leaves `hints` empty."""
    t0 = time.perf_counter()
    try:
        return _Check(spec, t0).run()
    except Exception as e:  # a checker bug must never take the session down: report, don't crash
        steps = []
        for s in spec.steps:
            status = {"note": "note", "unreadable": "unreadable", "assumption": "assumption"}.get(s.kind,
                                                                                                "not_justified")
            r = StepResult(step=s.step, student_line=s.student_line, readback=s.readback, status=status,
                           reason=reason_for(status))
            r.detail.lean = s.lean
            r.detail.lean_message = f"checker error: {type(e).__name__}: {e}"
            steps.append(r)
        return CheckResult(steps=steps, seconds=time.perf_counter() - t0)


class _Check:
    """One proof. Steps are numbered internally by position (1..N), so odd step numbers cannot collide."""

    def __init__(self, spec: ProofSpec, t0: float):
        self.spec = spec
        self.t0 = t0
        self.ids = list(range(1, len(spec.steps) + 1))
        self.sp = {i: spec.steps[i - 1] for i in self.ids}
        self.status: dict[int, Status] = {}
        self.detail = {i: StepDetail(lean=self.sp[i].lean) for i in self.ids}
        self.passes_with: dict[int, str] = {}
        self.counterexample: dict[int, str] = {}
        self.relation: dict[int, str] = {}
        self.depends: dict[int, list[int]] = {}
        self.binders_inconsistent = False
        self.goal_unchecked = False
        self.runs = _Runs(spec.binders)
        self.usable: dict[int, str] = {}
        self.by_definition: dict[int, bool] = {}  # closed by applying one of the question's own facts
        self.binder_facts = any(not _PLAIN_TYPE.match(t) for _, t in _binder_groups(spec.binders))

    # -------------------------------------------- helpers
    def hyps(self, before: int | None, exclude=(), oriented=True) -> list[tuple[str, str]]:
        return [(f"step{j}", _orient(self.usable[j]) if oriented else self.usable[j]) for j in self.ids
                if j in self.usable and (before is None or j < before) and j not in exclude]

    def claims(self):
        return [i for i in self.ids if i in self.usable and self.sp[i].kind == "claim"]

    def assumptions(self):
        return [i for i in self.ids if i in self.usable and self.sp[i].kind == "assumption"]

    # -------------------------------------------- run
    def run(self) -> CheckResult:
        spec = self.spec
        binders_bad = _binders_problem(spec) is not None
        goal_ok = spec.goal is not None and not binders_bad and guard.validate_lean_prop(spec.goal) is None
        for i in self.ids:
            s = self.sp[i]
            if s.kind == "note":
                self.status[i] = "note"
            elif s.kind == "unreadable":
                self.status[i] = "unreadable"
            else:
                problem = guard.validate_lean_prop(s.lean) if s.lean is not None else None
                if s.lean is None or binders_bad or problem:
                    self.status[i] = "translation_failed"
                    if problem or binders_bad:
                        self.detail[i].lean_message = f"guard: {problem or _binders_problem(spec)}"
                else:
                    self.usable[i] = s.lean
        if not self.usable and not goal_ok:
            return self.finish(None, [])

        # ---------------- pass A
        out_a, info_a, goal_ok = self.pass_a(goal_ok)
        if out_a is None:  # binders do not elaborate
            return self.finish(None, [])
        if info_a.timed_out:
            for i in self.claims():
                self.status[i] = "not_justified"
                self.detail[i].lean_message = "Lean timed out"
            for i in self.assumptions():
                self.status[i] = "assumption"
            return self.finish(None, [])
        bc = out_a.get(("BC",))
        if bc is not None and bc.ok:
            self.binders_inconsistent = True
            for i in self.claims():
                self.status[i] = "not_justified"
                self.detail[i].lean_message = "the question's own assumptions (binders) contradict each other"
            for i in self.assumptions():
                self.status[i] = "assumption"
            return self.finish(False if goal_ok else None, [])

        passed, failed, unknown = [], [], []
        failing_parts: dict[int, list[str]] = {}
        for i in self.claims():
            parts = _conj_parts(self.usable[i])
            outs = [out_a.get(("A", i, j), _Outcome()) for j in range(len(parts))]
            if all(o.ok for o in outs):
                passed.append(i)
                tacs = [t for o in outs for t in o.tactics]
                # "uses the definition" only if the question has a fact to use (not for plain arithmetic)
                self.by_definition[i] = ("definition" in tacs and "hypothesis" not in tacs
                                         and self.binder_facts)
                self.detail[i].tactic = _Outcome(tactics=["hypothesis" if t == "definition" else t
                                                          for t in tacs]).tactic
            elif any(o.failed for o in outs):
                failed.append(i)
                bad = [j for j, o in enumerate(outs) if not o.ok]
                failing_parts[i] = [parts[j] for j in bad]
                msg = "\n".join(e for j in bad for e in outs[j].errors)[:4000]
                if len(parts) > 1:
                    which = ", ".join(str(j + 1) for j in bad)
                    msg = f"part {which} of {len(parts)} fails: " + " ∧ ".join(failing_parts[i]) + "\n" + msg
                self.detail[i].lean_message = msg or None
            else:
                unknown.append(i)
                self.detail[i].lean_message = "Lean did not report on this line"
        for i in self.assumptions():
            self.status[i] = "assumption"
            c = out_a.get(("C", i))
            if c is not None and c.ok:
                self.status[i] = "false"
                self.detail[i].inconsistent = True
        inconsistent = [i for i in self.assumptions() if self.detail[i].inconsistent]
        for i in unknown:
            self.status[i] = "not_justified"
        problem = set(failed) | set(unknown) | set(inconsistent)
        self.num = _Numeric(spec, out_a.get(("P",), _Outcome()), self.usable)

        # ---------------- pass B
        out_b: dict = {}
        cands: dict[int, list] = {}
        dep_sets: dict[int, list[frozenset]] = {}
        g1 = {}
        if problem and self.runs.left > 0:
            exs: list[_Ex] = []
            hb = PASS_B_HEARTBEATS
            if goal_ok:
                first = min(problem)
                g1["a"] = frozenset(problem)
                g1["b"] = frozenset(problem | {i for i in passed if i > first})
                for key, excl in g1.items():
                    exs.append(_Ex(("G1", key), self.hyps(None, excl), spec.goal, "margin_auto", hb))
            for i in passed:
                before = sorted(p for p in problem if p < i)
                if not before:
                    continue
                # remove them all; remove each alone (is it necessary?); keep each alone (is it enough?)
                sets = [frozenset(before)]
                if len(before) > 1:
                    sets += [frozenset([p]) for p in before]
                if len(before) > 2:
                    sets += [frozenset(before) - {p} for p in before]
                dep_sets[i] = sets
                for rem in sets:
                    exs.append(_Ex(("D", i, rem), self.hyps(i, rem), self.usable[i], "margin_auto", hb))
            side: dict[int, list[_Ex]] = {}
            rel_exs: list[_Ex] = []
            for i in failed:
                eff = " ∧ ".join(f"({p})" for p in failing_parts[i]) if len(failing_parts[i]) > 1 \
                    else failing_parts[i][0]
                mentioned = _idents(eff)
                cands[i] = [c for v in self.num.variables if v.name in mentioned for c in _candidates(spec, v)]
                h = self.hyps(i, problem)
                prem = [(f"margin_p{n}", p) for n, p in enumerate(_premises(eff))]
                side[i] = []
                for cond, _, _ in cands[i]:
                    side[i] += [
                        _Ex(("S", i, cond), [("margin_cond", cond)] + h, eff, "margin_auto", hb),
                        # vacuous: the condition contradicts the lines above or the line's own premise
                        _Ex(("V", i, cond), [("margin_cond", cond)] + h + prem, "False", "margin_auto", hb),
                        # implied: the lines above already give the condition
                        _Ex(("I", i, cond), h, cond, "margin_auto", hb),
                    ]
                split = _split_eq(eff)
                if split:
                    lhs, rhs = split
                    for op in ("≤", "≥"):
                        rel_exs.append(_Ex(("R", i, op), h, f"{lhs} {op} {rhs}", "margin_auto", hb))
            # one candidate of every failed step before the second candidate of any, so the cap is fair
            for r in range(0, max((len(v) for v in side.values()), default=0), 3):
                for i in failed:
                    exs += side[i][r:r + 3]
            exs += rel_exs
            if exs:
                out_b, _ = self.runs.run(exs[:MAX_EXAMPLES])

        def st(tag) -> str:
            o = out_b.get(tag)
            return o.state if o is not None else "unknown"

        # verified steps and what they rest on
        for i in passed:
            self.status[i] = "verified"
            before = sorted(p for p in problem if p < i)
            if not before:
                continue
            if i not in dep_sets:
                # The check that it stands without the problem lines never ran (no run left, cut, timeout):
                # it may rest on them, so it is not plainly verified.
                self.depends[i] = before
                continue
            sets = dep_sets[i]
            if st(("D", i, sets[0])) == "pass":
                continue
            before = sorted(sets[0])
            if st(("D", i, sets[0])) == "unknown" or len(before) == 1:
                self.depends[i] = before
                continue
            necessary = [p for p in before if st(("D", i, frozenset([p]))) == "fail"]
            if necessary:
                self.depends[i] = necessary
                continue
            enough = [p for p in before if len(before) > 2 and st(("D", i, frozenset(before) - {p})) == "pass"]
            self.depends[i] = enough or before

        # failed steps: side conditions, then numbers
        for i in failed:
            hit = None
            for cond, grammar, pp in cands.get(i, []):
                if st(("S", i, cond)) == "pass" and st(("V", i, cond)) == "fail":
                    hit = (cond, grammar, pp)
                    break
            rel = next((op for op in ("≤", "≥") if st(("R", i, op)) == "pass"), None)
            if hit and st(("I", i, hit[0])) == "pass":
                # the condition already follows from the lines above, so the step does too
                self.status[i] = "verified"
                self.detail[i].tactic = out_b[("S", i, hit[0])].tactic
                continue
            if hit:
                # The condition is "the missing condition" only if the line fails wherever it is broken: if
                # the line also holds somewhere the condition fails, the line is simply false there.
                breaks = self.num.check(i, self.status, problem, avoid=hit[2])
                holds = self.num.check(i, self.status, problem, avoid=hit[2], negate=True)
                if holds.found and breaks.found:
                    self.status[i] = "false"
                    self.counterexample[i] = breaks.found.text
                elif holds.found or (breaks.skipped is None and breaks.evaluated == 0 and not breaks.found):
                    # holds where the condition fails but no failure seen, or the lines above already rule out
                    # every value that breaks it: Lean could not confirm the step, nothing shows it wrong
                    self.status[i] = "not_justified"
                else:
                    self.status[i] = "missing_condition"
                    self.passes_with[i] = hit[1]
                    self.detail[i].tactic = out_b[("S", i, hit[0])].tactic
                    if breaks.found:
                        self.counterexample[i] = breaks.found.text
                continue
            res = self.num.check(i, self.status, problem)
            if rel:
                self.relation[i] = rel
            if res.found:
                self.counterexample[i] = res.found.text
                self.status[i] = "false"
            else:
                self.status[i] = "not_justified"

        # ---------------- second order, and Lean is the authority
        # A step resting on a problem line is itself a problem for later lines unless the numbers confirm it.
        shaky = set()
        for i in sorted(self.depends):
            res = self.num.check(i, self.status, problem)
            if res.found or res.evaluated == 0:
                shaky.add(i)
        # ...and so is any line resting on a false or unjustified line, directly or through other lines (a
        # line resting only on a missing-condition line is fine: that condition is reported)
        shaky |= {i for i in self.excluded() if i in self.depends}
        recheck = {}
        for i in passed:
            before = {q for q in shaky if q < i}
            if before and self.status.get(i) == "verified" and not self.depends.get(i):
                recheck[i] = frozenset(before | {p for p in problem if p < i})

        def authority(steps) -> bool:
            """Lean is the authority, but if the numbers refute a step Lean proved plainly, it is not plain."""
            changed = False
            for i in steps:
                if self.status.get(i) == "verified" and not self.depends.get(i):
                    res = self.num.check(i, self.status, problem | shaky)
                    if res.found:
                        self.status[i] = "not_justified"
                        self.detail[i].lean_message = f"numeric check disagrees with Lean: {res.found.text}"
                        changed = True
            return changed

        authority([i for i in passed if i not in recheck])

        # ---------------- reaches the claim (runs pass C when needed)
        reaches = None
        if goal_ok:
            reaches = self.reaches(out_a, out_b, g1, recheck, shaky)
        elif recheck and self.runs.left > 0:
            self.pass_c(recheck, shaky, [])
        elif recheck:
            for i in recheck:  # no run left to show it does not need them: say it may rest on them
                self.depends[i] = sorted(q for q in shaky if q < i)
        if authority(list(recheck)) and reaches:
            reaches = None  # a line the goal used turned out unconfirmed after the goal check
        proved_under = []
        for i in self.ids:
            pw = self.passes_with.get(i)
            if self.status.get(i) == "missing_condition" and pw and pw not in proved_under:
                proved_under.append(pw)
        return self.finish(reaches, proved_under)

    def pass_a_examples(self, goal_ok: bool) -> list[_Ex]:
        spec = self.spec
        exs: list[_Ex] = []
        probe_hyps = self.hyps(None, oriented=False) + ([("margin_goal", spec.goal)] if goal_ok else [])
        exs.append(_Ex(("P",), probe_hyps, "False", 'fail "MARGIN:probe"'))
        forall_binders = [n for names, typ in _binder_groups(spec.binders) if typ.startswith("∀") for n in names]
        if spec.binders.strip():
            exs.append(_Ex(("BC",), [], "False", _contradiction_tactic(
                forall_binders, _witnesses(spec.binders), _fact_names(spec.binders))))
        if goal_ok:
            exs.append(_Ex(("G0",), self.hyps(None), spec.goal, "margin_auto"))
        for i in self.claims():
            h = self.hyps(i)
            for j, part in enumerate(_conj_parts(self.usable[i])):
                exs.append(_Ex(("A", i, j), h, part, _claim_tactic([n for n, _ in h])))
        assumptions = self.assumptions()
        for i in assumptions:
            earlier = [(f"step{j}", self.usable[j]) for j in assumptions if j < i]
            facts = _fact_names(spec.binders) + [n for n, t in earlier if not t.lstrip().startswith("∀")]
            exs.append(_Ex(("C", i), earlier + [(f"step{i}", self.usable[i])], "False", _contradiction_tactic(
                [f"step{i}"], _witnesses(spec.binders, self.usable[i]), facts)))
        return exs

    def pass_a(self, goal_ok: bool):
        out, info = self.runs.run(self.pass_a_examples(goal_ok), PASS_A_RUNS)
        if info.timed_out:
            return out, info, goal_ok
        probe = out.get(("P",), _Outcome())
        if probe.binder_error:
            for i in list(self.usable):
                self.status[i] = "translation_failed"
                self.detail[i].lean_message = probe.binder_error
            return None, info, goal_ok
        bad = {int(n[4:]) for n in probe.hyp_errors if n.startswith("step") and n[4:].isdigit()}
        for (tag, o) in out.items():
            if tag[0] == "A" and o.stmt_error:
                bad.add(tag[1])
        if "margin_goal" in probe.hyp_errors:
            goal_ok = False
        bad &= set(self.usable)
        if not bad:
            return out, info, goal_ok
        first = self.pass_a_examples(goal_ok)
        old_hyps = {ex.tag: {n for n, _ in ex.hyps} for ex in first}
        for i in bad:  # these lines are not checked (our limitation); the rest is re-run without them
            self.status[i] = "translation_failed"
            o = next((o for t, o in out.items() if t[0] == "A" and t[1] == i and o.stmt_error), None)
            self.detail[i].lean_message = (o.stmt_error if o else probe.hyp_errors.get(f"step{i}")) \
                or "did not elaborate"
            self.usable.pop(i, None)
        bad_names = {f"step{i}" for i in bad}
        # Re-run only what the bad statements touched (or what Lean did not report); keep the rest.
        again = [ex for ex in self.pass_a_examples(goal_ok)
                 if ex.tag not in out or out[ex.tag].state == "unknown" or old_hyps.get(ex.tag, set()) & bad_names]
        kept = {t: o for t, o in out.items() if not (t[0] == "A" and t[1] in bad)}
        if again and self.runs.left > 0:
            out2, info2 = self.runs.run(again, PASS_A_RUNS)
            kept.update(out2)
            info.timed_out |= info2.timed_out
            info.incomplete |= info2.incomplete
        else:
            for ex in again:
                kept[ex.tag] = _Outcome()
        return kept, info, goal_ok

    def excluded(self) -> set[int]:
        """Lines the goal may not be built on: false or unjustified ones, and anything resting on them."""
        e = {i for i in self.usable if self.status.get(i) in ("false", "not_justified")}
        changed = True
        while changed:
            changed = False
            for i, deps in self.depends.items():
                if i not in e and set(deps) & e:
                    e.add(i)
                    changed = True
        return e

    def reaches(self, out_a, out_b, g1, recheck, shaky):
        g0 = out_a.get(("G0",), _Outcome())
        if g0.state == "fail":
            return False  # not even with every line taken as given
        if g0.state == "unknown":
            if recheck and self.runs.left > 0:
                self.pass_c(recheck, shaky, [])
            return None
        if not recheck:
            e = self.excluded()
            if not e:
                return True
            for key, excl in g1.items():
                o = out_b.get(("G1", key))
                if o is None:
                    continue
                if o.ok and e <= excl:
                    return True
                if o.failed and e == excl:
                    return False
        if self.runs.left <= 0:
            return None
        # The lines the goal may use depend on pass C's re-checks, which run in the same file: prepare the goal
        # check for every possible outcome (all subsets when there are at most 3 re-checks, else the extremes).
        e_min = self.excluded()
        keys = sorted(recheck)
        subsets = [frozenset(c) for n in range(len(keys) + 1) for c in itertools.combinations(keys, n)] \
            if len(keys) <= 3 else [frozenset(), frozenset(keys)]
        variants = []
        saved = dict(self.depends)
        for sub in subsets:
            self.depends = dict(saved)
            for i in sub:
                self.depends[i] = sorted(q for q in shaky if q < i)
            v = self.excluded()
            if v not in variants:
                variants.append(v)
        self.depends = saved
        e_max = variants[-1]
        out_c = self.pass_c(recheck, shaky, variants)
        if out_c is None:
            return None
        e = self.excluded()
        res = {frozenset(v): out_c.get(("G2", frozenset(v)), _Outcome()).state for v in variants}
        if frozenset(e) in res:
            s = res[frozenset(e)]
            return None if s == "unknown" else s == "pass"
        if res.get(frozenset(e_max)) == "pass":
            return True
        if res.get(frozenset(e_min)) == "fail":
            return False
        return None

    def pass_c(self, recheck, shaky, goal_variants):
        """Re-check lines past a line that only holds through a problem. Each is checked without the shaky
        lines (a) and also without every earlier re-checked line (b), because a re-check can itself turn up a
        new problem line in the same run; the results are then read in order."""
        if self.runs.left <= 0:
            for i in recheck:
                self.depends[i] = sorted(q for q in shaky if q < i)
            return None
        hb = PASS_B_HEARTBEATS
        exs = []
        for i, rem in recheck.items():
            exs.append(_Ex(("D2", i, "a"), self.hyps(i, rem), self.usable[i], "margin_auto", hb))
            wider = rem | {j for j in recheck if j < i}
            if wider != rem:
                exs.append(_Ex(("D2", i, "b"), self.hyps(i, wider), self.usable[i], "margin_auto", hb))
        exs += [_Ex(("G2", frozenset(v)), self.hyps(None, v), self.spec.goal, "margin_auto", hb)
                for v in goal_variants]
        out_c, _ = self.runs.run(exs[:MAX_EXAMPLES])
        found_new: list[int] = []  # re-checked lines that turned out to rest on something
        for i in sorted(recheck):
            a = out_c.get(("D2", i, "a"), _Outcome())
            b = out_c.get(("D2", i, "b"))
            if not a.ok:
                self.depends[i] = sorted(q for q in shaky if q < i)
                found_new.append(i)
            elif b is not None and not b.ok and found_new:
                self.depends[i] = sorted(found_new)  # needs one of the newly found problem lines
                found_new.append(i)
        return out_c

    def finish(self, reaches, proved_under) -> CheckResult:
        results = []
        orig = {i: self.sp[i].step for i in self.ids}
        for i in self.ids:
            s = self.sp[i]
            st = self.status.get(i, "not_justified")
            d = self.detail[i]
            if d.tactic is not None and d.tactic not in TACTICS:
                d.tactic = None
            deps = [orig[j] for j in self.depends.get(i, [])] if st == "verified" else []
            if st == "false" and self.relation.get(i):  # for the TA only (see reason_for)
                note = f"Lean confirmed it with {self.relation[i]} in place of =."
                d.lean_message = note + ("\n" + d.lean_message if d.lean_message else "")
            results.append(StepResult(
                step=s.step,
                student_line=s.student_line,
                readback=s.readback,
                status=st,
                reason=reason_for(st, tactic=d.tactic, depends_on=deps, passes_with=self.passes_with.get(i),
                                  definition=self.by_definition.get(i, False),
                                  counterexample=self.counterexample.get(i),
                                  inconsistent=d.inconsistent or (self.binders_inconsistent and st == "not_justified"),
                                  relation=self.relation.get(i)),
                counterexample=self.counterexample.get(i) if st in ("false", "missing_condition") else None,
                passes_with=self.passes_with.get(i) if st == "missing_condition" else None,
                depends_on=deps,
                detail=d,
            ))
        return CheckResult(steps=results, reaches_claim=reaches, proved_under=proved_under,
                           seconds=round(time.perf_counter() - self.t0, 2), lean_runs=self.runs.count)


# ---------------------------------------------------------------- numeric glue


class _Numeric:
    """Statements as Lean printed them in the probe (as the student wrote them), ready for numeric search.
    Anything missing or unreadable means no search, never a guess."""

    def __init__(self, spec: ProofSpec, probe: _Outcome, usable: dict[int, str]):
        self.spec = spec
        self.usable = usable
        self.nodes: dict[int, object] = {}
        self.model = numeric.Model()
        self.binder_constraints: list = []
        self.variables: list[numeric.Var] = []
        hyps: list[tuple[str, str]] = []
        try:
            for err in probe.errors:
                if "MARGIN:probe" in err:
                    hyps, _ = numeric.parse_context(err.split("MARGIN:probe", 1)[1])
                    break
            binder_hyps = [(n, t) for n, t in hyps if not n.startswith("step") and n != "margin_goal"]
            self.model, self.binder_constraints = numeric.build_model(binder_hyps, spec.py_setup)
        except Exception:  # noqa: BLE001
            self.model, self.binder_constraints = numeric.Model(), []
            hyps = []
            self.model.unparsed.append(spec.binders)  # nothing about the binders is known: be careful
        self.have_probe = bool(hyps)
        for v in spec.variables:
            self.model.var_types.setdefault(v.name, v.type)
        for names, typ in _binder_groups(spec.binders):  # also when the probe printed nothing
            if typ in ("ℕ", "ℤ", "ℝ"):
                for n in names:
                    self.model.var_types.setdefault(n, {"ℕ": "nat", "ℤ": "int", "ℝ": "real"}[typ])
        self.variables = _variables(spec, self.model.var_types)
        known = dict(hyps)
        funcs = set(self.model.fun_sigs) | set(self.model.py_funcs)
        steps = {i: s for i, s in enumerate(spec.steps, 1)}
        for i, s in steps.items():
            node = None
            try:
                if s.py:
                    node = numeric.parse_py(s.py, funcs)
                elif f"step{i}" in known:
                    node = numeric.parse_lean(known[f"step{i}"])
            except Exception:  # noqa: BLE001 - an unreadable line just has no numeric form
                node = None
            if node is not None:
                self.nodes[i] = node

    def check(self, i: int, status: dict, exclude=(), avoid: str | None = None,
              negate: bool = False) -> numeric.Outcome:
        """Search for values where the lines above hold and line i does not (with `negate`: where it does)."""
        try:
            target = self.nodes.get(i)
            if target is not None and negate:
                target = ("not", target)
            if target is None or not self.have_probe and not self.spec.steps[i - 1].py:
                return numeric.Outcome(skipped="no numeric form")
            constraints = list(self.binder_constraints)
            unparsed = list(self.model.unparsed)
            for j in sorted(self.usable):
                if j < i and j not in exclude and status.get(j) in ("verified", "assumption"):
                    if j in self.nodes:
                        constraints.append(self.nodes[j])
                    else:
                        unparsed.append(self.usable[j])
            avoid_node = numeric.parse_lean(avoid) if avoid else None
            wanted = numeric.connected_vars(target, constraints, avoid_node)
            wanted |= set(self.model.fun_sigs) | set(self.model.py_funcs)
            for text in unparsed:
                if _idents(text) & wanted:
                    return numeric.Outcome(skipped="a fact about these variables could not be read")
            return numeric.search_detail(self.model, self.variables, target, constraints, avoid_node)
        except Exception:  # noqa: BLE001
            return numeric.Outcome(skipped="evaluation failed")
