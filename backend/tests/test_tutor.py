"""Part 4: tutor and critic. Inputs are built by hand from the demo's expected table and the mock, because the
checker is being built in parallel. Reasons follow the wording of plan part 1, stage 6."""

import json
import re

import pytest

from margin import config, llm, tutor
from margin.schemas import CheckResult, StepDetail, StepResult, StudentProfile

# The session after three hints were revealed on line 5 (week3_proof.json has no hints revealed).
MOCK = config.REPO_DIR / "frontend" / "mocks" / "api" / "post_hint_3.json"


def S(step, line, readback, status, reason, **kw):
    detail = kw.pop("detail", {})
    return StepResult(step=step, student_line=line, readback=readback, status=status, reason=reason,
                      detail=StepDetail(**detail), **kw)


# ------------------------------------------------------------------ hand-built check results


def demo() -> CheckResult:
    """demo_q1iii_tidy, as the checker should report it."""
    return CheckResult(proved_under=["n >= 3"], reaches_claim=True, steps=[
        S(1, "Base case n = 2: T(2) = T(⌈2/3⌉) + 1 = T(1) + 1 = 2 = 2 log₂ 2.",
          "T(2) = T(⌈2/3⌉) + 1 = T(1) + 1 = 2, and 2 log₂ 2 = 2, so T(2) ≤ 2 log₂ 2", "verified", "Arithmetic.",
          detail={"tactic": "norm_num"}),
        S(2, "Let n ≥ 2 and assume T(k) ≤ 2 log₂ k for all 2 ≤ k ≤ n.",
          "Assume n ≥ 2 and, for every k with 2 ≤ k ≤ n, T(k) ≤ 2 log₂ k", "assumption",
          "This is your assumption. It is taken as given."),
        S(3, "Then T(n+1) = T(⌈(n+1)/3⌉) + 1.", "For n ≥ 2: T(n+1) = T(⌈(n+1)/3⌉) + 1", "verified",
          "Uses an earlier line, and its conditions hold.", detail={"tactic": "hypothesis"}),
        S(4, "Put k = ⌈(n+1)/3⌉. Then k ≤ n.", "For n ≥ 2: ⌈(n+1)/3⌉ ≤ n", "verified", "Integer arithmetic.",
          detail={"tactic": "omega"}),
        S(5, "By the induction hypothesis, T(k) ≤ 2 log₂ k.",
          "For n ≥ 2 and k = ⌈(n+1)/3⌉: T(k) ≤ 2 log₂ k, by the induction hypothesis", "missing_condition",
          "This only holds when n >= 3. For example it fails at n = 2: left side is 1, right side is 0.",
          counterexample="n = 2: left side is 1, right side is 0", passes_with="n >= 3",
          detail={"tactic": "hypothesis",
                  "lean": "(T ((n + 1 + 2) / 3) : ℝ) ≤ 2 * Real.logb 2 ↑((n + 1 + 2) / 3)"}),
        S(6, "Since k ≤ (n+3)/3, T(n+1) ≤ 2 log₂((n+3)/3) + 1.",
          "⌈(n+1)/3⌉ ≤ (n+3)/3, so T(n+1) = T(k) + 1 ≤ 2 log₂ k + 1 ≤ 2 log₂((n+3)/3) + 1", "verified",
          "A valid step, but it rests on line 5, which has a problem.", depends_on=[5], detail={"tactic": "log"}),
        S(7, "2 log₂((n+3)/3) + 1 = 2 log₂(√2 (n+3)/3) ≤ 2 log₂(n+1), because √2 (n+3) ≤ 3(n+1).",
          "For n ≥ 2: √2 (n+3) ≤ 3(n+1), hence 2 log₂((n+3)/3) + 1 ≤ 2 log₂(n+1)", "verified", "Log rules.",
          detail={"tactic": "log"}),
        S(8, "So T(n+1) ≤ 2 log₂(n+1), which completes the induction.", "T(n+1) ≤ 2 log₂(n+1)", "verified",
          "Follows from the lines above by combining inequalities.", detail={"tactic": "linarith"}),
    ])


def demo_not_justified() -> CheckResult:
    """The demo before log support: line 7 is not_justified (allowed by the expected table)."""
    r = demo()
    r.steps[6] = r.steps[6].model_copy(update={
        "status": "not_justified", "detail": StepDetail(),
        "reason": "We could not confirm this follows from the lines above. Add a step explaining why."})
    return r


