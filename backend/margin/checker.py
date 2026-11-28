"""Checker: ProofSpec -> per-step verdicts. Deterministic code, no model. Spec: docs/backend-plan.md, part 1.

At most three Lean runs per proof:
- pass A: every claim as its own `example`, with the binders and every earlier usable step as hypotheses
  (the have-chain, one command per step so a slow or broken step cannot take the others down), a consistency
  check per assumption, the goal from all steps, and a probe that prints every statement for numeric search.
- pass B (only if something failed): side conditions, relation check, dependency check, goal without problems.
- pass C (rare): goal check when only some of the failed steps are excluded, or a rerun of pass A without
  statements that did not elaborate.
"""

from __future__ import annotations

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
  | ((set_option maxHeartbeats 20000 in nlinarith); trace "MARGIN:nlinarith")
  | (decide; trace "MARGIN:decide")
  -- entries that rewrite with every hypothesis come last: a looping rewrite aborts the whole cascade
  | ((push_cast [*] <;> (first
      | (refine le_trans (add_le_add ‹_› le_rfl) ?_; gcongr <;> margin_side)
      | (refine le_trans ‹_› ?_; gcongr <;> margin_side))); done; trace "MARGIN:log")
  | (apply_assumption <;> norm_num [*]; done; trace "MARGIN:hypothesis")
  | (norm_num [*]; done; trace "MARGIN:norm_num")
  | (simp_all; done; trace "MARGIN:simp"))