def slip() -> CheckResult:
    """sgt_w3_q2 with an arithmetic slip: ½(3k²+5k+2) = ½(3k²+6k+2)."""
    lines = [
        ("Base case: n=1, LHS=1", "for n = 1 the left side T(1) is 1", "verified", "Arithmetic."),
        ("RHS = ½(3·1²−1) = ½(3−1) = 1", "½(3·1²−1) = ½(3−1) = 1", "verified", "Arithmetic."),
        ("hence LHS ≥ RHS", "T(1) ≥ ½(3·1²−1)", "verified", "Arithmetic."),
        ("Inductive step: Assume T(k) ≥ ½(3k²−k)", "Assume T(k) ≥ ½(3k²−k)", "assumption",
         "This is your assumption. It is taken as given."),
        ("T(k+1) = T(k) + (3(k+1)−2)", "T(k+1) = T(k) + (3(k+1)−2)", "verified",
         "Uses an earlier line, and its conditions hold."),
        ("≥ ½(3k²−k) + 3k+1", "T(k) + (3(k+1)−2) ≥ ½(3k²−k) + 3k+1", "verified",
         "Follows from the lines above by combining inequalities."),
        ("= ½(3k²−k+6k+2)", "½(3k²−k) + 3k+1 = ½(3k²−k+6k+2)", "verified",
         "Algebra: both sides expand to the same thing."),
        ("= ½(3k²+5k+2)", "½(3k²−k+6k+2) = ½(3k²+5k+2)", "verified", "Algebra: both sides expand to the same thing."),
    ]
    steps = [S(i + 1, *t) for i, t in enumerate(lines)]
    steps.append(S(9, "= ½(3k²+6k+2)", "½(3k²+5k+2) = ½(3k²+6k+2)", "false",
                   "This does not hold: k = 1: left side is 5, right side is 5.5.",
                   counterexample="k = 1: left side is 5, right side is 5.5", detail={"tactic": None}))
    steps.append(S(10, "= ½(3(k+1)² − (k+1))", "½(3k²+6k+2) = ½(3(k+1)² − (k+1))", "verified",
                   "A valid step, but it rests on line 9, which has a problem.", depends_on=[9]))
    return CheckResult(steps=steps, reaches_claim=False)


def x_squared() -> CheckResult:
    """x² = x so x = 1, over the reals."""
    return CheckResult(steps=[
        S(1, "x² = x", "x² = x", "assumption", "This is your assumption. It is taken as given."),
        S(2, "so x = 1", "x = 1", "missing_condition",
          "This only holds when x != 0. For example it fails at x = 0: left side is 0, right side is 1.",
          counterexample="x = 0: left side is 0, right side is 1", passes_with="x != 0",
          detail={"tactic": "cancel"}),
    ], proved_under=["x != 0"])


def mock() -> CheckResult:
    data = json.loads(MOCK.read_text(encoding="utf-8"))
    return CheckResult(**data.get("result", data))  # the mock is a whole session


def step(result: CheckResult, n: int) -> StepResult:
    return next(s for s in result.steps if s.step == n)


CASES = {
    "demo": (demo, 5),
    "x_squared": (x_squared, 2),
    "slip": (slip, 9),
    "not_justified": (demo_not_justified, 7),
    "depends_on": (demo, 6),
}

# ------------------------------------------------------------------ classify_mistake


def test_classify_mistake():
    assert tutor.classify_mistake(step(demo(), 5)) == "hypothesis_out_of_range"
    assert tutor.classify_mistake(step(x_squared(), 2)) == "division_by_possible_zero"
    assert tutor.classify_mistake(step(slip(), 9)) == "arithmetic_slip"
    assert tutor.classify_mistake(step(demo_not_justified(), 7)) == "unjustified_step"
    for n in (1, 2, 3, 4, 6, 7, 8):
        assert tutor.classify_mistake(step(demo(), n)) is None
    # a hypothesis mentioned only in the readback still counts
    s = step(demo(), 5).model_copy(update={"detail": StepDetail(tactic=None)})
    assert tutor.classify_mistake(s) == "hypothesis_out_of_range"
    # "> 0" is a division-type condition; ">= 1" without a hypothesis is not typed
    s = step(x_squared(), 2).model_copy(update={"passes_with": "x > 0"})
    assert tutor.classify_mistake(s) == "division_by_possible_zero"
    s = step(x_squared(), 2).model_copy(update={"passes_with": "x >= 1"})
    assert tutor.classify_mistake(s) is None
    # false on an inequality; the "For n ≥ 2:" context clause is not the claim
    ineq = S(3, "2ⁿ ≥ n²", "For n ≥ 1: 2ⁿ ≥ n²", "false", "This does not hold: n = 3: left side is 8, right side is 9.")
    assert tutor.classify_mistake(ineq) == "wrong_inequality"
    eq = S(3, "= 5k", "For k ≥ 1: 6k = 5k", "false", "This does not hold: k = 1: left side is 6, right side is 5.")
    assert tutor.classify_mistake(eq) == "arithmetic_slip"
    inconsistent = S(2, "assume", "assume", "false", "This assumption cannot hold.", detail={"inconsistent": True})
    assert tutor.classify_mistake(inconsistent) is None
    overridden = step(demo(), 5).model_copy(update={"detail": StepDetail(tactic="hypothesis", overridden_by="ta")})
    assert tutor.classify_mistake(overridden) is None


def test_practice_questions():
    for t in tutor.MISTAKE_LABELS:
        qs = tutor.practice_questions(t)
        assert 2 <= len(qs) <= 3 and all(q.strip() for q in qs)
    assert tutor.practice_questions("nonsense") == []


# ------------------------------------------------------------------ the critic accepts


@pytest.mark.xfail(strict=False, reason="the mock's hints are still hand-written; they are regenerated "
                   "from the real tutor when all parts are integrated")
def test_mock_hints_pass_the_critic():
    m = mock()
    s5 = step(m, 5)
    assert tutor.critique(s5.hints, s5, m) == []


def test_a_good_ladder_with_checker_wording_passes():
    d = demo()
    hints = ["Look at line 5 and the induction hypothesis it uses from line 2.",
             "Line 2 only covers 2 ≤ k ≤ n. Is k = ⌈(n+1)/3⌉ always at least 2?",
             "At n = 2 the left side of line 5 is 1 and the right side is 0. Which values of n does your step cover?"]
    assert tutor.critique(hints, step(d, 5), d) == []
    # k ≥ 2 is the same relation as the proof's 2 ≤ k; n ≥ 3 is the reason's condition
    hints[1] = "The hypothesis needs k ≥ 2. Line 5 only holds when n ≥ 3: why?"
    assert tutor.critique(hints, step(d, 5), d) == []


@pytest.mark.parametrize("case", list(CASES))
def test_templates_pass_the_critic(case):
    build, n = CASES[case]
    r = build()
    hints = tutor.template_ladder(step(r, n), r)
    assert tutor.critique(hints, step(r, n), r) == [], hints
    assert hints != tutor._generic_hints(tutor._context(step(r, n), r, None, True)), "fell back to generic"


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("profile", [
    StudentProfile(mistake_counts={t: 3 for t in tutor.MISTAKE_LABELS}),
    StudentProfile(hints_used_total=9, ladders_started=3),
    StudentProfile(mistake_counts={t: 3 for t in tutor.MISTAKE_LABELS}, hints_used_total=9, ladders_started=3),
])
def test_adapted_templates_pass_the_critic(case, profile):
    build, n = CASES[case]
    r = build()
    hints = tutor.template_ladder(step(r, n), r, profile)
    assert tutor.critique(hints, step(r, n), r) == [], hints
    assert hints != tutor._generic_hints(tutor._context(step(r, n), r, profile, True))


def test_demo_template_content():
    d = demo()
    h = tutor.template_ladder(step(d, 5), d)
    assert "line 2" in h[0] and "line 5" in h[0].lower()
    assert "2 ≤ k ≤ n" in h[1]  # quotes the hypothesis, so the student sees the range
    assert "n = 2" in h[2] and "n ≥ 3" in h[2] and h[2].endswith("?")
    assert "n = 2" not in h[0] + h[1]  # evidence comes last
    for leak in ("n = 3", "base case", "start", "≥ 3 ≤", "add"):
        assert leak not in " ".join(h).lower() or leak == "n ≥ 3"