macro "margin_auto" : tactic => `(tactic| ((try intros); (try subst_vars); (try casesm* _ ∧ _); first
  | margin_core
  | (apply And.intro <;> ((repeat' apply And.intro) <;> margin_core))
  | fail "MARGIN:none"))
"""

PREAMBLE = HEADER + OPTIONS + "\n" + MACROS + "\n"
PASS_B_HEARTBEATS = 100000
# Which entry to report when a conjunction was closed by several: the most telling one first.
_TACTIC_PRIORITY = ("hypothesis", "cancel", "log", "field_simp", "nlinarith", "linarith", "omega", "ring",
                    "positivity", "simp", "decide", "norm_num")


def _consistency_tactic(name: str) -> str:
    """Try to derive False from an assumption: instantiate it at small values, then the general cascade."""
    alts = [f"(have margin_w := {name} {v}; norm_num [*] at margin_w; (first | done | omega | linarith))"
            for v in (0, 1, 2, 3)]
    return "first | " + " | ".join(alts) + " | (linarith; done) | (simp_all; done)"


class _File:
    """A Lean source being built, remembering what each line is for."""

    def __init__(self):
        self.lines = PREAMBLE.split("\n")
        if self.lines and self.lines[-1] == "":
            self.lines.pop()
        self.roles: dict[int, tuple] = {}
        self.count = 0

    def add(self, text: str, role=None):
        self.lines.append(text)
        if role is not None:
            self.roles[len(self.lines)] = role

    def example(self, tag, binders: str, hyps: list[tuple[str, str]], concl: str, proof: str,
                heartbeats: int | None = None):
        self.count += 1
        if heartbeats:
            self.add(f"set_option maxHeartbeats {heartbeats} in")
        self.add(f"example {binders}", (tag, "binders"))
        for name, text in hyps:
            self.add(f"    ({name} : {text})", (tag, "hyp", name))
        self.add(f"    : {concl}", (tag, "stmt"))
        self.add(f"    := by {proof}", (tag, "proof"))

    def source(self) -> str:
        return "\n".join(self.lines) + "\n"


@dataclass
class _Outcome:
    ok: bool = True
    tactics: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # on the proof line
    stmt_error: str | None = None
    binder_error: str | None = None
    hyp_errors: dict[str, str] = field(default_factory=dict)

    @property
    def tactic(self) -> str | None:
        for t in _TACTIC_PRIORITY:
            if t in self.tactics:
                return t
        return None


RUN_LOG: list[float] = []  # seconds of each Lean run in this process (for measurements)


def _run(f: _File, timeout: float = 240) -> tuple[dict, object]:
    src = f.source()
    dump = os.environ.get("MARGIN_CHECKER_DUMP")
    if dump:
        with open(os.path.join(dump, f"pass_{len(RUN_LOG)}.lean"), "w", encoding="utf-8") as fh:
            fh.write(src)
    run = run_lean(src, timeout=timeout)
    RUN_LOG.append(run.seconds)
    out: dict = {}
    for role in f.roles.values():
        out.setdefault(role[0], _Outcome())
    for msg in run.messages:
        role = f.roles.get(msg.line)
        if role is None:
            continue
        o = out[role[0]]
        if msg.severity == "information":
            for t in re.findall(r"MARGIN:(\w+)", msg.text):
                o.tactics.append(t)
        elif msg.severity == "error":
            kind = role[1]
            if kind == "proof":
                o.ok = False
                o.errors.append(msg.text)
            elif kind == "stmt":
                o.ok = False
                o.stmt_error = o.stmt_error or msg.text
            elif kind == "binders":
                o.ok = False
                o.binder_error = o.binder_error or msg.text
            elif kind == "hyp":
                o.hyp_errors.setdefault(role[2], msg.text)
    if run.timed_out or (run.exit_code != 0 and not run.messages):
        for o in out.values():  # Lean did not report anything usable: nothing passed
            o.ok = False
            o.errors.append("lean run failed" + (" (timeout)" if run.timed_out else ""))
    return out, run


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
) -> str:
    """The student-facing `reason` text for a step. One place, so the checker and a TA override agree."""
    if status == "verified":
        if depends_on:
            return f"A valid step, but it rests on {_lines_text(sorted(depends_on))} a problem."
        return _VERIFIED_REASON.get(tactic or "", "Follows from the lines above.")
    if status == "false":
        if inconsistent:
            return "This assumption cannot hold: it contradicts the lines above."
        rel = f" It holds as {relation}, not as =." if relation else ""
        if counterexample:
            return f"This does not hold: {counterexample}.{rel}"
        return f"This does not hold.{rel}"
    if status == "missing_condition":
        text = f"This only holds when {_pretty_condition(passes_with)}." if passes_with else \
            "This only holds under an extra condition."
        if counterexample:
            text += f" For example it fails at {counterexample}."
        return text
    if status == "not_justified":
        return "We could not confirm this follows from the lines above. Add a step explaining why."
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


# ---------------------------------------------------------------- main

_NUMERAL = re.compile(r"^\(?\s*-?\d+(\.\d+)?\s*(:\s*[ℕℤℝℚ]\s*)?\)?$")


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


def _orient(text: str) -> str:
    """As a hypothesis, `2 = 2 * Real.logb 2 2` makes every `simp [*]` rewrite 2 forever. Turn equations with a
    bare numeral on the left round (same meaning) in the hypotheses we hand to Lean."""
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


def check_proof(spec: ProofSpec) -> CheckResult:
    """Check every step with Lean, assuming the earlier steps hold. One StepResult per StepSpec, in order.
    Leaves `hints` empty."""
    t0 = time.perf_counter()
    try:
        return _check(spec, t0)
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


def _check(spec: ProofSpec, t0: float) -> CheckResult:
    problems = validate_spec(spec)
    binders_bad = _binders_problem(spec) is not None
    goal_ok = spec.goal is not None and not binders_bad and guard.validate_lean_prop(spec.goal) is None
    by_step = {s.step: s for s in spec.steps}
    order = [s.step for s in spec.steps]

    status: dict[int, Status] = {}
    detail: dict[int, StepDetail] = {k: StepDetail(lean=by_step[k].lean) for k in order}
    usable: dict[int, str] = {}  # steps that go into Lean: claim or assumption with an accepted statement
    for s in spec.steps:
        if s.kind == "note":
            status[s.step] = "note"
        elif s.kind == "unreadable":
            status[s.step] = "unreadable"
        elif s.lean is None or binders_bad or s.step in problems:
            status[s.step] = "translation_failed"
            if s.step in problems:
                detail[s.step].lean_message = f"guard: {problems[s.step]}"
            elif binders_bad:
                detail[s.step].lean_message = f"guard: {problems.get(0, 'binders')}"
        else:
            usable[s.step] = s.lean
    claims = [k for k in order if k in usable and by_step[k].kind == "claim"]
    assumptions = [k for k in order if k in usable and by_step[k].kind == "assumption"]
    binders = spec.binders
    lean_runs = 0

    def hyps(before: int | None, exclude=()) -> list[tuple[str, str]]:
        return [(f"step{j}", _orient(usable[j])) for j in order
                if j in usable and (before is None or j < before) and j not in exclude]

    # ------------------------------------------------ pass A
    def pass_a(skip: set[int]):
        f = _File()
        for k in claims:
            if k in skip:
                continue
            f.example(("A", k), binders, hyps(k, skip), usable[k], "margin_auto")
        for k in assumptions:
            if k in skip:
                continue
            earlier = [(f"step{j}", usable[j]) for j in assumptions if j < k and j not in skip]
            f.example(("C", k), binders, earlier + [(f"step{k}", usable[k])], "False", _consistency_tactic(f"step{k}"))
        if goal_ok:
            f.example(("G0",), binders, hyps(None, skip), spec.goal, "margin_auto")
        probe_hyps = hyps(None, skip) + ([("margin_goal", spec.goal)] if goal_ok else [])
        f.example(("P",), binders, probe_hyps, "False", 'fail "MARGIN:probe"')
        return _run(f)

    if not claims and not assumptions and not goal_ok:
        return _finish(spec, status, detail, {}, None, [], t0, 0)

    out_a, _ = pass_a(set())
    lean_runs += 1
    probe = out_a.get(("P",), _Outcome())
    if probe.binder_error:
        for k in usable:
            status[k] = "translation_failed"
            detail[k].lean_message = probe.binder_error
        return _finish(spec, status, detail, {}, None, [], t0, lean_runs)
    elab_bad = {int(name[4:]) for name in probe.hyp_errors if name.startswith("step")}
    for k in claims:
        o = out_a.get(("A", k))
        if o and o.stmt_error:
            elab_bad.add(k)
    if "margin_goal" in probe.hyp_errors:
        goal_ok = False
    if elab_bad:
        for k in elab_bad:
            status[k] = "translation_failed"
            o = out_a.get(("A", k))
            detail[k].lean_message = (o.stmt_error if o and o.stmt_error else probe.hyp_errors.get(f"step{k}"))
            usable.pop(k, None)
        claims = [k for k in claims if k not in elab_bad]
        assumptions = [k for k in assumptions if k not in elab_bad]
        out_a, _ = pass_a(set())
        lean_runs += 1
        probe = out_a.get(("P",), _Outcome())

    passed_a, failed_a = [], []
    for k in claims:
        o = out_a[("A", k)]
        if o.ok:
            passed_a.append(k)
            detail[k].tactic = o.tactic
        else:
            failed_a.append(k)
            detail[k].lean_message = "\n".join(o.errors)[:4000] or None
    inconsistent = [k for k in assumptions if out_a[("C", k)].ok]
    for k in assumptions:
        status[k] = "assumption"
    for k in inconsistent:
        status[k] = "false"
        detail[k].inconsistent = True
    problem = set(failed_a) | set(inconsistent)

    # ------------------------------------------------ numeric model from the probe
    num = _Numeric(spec, probe, usable)

    # ------------------------------------------------ pass B
    out_b: dict = {}
    cands: dict[int, list] = {}
    rel_ops: dict[int, tuple[str, str]] = {}
    dep_sets: dict[int, list[frozenset]] = {}
    if problem and lean_runs < 3:
        f = _File()
        for k in failed_a:
            cands[k] = [c for v in num.variables for c in _candidates(spec, v)]
            for cond, _, _ in cands[k]:
                f.example(("S", k, cond), binders, [("margin_cond", cond)] + hyps(k, problem), usable[k],
                          "margin_auto", PASS_B_HEARTBEATS)
            split = _split_eq(usable[k])
            if split:
                rel_ops[k] = split
                lhs, rhs = split
                for op in ("≤", "≥"):
                    f.example(("R", k, op, None), binders, hyps(k, problem), f"{lhs} {op} {rhs}", "margin_auto",
                              PASS_B_HEARTBEATS)
        for k in passed_a:
            before = sorted(p for p in problem if p < k)
            if not before:
                continue
            sets = [frozenset(before)] + ([frozenset([p]) for p in before] if len(before) > 1 else [])
            dep_sets[k] = sets
            for rem in sets:
                f.example(("D", k, rem), binders, hyps(k, rem), usable[k], "margin_auto", PASS_B_HEARTBEATS)
        if goal_ok:
            f.example(("G1",), binders, hyps(None, problem), spec.goal, "margin_auto", PASS_B_HEARTBEATS)
        if f.count:
            out_b, _ = _run(f)
            lean_runs += 1

    def ok_b(tag) -> _Outcome | None:
        o = out_b.get(tag)
        return o if o is not None and o.ok else None

    passes_with: dict[int, str] = {}
    counterexample: dict[int, str] = {}
    relation: dict[int, str] = {}
    depends: dict[int, list[int]] = {}

    # verified steps: dependency check
    for k in passed_a:
        status[k] = "verified"
        if k in dep_sets:
            sets = dep_sets[k]
            if ok_b(("D", k, sets[0])):
                continue
            if len(sets) == 1:
                depends[k] = sorted(sets[0])
            else:
                need = [next(iter(s)) for s in sets[1:] if not ok_b(("D", k, s))]
                depends[k] = sorted(need) if need else sorted(sets[0])

    # failed steps: side conditions, relation, numeric search
    for k in failed_a:
        hit = None
        for cond, grammar, pp in cands.get(k, []):
            o = ok_b(("S", k, cond))
            if o:
                hit = (cond, grammar, pp, o)
                break
        rel = None
        for op in ("≤", "≥"):
            if ok_b(("R", k, op, None)):
                rel = op
                break
        constraints = num.constraints_before(k, status, exclude=problem)
        target = num.node(k)
        if hit:
            status[k] = "missing_condition"
            passes_with[k] = hit[1]
            detail[k].tactic = hit[3].tactic
            if target is not None:
                try:
                    avoid = numeric.parse_lean(hit[2])
                except numeric.Unsupported:
                    avoid = None
                found = num.search(target, constraints, avoid)
                if found:
                    counterexample[k] = found.text
            continue
        found = num.search(target, constraints) if target is not None else None
        if found:
            counterexample[k] = found.text
            status[k] = "false"
            if rel:
                relation[k] = rel
        elif rel:
            status[k] = "false"
            relation[k] = rel
        else:
            status[k] = "not_justified"

    # ------------------------------------------------ second order: a step "verified" only by contradiction
    # A step that rests on a problem line and is itself numerically false is a problem for the lines after it.
    shaky = []
    for k in sorted(depends):
        found = num.search(num.node(k), num.constraints_before(k, status, exclude=problem))
        if found:
            shaky.append(k)
    recheck = {}
    for k in passed_a:
        before = [q for q in shaky if q < k]
        if before and not depends.get(k):
            recheck[k] = frozenset(before) | frozenset(p for p in problem if p < k)

    # ------------------------------------------------ reaches the claim
    reaches = None
    excluded = {k for k in order if status.get(k) in ("false", "not_justified") and k in usable}
    need_g2 = False
    if goal_ok:
        g0 = out_a.get(("G0",))
        if not excluded:
            reaches = bool(g0 and g0.ok)
        elif excluded == problem and ("G1",) in out_b:
            reaches = bool(ok_b(("G1",)))
        elif g0 is not None and not g0.ok:
            reaches = False  # not even with every line assumed
        else:
            need_g2 = True
    if (recheck or need_g2) and lean_runs < 3:
        f = _File()
        for k, rem in recheck.items():
            f.example(("D2", k), binders, hyps(k, rem), usable[k], "margin_auto", PASS_B_HEARTBEATS)
        if need_g2:
            f.example(("G2",), binders, hyps(None, excluded), spec.goal, "margin_auto", PASS_B_HEARTBEATS)
        out_c, _ = _run(f)
        lean_runs += 1
        for k in recheck:
            o = out_c.get(("D2", k))
            if not (o and o.ok):
                depends[k] = sorted(q for q in shaky if q < k)
        if need_g2:
            reaches = bool(out_c.get(("G2",)) and out_c[("G2",)].ok)

    proved_under = []
    for k in order:
        if status.get(k) == "missing_condition" and passes_with.get(k) and passes_with[k] not in proved_under:
            proved_under.append(passes_with[k])

    return _finish(spec, status, detail, {"passes_with": passes_with, "counterexample": counterexample,
                                          "relation": relation, "depends": depends},
                   reaches, proved_under, t0, lean_runs)


def _finish(spec, status, detail, extra, reaches, proved_under, t0, lean_runs) -> CheckResult:
    passes_with = extra.get("passes_with", {})
    counterexample = extra.get("counterexample", {})
    relation = extra.get("relation", {})
    depends = extra.get("depends", {})
    results = []
    for s in spec.steps:
        k = s.step
        st = status.get(k, "not_justified")
        d = detail[k]
        if d.tactic is not None and d.tactic not in TACTICS:
            d.tactic = None
        results.append(StepResult(
            step=k,
            student_line=s.student_line,
            readback=s.readback,
            status=st,
            reason=reason_for(st, tactic=d.tactic, depends_on=depends.get(k), passes_with=passes_with.get(k),
                              counterexample=counterexample.get(k), inconsistent=d.inconsistent,
                              relation=relation.get(k)),
            counterexample=counterexample.get(k),
            passes_with=passes_with.get(k),
            depends_on=depends.get(k, []),
            detail=d,
        ))
    return CheckResult(steps=results, reaches_claim=reaches, proved_under=proved_under,
                       seconds=round(time.perf_counter() - t0, 2), lean_runs=lean_runs)


# ---------------------------------------------------------------- numeric glue


class _Numeric:
    """Statements as Lean printed them in the probe, ready for numeric search. Missing pieces = no search."""

    def __init__(self, spec: ProofSpec, probe: _Outcome, usable: dict[int, str]):
        self.spec = spec
        self.nodes: dict[int, object] = {}
        self.model = None
        self.binder_constraints: list = []
        self.variables: list[numeric.Var] = []
        hyps: list[tuple[str, str]] = []
        for err in probe.errors:
            if "MARGIN:probe" in err:
                hyps, _ = numeric.parse_context(err.split("MARGIN:probe", 1)[1])
                break
        binder_hyps = [(n, t) for n, t in hyps if not n.startswith("step") and n != "margin_goal"]
        try:
            self.model, self.binder_constraints = numeric.build_model(binder_hyps, spec.py_setup)
        except numeric.Unsupported:
            self.model, self.binder_constraints = numeric.Model(), []
        if not hyps:  # no probe output: fall back to the declared variables only
            for v in spec.variables:
                self.model.var_types[v.name] = v.type
        self.variables = _variables(spec, self.model.var_types)
        known = dict(hyps)
        funcs = set(self.model.fun_sigs) | set(self.model.py_funcs)
        for s in spec.steps:
            node = None
            if s.py:
                try:
                    node = numeric.parse_py(s.py, funcs)
                except numeric.Unsupported:
                    node = None
            elif f"step{s.step}" in known:
                try:
                    node = numeric.parse_lean(known[f"step{s.step}"])
                except numeric.Unsupported:
                    node = None
            if node is not None:
                self.nodes[s.step] = node

    def node(self, k):
        return self.nodes.get(k)

    def constraints_before(self, k: int, status: dict, exclude=()) -> list:
        out = list(self.binder_constraints)
        for j, node in self.nodes.items():
            if j < k and j not in exclude and status.get(j) in ("verified", "assumption"):
                out.append(node)
        return out

    def search(self, target, constraints, avoid=None):
        if target is None or not self.variables:
            return None
        try:
            return numeric.search(self.model, self.variables, target, constraints, avoid)
        except (numeric.Undefined, numeric.Unsupported, RecursionError):
            return None