def test_x_squared_and_slip_template_content():
    x = x_squared()
    h = tutor.template_ladder(step(x, 2), x)
    assert "line 1 to line 2" in h[0] and "0" in h[1] and "x = 0" in h[2]
    s = slip()
    h = tutor.template_ladder(step(s, 9), s)
    assert "line 8" in h[0] and "k = 1" in h[2] and "5.5" in h[2]
    assert "5k" not in " ".join(h) and "6k" not in " ".join(h)


def test_inconsistent_assumption_template():
    r = CheckResult(steps=[
        S(1, "Assume T(k) ≤ 2 log₂ k for all k ≤ n.", "for every k ≤ n, T(k) ≤ 2 log₂ k", "false",
          "This assumption cannot hold: it contradicts the lines above.", detail={"inconsistent": True}),
    ])
    h = tutor.template_ladder(r.steps[0], r)
    assert tutor.critique(h, r.steps[0], r) == []
    assert "assumption" in h[0]


# ------------------------------------------------------------------ the critic rejects


def _demo_with(i, text):
    d = demo()
    hints = ["Look at line 5 and the induction hypothesis it uses from line 2.",
             "Which values of k does line 2 cover, and which k does line 5 use?",
             "Try n = 2: the left side of line 5 is 1 but the right side is 0. Which values of n does your step cover?"]
    assert tutor.critique(hints, step(d, 5), d) == []
    hints[i] = text
    return tutor.critique(hints, step(d, 5), d)


def _rules(problems):
    return {p.split(":")[0] for p in problems}


@pytest.mark.parametrize("text", [
    "You should write the hypothesis for 1 ≤ k ≤ n.",
    "Replace the hypothesis on line 2 with a wider one?",
    "Add a base case for n = 3.",
    "Is it enough to add another base case?",
    "The correct line is one with a larger n?",
    "Change it to cover more values of k?",
    "Line 5 should be stated for larger n only?",
    "Use the hypothesis only for larger n instead?",
    "Should the induction start at a larger n?",
    "What if you assume a larger n in line 2?",
    "Could you check the smallest case separately?",
    "The fix is to handle small n on their own. Why?",
    "Write the small case out as its own line?",
])
def test_critic_catches_fix_wording(text):
    assert _rules(_demo_with(1, text)) & {"fix", "fix_type"}, text


@pytest.mark.parametrize("text,leak", [
    ("When n = 2, k = 1. Is that allowed?", "k = 1"),  # true, but not in the proof data
    ("Is T(k) ≤ 2 log₂ k true for 3 ≤ k ≤ n?", "3 ≤ k"),
    ("Does line 5 hold for n ≥ 4?", "n ≥ 4"),
    ("Is ⌈(2+1)/3⌉ at least 2?", "⌈(2+1)/3⌉"),  # an expression the student never wrote
    ("Is n > 2 enough?", "n > 2"),
])
def test_critic_catches_new_maths(text, leak):
    problems = _demo_with(1, text)
    assert "new_maths" in _rules(problems) and any(leak in p for p in problems), problems


def test_critic_catches_corrected_line_in_false_step():
    s = slip()
    st = step(s, 9)
    base = tutor.template_ladder(st, s)
    for bad in ["Compare with ½(3k²+5k+3)?", "Is 3k²+5k+2 = 3k²+6k+2?", "Did you mean ½(3k²+5k+2) = ½(3k²+5k+2)?"]:
        problems = tutor.critique([base[0], bad, base[2]], st, s)
        assert "new_maths" in _rules(problems), (bad, problems)
    x = x_squared()
    problems = tutor.critique(["Look at line 2.", "Is x(x − 1) zero?", "Try x = 0: what happens?"], step(x, 2), x)
    assert "new_maths" in _rules(problems)


@pytest.mark.parametrize("text", [
    "Try apply_assumption with the bound on n?",
    "Look at Real.logb 2 k on line 5?",
    "Is hc available here?",
    "Does (n : ℕ) matter?",
    "Lean could not prove this. Why?",
    "Is ∀ k, 2 ≤ k true?",
])
def test_critic_catches_lean(text):
    assert "lean" in _rules(_demo_with(1, text)), text


def test_critic_shape_rules():
    d = demo()
    st = step(d, 5)
    good = tutor.template_ladder(st, d)
    assert _rules(tutor.critique(good[:2], st, d)) == {"shape"}
    assert "shape" in _rules(tutor.critique([good[0], "  ", good[2]], st, d))
    assert "shape" in _rules(tutor.critique([good[0], good[0], good[2]], st, d))
    assert "shape" in _rules(tutor.critique([good[0], good[1] + " Why?" * 80, good[2]], st, d))
    assert "question" in _rules(tutor.critique([good[0], good[1], "Try n = 2: the left side is 1."], st, d))
    assert "evidence" in _rules(tutor.critique([good[0], good[1], "Which values of n does it cover?"], st, d))
    early = tutor.critique(["Try n = 2 in line 5.", good[1], good[2]], st, d)
    assert "evidence" in _rules(early) and "too early" in " ".join(early)


def test_evidence_must_show_the_values():
    """Live qwen3:8b ladders that passed before this rule: the failing case named, but no evidence shown."""
    s = slip()
    live = ["Look at line 9 and how it connects to the previous lines.",
            "Did you simplify the expression in line 8 to get line 9?",
            "Try substituting k = 1 into line 7: = ½(3k²−k+6k+2). What value do you get?"]
    problems = tutor.critique(live, step(s, 9), s)
    assert any("the value 5" in p and "the value 5.5" in p for p in problems), problems
    live[2] = "Try k = 1: the left side is 5 but the right side is 5.5. Which term makes the difference?"
    assert tutor.critique(live, step(s, 9), s) == []
    d = demo()
    weak = ["Look at line 5 and the induction hypothesis you stated in line 2.",
            "Does the induction hypothesis apply to all values of k up to n, or only under certain conditions?",
            "Try n = 2 by hand: what is T(n+1) and what does the induction hypothesis say about T(k)?"]
    assert "evidence" in _rules(tutor.critique(weak, step(d, 5), d))


def test_quotes_of_the_proof_are_exempt_from_wording_rule():
    r = CheckResult(steps=[
        S(1, "Replace n by n + 1 in T(n) = 2n.", "T(n+1) = 2(n+1)", "not_justified",
          "We could not confirm this follows from the lines above. Add a step explaining why."),
    ])
    st = r.steps[0]
    ok = ["Look at line 1.", "You wrote “Replace n by n + 1 in T(n) = 2n.” What allows that?",
          "We found no value where it fails. What reason would convince a reader?"]
    assert tutor.critique(ok, st, r) == []
    bad = ok[:1] + ["Replace line 1 with something else?"] + ok[2:]
    assert "fix" in _rules(tutor.critique(bad, st, r))


# ------------------------------------------------------------------ adaptation


def test_adaptation_rules():
    assert tutor.adaptation("arithmetic_slip", None) == (False, False)
    p = StudentProfile(mistake_counts={"arithmetic_slip": 1})
    assert tutor.adaptation("arithmetic_slip", p) == (False, False)  # 1 = only this step
    assert tutor.adaptation("arithmetic_slip", p, profile_includes_this_step=False) == (True, False)
    p = StudentProfile(mistake_counts={"arithmetic_slip": 2}, hints_used_total=8, ladders_started=3)
    assert tutor.adaptation("arithmetic_slip", p) == (True, True)
    assert tutor.adaptation(None, p) == (False, True)
    assert tutor.adaptation("x", StudentProfile(hints_used_total=3, ladders_started=1)) == (False, False)


def test_adaptation_changes_the_template():
    d = demo()
    st = step(d, 5)
    plain = tutor.template_ladder(st, d)
    repeat = tutor.template_ladder(st, d, StudentProfile(mistake_counts={"hypothesis_out_of_range": 2}))
    concrete = tutor.template_ladder(st, d, StudentProfile(hints_used_total=9, ladders_started=3))
    assert repeat[0] != plain[0] and "before" in repeat[0] and "by hand" in repeat[0]
    assert concrete[0] != plain[0] and concrete[1] != plain[1]
    assert repeat[2] == plain[2] == concrete[2]


# ------------------------------------------------------------------ make_hints, with a fake model


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, model, messages, **kw):
        self.calls.append((messages, kw))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return llm.LLMReply(text=json.dumps(r) if isinstance(r, dict) else r, seconds=0.1,
                            prompt_tokens=300, output_tokens=90)


GOOD = {"look": "Look at line 5 and the hypothesis it uses from line 2.",
        "check": "Which values of k does line 2 cover? Is k = ⌈(n+1)/3⌉ always one of them?",
        "evidence": "Try n = 2: the left side is 1 but the right side is 0. Which n does your step really cover?"}
LEAKY = dict(GOOD, check="Add a base case for n = 3.")


def test_make_hints_accepts_a_good_model_ladder(monkeypatch):
    fake = FakeModel([GOOD])
    monkeypatch.setattr(llm, "chat", fake)
    trace = []
    lad = tutor.make_hints(step(demo(), 5), demo(), mode="model", trace=trace)
    assert lad.source == "model" and lad.critic_rejections == 0 and lad.hints[0] == GOOD["look"]
    assert fake.calls[0][1]["role"] == "tutor" and fake.calls[0][1]["format"]["required"] == ["look", "check", "evidence"]
    assert trace[0]["problems"] == [] and trace[0]["output_tokens"] == 90


def test_make_hints_says_repeat_in_code(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeModel([GOOD]))
    p = StudentProfile(mistake_counts={"hypothesis_out_of_range": 2})
    lad = tutor.make_hints(step(demo(), 5), demo(), p, mode="model")
    assert lad.source == "model" and lad.hints[0].startswith("Pattern spotted:") and GOOD["look"] in lad.hints[0]


def test_make_hints_regenerates_with_feedback_then_accepts(monkeypatch):
    fake = FakeModel([LEAKY, "not json", GOOD])
    monkeypatch.setattr(llm, "chat", fake)
    lad = tutor.make_hints(step(demo(), 5), demo(), mode="model")
    assert lad.source == "model" and lad.critic_rejections == 2
    second = fake.calls[1][0][-1]["content"]
    assert "rejected" in second and "Add a base case" in second and 'do not write "n = 3"' in second
    assert fake.calls[1][1]["options"]["temperature"] > 0


def test_make_hints_falls_back_to_template_after_three_rejections(monkeypatch):
    fake = FakeModel([LEAKY, LEAKY, LEAKY, GOOD])
    monkeypatch.setattr(llm, "chat", fake)
    d = demo()
    lad = tutor.make_hints(step(d, 5), d, mode="model")
    assert lad.source == "template" and lad.critic_rejections == 3 and len(fake.calls) == 3
    assert lad.hints == tutor.template_ladder(step(d, 5), d)


def test_make_hints_model_down_uses_template(monkeypatch):
    fake = FakeModel([llm.LLMError("down")])
    monkeypatch.setattr(llm, "chat", fake)
    lad = tutor.make_hints(step(demo(), 5), demo(), mode="model")
    assert lad.source == "template" and lad.critic_rejections == 0 and len(fake.calls) == 1


def test_make_hints_template_mode_and_statuses(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeModel([]))  # any call would fail the test
    monkeypatch.setattr(config, "HINTS_MODE", "template")
    d = demo()
    assert tutor.make_hints(step(d, 5), d).source == "template"
    assert tutor.make_hints(step(d, 6), d, mode="model").source == "template"  # depends_on: template only
    for n in (1, 2):
        with pytest.raises(ValueError):
            tutor.make_hints(step(d, n), d)


def test_prompt_is_short_and_carries_the_data():
    d = demo()
    msgs = tutor.build_prompt(step(d, 5), d, StudentProfile(mistake_counts={"hypothesis_out_of_range": 2}))
    user = msgs[1]["content"]
    assert "line 2 (the student's assumption)" in user and "line 3" in user and "line 4" in user
    assert "n = 2: left side is 1" in user
    assert "before" not in user and "small case" not in user  # the repeat is said in code, not by the model
    assert "Real.logb" not in user  # the Lean form is never sent
    assert len(msgs[0]["content"]) + len(user) < 2000


# ------------------------------------------------------------------ live model


@pytest.mark.model
@pytest.mark.skipif(not config.MODEL_URL, reason="MODEL_URL not set")
def test_live_ladder_for_demo_step_passes_the_critic():
    d = demo()
    trace = []
    lad = tutor.make_hints(step(d, 5), d, mode="model", trace=trace)
    print(json.dumps({"ladder": lad.model_dump(), "trace": trace}, ensure_ascii=False, indent=1))
    assert tutor.critique(lad.hints, step(d, 5), d) == []
    assert lad.source == "model", trace
    # what the template does well: hint 2 points at the hypothesis's line or its range
    assert re.search(r"line 2|2 ≤ k|k ≥ 2|range", lad.hints[1]), lad.hints
