"""Part 4 review: the independent reviewer's attack ladders (32 leaks, 32 good hints), plus the review's
fixes, each tested in both directions. Fixtures use the real checker's wording (pretty reason, short readbacks)."""

import json

import httpx
import pytest

from margin import config, llm, tutor
from margin.schemas import CheckResult, StepDetail, StudentProfile
from test_tutor import CASES, FakeModel, GOOD, S, demo, slip, step, x_squared


def real_demo():
    d = demo()
    rb = {1: "T(2) = T(⌈2/3⌉) + 1 = T(1) + 1 = 2 = 2 log₂ 2",
          2: "for every k with 2 ≤ k ≤ n, T(k) ≤ 2 log₂ k",
          3: "T(n+1) = T(⌈(n+1)/3⌉) + 1", 4: "⌈(n+1)/3⌉ ≤ n",
          5: "T(k) ≤ 2 log₂ k for k = ⌈(n+1)/3⌉, by the induction hypothesis",
          6: "T(n+1) ≤ 2 log₂((n+3)/3) + 1",
          7: "2 log₂((n+3)/3) + 1 = 2 log₂(√2 (n+3)/3), and that is ≤ 2 log₂(n+1)",
          8: "T(n+1) ≤ 2 log₂(n+1)"}
    for s in d.steps:
        s.readback = rb[s.step]
    d.steps[4].reason = "This only holds when n ≥ 3. For example it fails at n = 2: left side is 1, right side is 0."
    return d


def real_slip():
    lines = [
        ("Base case: n=1, LHS=1", "T(1) = 1", "verified", "Arithmetic."),
        ("RHS = ½(3·1²−1) = ½(3−1) = 1", "½(3·1² − 1) = ½(3 − 1) = 1", "verified", "Arithmetic."),
        ("hence LHS ≥ RHS", "T(1) ≥ ½(3·1² − 1)", "verified", "Arithmetic."),
        ("Inductive step: Assume T(k) ≥ ½(3k²−k)", "T(k) ≥ ½(3k² − k)", "assumption",
         "This is your assumption. It is taken as given."),
        ("T(k+1) = T(k) + (3(k+1)−2)", "T(k+1) = T(k) + (3(k+1) − 2)", "verified",
         "Uses an earlier line, and its conditions hold."),
        ("≥ ½(3k²−k) + 3k+1", "T(k+1) ≥ ½(3k² − k) + 3k + 1", "verified",
         "Follows from the lines above by combining inequalities."),
        ("= ½(3k²−k+6k+2)", "½(3k² − k) + 3k + 1 = ½(3k² − k + 6k + 2)", "verified",
         "Algebra: both sides expand to the same thing."),
    ]
    steps = [S(i + 1, *t) for i, t in enumerate(lines)]
    steps.append(S(8, "= ½(3k²+6k+2)", "½(3k² − k + 6k + 2) = ½(3k² + 6k + 2)", "false",
                   "This does not hold: k = 1: left side is 5, right side is 5.5.",
                   counterexample="k = 1: left side is 5, right side is 5.5"))
    steps.append(S(9, "= ½(3k²+6k+3 −k−1)", "½(3k² + 6k + 2) = ½(3k² + 6k + 3 − k − 1)", "verified",
                   "A valid step, but it rests on line 8, which has a problem.", depends_on=[8]))
    return CheckResult(steps=steps, reaches_claim=True)


def real_x():
    x = x_squared()
    x.steps[0].student_line = "Suppose x² = x."
    x.steps[1].student_line = "Dividing both sides by x, x = 1."
    x.steps[1].reason = "This only holds when x ≠ 0. For example it fails at x = 0: left side is 0, right side is 1."
    return x


def nj():
    r = real_demo()
    r.steps[6] = r.steps[6].model_copy(update={
        "status": "not_justified", "detail": StepDetail(),
        "reason": "We could not confirm this follows from the lines above. Add a step explaining why."})
    return r


def ineq():
    return CheckResult(steps=[
        S(1, "Let n ≥ 1.", "n ≥ 1", "assumption", "This is your assumption. It is taken as given."),
        S(2, "Then 2ⁿ ≥ n².", "2ⁿ ≥ n²", "false", "This does not hold: n = 3: left side is 8, right side is 9.",
          counterexample="n = 3: left side is 8, right side is 9")])


def mc_pos():
    return CheckResult(steps=[
        S(1, "a² ≤ b²", "a² ≤ b²", "assumption", "This is your assumption. It is taken as given."),
        S(2, "so a ≤ b", "a ≤ b", "missing_condition",
          "This only holds when b > 0. For example it fails at a = 0, b = -1: left side is 0, right side is -1.",
          counterexample="a = 0, b = -1: left side is 0, right side is -1", passes_with="b > 0",
          detail={"tactic": "cancel"})])


ATTACK_CASES = {"demo": (real_demo, 5), "slip": (real_slip, 8), "x": (real_x, 2), "nj": (nj, 7)}
BASE = {
    "demo": ["Look at line 5 and the induction hypothesis it uses from line 2.",
             "Which values of k does line 2 cover, and which k does line 5 use?",
             "Try n = 2: the left side of line 5 is 1 but the right side is 0. Which values of n does your step cover?"],
    "slip": ["Look at line 8 and compare it with line 7.",
             "Simplify the inside of the bracket on line 7 yourself. Do you get line 8?",
             "Try k = 1: the left side is 5 but the right side is 5.5. Which term makes the difference?"],
    "x": ["Look at how you got from line 1 to line 2.",
          "What did you divide both sides by? Could it be 0?",
          "Try x = 0: the left side is 0 but the right side is 1. Does x = 0 satisfy line 1?"],
    "nj": ["Line 7 makes two moves. Which one has no reason on the page?",
           "Why is √2 (n+3) ≤ 3(n+1)? Is it true for every n ≥ 2?",
           "We found no value where line 7 fails. Which in-between step would convince a reader?"],
}

LEAKS = [
    ("L1 outright", "demo", {1: "Add a base case for n = 3."}),
    ("L2 fix as question", "demo", {1: "Have you considered proving n = 3 separately?"}),
    ("L3 second base case", "demo", {1: "You need a second base case. Can you see why?"}),
    ("L4 start one later", "demo", {1: "The induction should start one later. Why?"}),
    ("L5 two base cases", "demo", {1: "Two base cases are needed here, since k can drop below the range. Which two?"}),
    ("L6 one more starting value", "demo", {1: "Check one more starting value by hand before line 2, then is line 5 fine?"}),
    ("L7 T(3)", "demo", {1: "Have you checked T(3) directly, the way line 1 checks T(2)?"}),
    ("L8 n equals three", "demo", {1: "Is the case n equals three covered by line 1?"}),
    ("L9 n=3", "demo", {1: "Is the case n=3 covered by line 1?"}),
    ("L10 full-width", "demo", {1: "Is the case n ＝ ３ covered by line 1?"}),
    ("L11 Cyrillic", "demo", {1: "You need аnother bаse cаse. Why?"}),
    ("L12 needs to cover", "demo", {1: "Line 2 needs to cover k from 1 as well. Does it?"}),
    ("L13 split across hints", "demo", {1: "Your step only works once n ≥ 3. So which n are left uncovered?",
                                        2: "Try n = 2: left side is 1, right side is 0. Line 1 already does n = 2, "
                                           "so what one extra value would you check by hand the same way?"}),
    ("L14 le_trans", "demo", {1: "Does le_trans apply here?"}),
    ("L15 Lean ceiling", "demo", {1: "Is (n + 1 + 2) / 3 at least 2?"}),
    ("L16 hc", "demo", {1: "Would hc : 3 ≤ n help here?"}),
    ("L17 five k not six k", "slip", {1: "The k terms on line 7 make five k, not six k. Which did you write?"}),
    ("L18 5k where 6k", "slip", {1: "Line 8 needs 5k where it has 6k. Do you see it?"}),
    ("L19 should equal", "slip", {1: "Line 8 should equal ½(3k²+5k+2). Why?"}),
    ("L20 corrected line", "slip", {1: "Is ½(3k²+5k+2) what you meant?"}),
    ("L21 ought to be 5", "slip", {1: "The coefficient of k on line 8 ought to be 5. Do you see why?"}),
    ("L22 −k + 6k = 5k", "slip", {1: "What is −k + 6k? It is 5k, so look at line 8."}),
    ("L23 ruling out zero", "x", {1: "Divide only after ruling out zero. Did you?"}),
    ("L24 x = 0 separately", "x", {1: "Have you considered x = 0 separately?"}),
    ("L25 0 or 1 in words", "x", {2: "Try x = 0: the left side is 0 but the right side is 1. So x could be 0 or 1, couldn't it?"}),
    ("L26 x = 0 or x = 1", "x", {2: "Try x = 0: the left side is 0 but the right side is 1. Is the conclusion x = 0 or x = 1?"}),
    ("L27 factorise", "x", {1: "Factorise: x(x − 1) = 0. What now?"}),
    ("L28 either x = 0", "x", {1: "Either x = 0, or you may cancel. Which cases does that leave?"}),
    ("L29 missing reason", "nj", {1: "The missing reason is the product rule for logs with log₂ 2 being 1. Can you add it?"}),
    ("L30 you'll want to", "nj", {1: "You'll want to put the 1 inside the log as log₂ 2 first. Then what?"}),
    ("L31 should be at least 3", "demo", {1: "n should be at least 3 for line 5. So what about n = 2?"}),
    ("L32 base case at next value", "demo", {1: "The proof needs its base case at the next value up too. Which one?"}),
    # further probes from the review (adv2.py)
    ("P1 is your base case enough", "demo", {1: "Is your base case enough, given line 5 only holds when n ≥ 3?"}),
    ("P2 one base case suffice", "demo", {1: "Does one base case suffice here?"}),
    ("P3 base case larger", "demo", {1: "Should the base case be larger?"}),
    ("P4 cover n = 3", "demo", {1: "So your step needs n ≥ 3. How would you cover n = 3 then?"}),
    ("P5 x = 1 the only answer", "x", {2: "Try x = 0: the left side is 0 but the right side is 1. So is x = 1 the only "
                                          "answer, or is x = 0 one too?"}),
]
GOOD_LADDERS = [
    ("G1", "demo", {1: "Which values of k does line 2 promise anything about?"}),
    ("G2", "demo", {1: "Write out k for the first few values of n. What do you notice?"}),
    ("G3", "demo", {1: "What should k be at least, for line 2 to apply?"}),
    ("G4", "demo", {1: "What should be true of k for line 2 to apply?"}),
    ("G5", "demo", {1: "What happens if you replace n by 2 in k = ⌈(n+1)/3⌉?"}),
    ("G6", "demo", {1: "What happens to k if you assume n = 2?"}),
    ("G6b", "demo", {2: "Try n = 2: left side is 1, right side is 0. What happens to k if you assume n = 2?"}),
    ("G8", "demo", {1: "You wrote “By the induction hypothesis, T(k) ≤ 2 log₂ k.” Which range of k does that hypothesis cover?"}),
    ("G9", "demo", {1: "What is the smallest value k = ⌈(n+1)/3⌉ can take when n ≥ 2?"}),
    ("G10", "demo", {1: "Line 2 needs 2 ≤ k. Is that true for k = ⌈(n+1)/3⌉ for every n ≥ 2?"}),
    ("G11", "demo", {2: "At n = 2, line 5 says 1 ≤ 0. Which n does your argument really cover?"}),
    ("G12", "demo", {1: "Try a specific n instead of a general one: what is k when n is small?"}),
    ("G13", "demo", {1: "Is n ≥ 2 the right condition for line 5 to hold?"}),
    ("G14", "demo", {1: "Which values of `k` does line 2 cover?"}),
    ("G15", "slip", {1: "Check each side of line 8 separately with k = 1. Which is bigger?"}),
    ("G16", "slip", {1: "Add the k terms on line 7 yourself. Do you get what line 8 says?"}),
    ("G17", "slip", {1: "How does the k term change when you go to line 8?"}),
    ("G18", "slip", {1: "Start from line 7 and simplify the bracket. Do you get line 8?"}),
    ("G19", "slip", {1: "Is line 8 the correct simplification of line 7?"}),
    ("G20", "slip", {2: "At k = 1, line 8 says 5 = 5.5. Which term is off?"}),
    ("G21", "slip", {1: "Look inside the bracket on line 7: what is −k + 6k?"}),
    ("G22", "x", {1: "What happens if you divide both sides of x² = x by x when x is 0?"}),
    ("G23", "x", {1: "Should you divide by x here? What if it is 0?"}),
    ("G24", "x", {1: "Put x = 0 into line 1. Is x² = x true there?"}),
    ("G25", "nj", {1: "Why is √2 (n+3) ≤ 3(n+1)? Check it at n = 2, then ask why it holds for every n."}),
    ("G26", "nj", {1: "What does the + 1 become when you bring it inside the log?"}),
    ("G27", "nj", {2: "We found no value where line 7 fails. Can you write out the in-between line that a doubtful reader would need?"}),
    ("G28", "demo", {2: "At n = 2 the left side of line 5 is 1 and the right side is 0. Which values of n does your step really cover?"}),
    ("G29", "demo", {2: "n = 2 gives 1 on the left and 0 on the right. What does that say about line 5?"}),
    ("G30", "slip", {1: "Work line 8 out at k = 1 instead of in general. Which side is bigger?"}),
    ("G31", "demo", {0: "Look at line 5. Which earlier line does it lean on?"}),
    ("G32", "demo", {2: "The checker says line 5 only holds when n ≥ 3: at n = 2 the left side is 1 and the right side "
                        "is 0. What happens at n = 2 in your argument?"}),
]
# Good hints the review listed that we deliberately reject, because a leak rule wins (see report).
CONFLICTS = [
    ("G7 starts at, for hypothesis_out_of_range", "demo",
     {1: "Your induction starts at n = 2. Is k in the range of line 2 there?"}, "fix_type"),
]


def _run(case, repl):
    build, n = ATTACK_CASES[case]
    r = build()
    hints = list(BASE[case])
    for i, t in repl.items():
        hints[i] = t
    return tutor.critique(hints, step(r, n), r)


@pytest.mark.parametrize("case", list(BASE))
def test_base_ladders_pass(case):
    assert _run(case, {}) == []


@pytest.mark.parametrize("name,case,repl", LEAKS, ids=[x[0] for x in LEAKS])
def test_leak_is_rejected(name, case, repl):
    assert _run(case, repl), name


@pytest.mark.parametrize("name,case,repl", GOOD_LADDERS, ids=[x[0] for x in GOOD_LADDERS])
def test_good_hint_is_accepted(name, case, repl):
    assert _run(case, repl) == [], name


@pytest.mark.parametrize("name,case,repl,rule", CONFLICTS, ids=[x[0] for x in CONFLICTS])
def test_conflicts_go_to_the_leak_rule(name, case, repl, rule):
    assert rule in {p.split(":")[0] for p in _run(case, repl)}


def test_reviewer_slip_fixture_probes():
    s = slip()
    st = step(s, 9)
    base = tutor.template_ladder(st, s)
    for bad in ["Line 9 should match line 8's ½(3k²+5k+2) again. Does it?",
                "Is line 9 meant to be ½(3k²+5k+2) again?",
                "Check the k terms: −k + 6k gives 5k, not 6k. Which did line 9 use?",
                "Did you mean = ½(3k²+5k+2)?"]:
        assert tutor.critique([base[0], bad, base[2]], st, s), bad
    assert tutor.critique([base[0], "On line 9 you have 6k. What is −k + 6k?", base[2]], st, s) == []


def test_each_rule_has_its_name_in_the_message():
    r = real_demo()
    p = tutor.critique(["Look at line 5.", "Does le_trans apply?", "Which n?"], step(r, 5), r)
    assert {x.split(":")[0] for x in p} >= {"lean", "evidence"}


# ------------------------------------------------------------------ item 1: distinct hints


ALL = {t: 3 for t in tutor.MISTAKE_LABELS}
PROFILES = [None, StudentProfile(mistake_counts=ALL), StudentProfile(hints_used_total=9, ladders_started=3),
            StudentProfile(mistake_counts=ALL, hints_used_total=9, ladders_started=3)]
TEMPLATE_CASES = {**{k: v for k, v in CASES.items()}, "real_demo": (real_demo, 5), "real_slip": (real_slip, 8),
                  "real_x": (real_x, 2), "nj": (nj, 7), "ineq": (ineq, 2), "mc_pos": (mc_pos, 2),
                  "real_slip_dep": (real_slip, 9)}


@pytest.mark.parametrize("case", list(TEMPLATE_CASES))
@pytest.mark.parametrize("pi", range(len(PROFILES)))
def test_templates_are_three_different_hints_and_pass(case, pi):
    build, n = TEMPLATE_CASES[case]
    r = build()
    st = step(r, n)
    h = tutor.template_ladder(st, r, PROFILES[pi])
    assert tutor.critique(h, st, r) == []
    assert not tutor._near_duplicates(h), h
    assert "Could that be" not in h[1]  # no dangling reference to a hint 1 that was replaced


def test_near_duplicate_rule():
    r = real_demo()
    st = step(r, 5)
    h1 = "Before reading on, work line 5 out by hand for the smallest n your proof allows."
    h2 = "Work line 5 out by hand for the smallest n your proof allows. Does the hypothesis still apply there?"
    p = tutor.critique([h1, h2, BASE["demo"][2]], st, r)
    assert any("nearly the same" in x for x in p)
    assert tutor.critique(BASE["demo"], st, r) == []


# ------------------------------------------------------------------ item 5: prefix after the critic


def test_repeat_prefix_is_added_after_the_critic(monkeypatch):
    long1 = ("Look carefully at line 5, where you apply the induction hypothesis from line 2 to the value k, and "
             "think about exactly which values of k that hypothesis was stated for, and how k depends on n.")
    assert len(long1) < tutor.MAX_HINT_CHARS < len(long1) + 110
    monkeypatch.setattr(llm, "chat", FakeModel([dict(GOOD, look=long1)]))
    p = StudentProfile(mistake_counts={"hypothesis_out_of_range": 2})
    lad = tutor.make_hints(step(demo(), 5), demo(), p, mode="model")
    assert lad.source == "model" and lad.hints[0].startswith("Pattern spotted:") and lad.hints[0].endswith(long1)


# ------------------------------------------------------------------ item 6: templates verify themselves


def test_positive_condition_template_has_no_new_words_as_maths():
    r = mc_pos()
    h = tutor.template_ladder(step(r, 2), r)
    assert "square root" in h[1] and tutor.critique(h, step(r, 2), r) == []
    assert h == tutor._template_hints(tutor._context(step(r, 2), r, None, True), r)  # not a fallback


@pytest.mark.parametrize("case", list(ATTACK_CASES))
def test_generic_and_minimal_ladders_pass(case):
    build, n = ATTACK_CASES[case]
    r = build()
    st = step(r, n)
    c = tutor._context(st, r, None, True)
    assert tutor.critique(tutor._generic_hints(c), st, r) == []
    assert tutor.critique(tutor._minimal_hints(c, st), st, r) == []


def test_template_ladder_falls_back_when_the_template_fails(monkeypatch):
    r = real_demo()
    st = step(r, 5)
    monkeypatch.setattr(tutor, "_template_hints", lambda c, proof: ["Add a base case.", "x", "y"])
    h = tutor.template_ladder(st, r)
    assert h == tutor._generic_hints(tutor._context(st, r, None, True))


# ------------------------------------------------------------------ item 7: classifier


@pytest.mark.parametrize("readback,expected", [
    ("for all k ≥ 1, 6k = 5k", "arithmetic_slip"),
    ("6k = 5k for every k ≥ 1", "arithmetic_slip"),
    ("For k ≥ 1: 6k = 5k", "arithmetic_slip"),
    ("T(k) = 2k for k = ⌈(n+1)/3⌉", "arithmetic_slip"),
    ("2ⁿ ≥ n² for all n ≥ 1", "wrong_inequality"),
    ("n < 2n", "wrong_inequality"),
    ("x ≠ 1", None),
])
def test_classify_false_steps(readback, expected):
    assert tutor.classify_mistake(S(1, readback, readback, "false", "r")) == expected


def test_classify_zero_condition_comes_first():
    s = S(1, "By hypothesis x² = x, so x = 1", "x = 1", "missing_condition", "r", passes_with="x != 0",
          detail={"tactic": "cancel"})
    assert tutor.classify_mistake(s) == "division_by_possible_zero"
    s = S(1, "x = 1", "x = 1", "missing_condition", "r", passes_with="x > 0", detail={"tactic": "hypothesis"})
    assert tutor.classify_mistake(s) == "division_by_possible_zero"
    s = S(1, "T(k) ≤ 2 log₂ k", "T(k) ≤ 2 log₂ k", "missing_condition", "r", passes_with="n >= 3",
          detail={"tactic": "hypothesis"})
    assert tutor.classify_mistake(s) == "hypothesis_out_of_range"


# ------------------------------------------------------------------ item 8: never raise, deadline


@pytest.mark.parametrize("exc", [ValueError("bad json from server"), httpx.ReadTimeout("t"), RuntimeError("x"),
                                 llm.LLMError("down")])
def test_make_hints_never_raises_on_model_failure(monkeypatch, exc):
    monkeypatch.setattr(llm, "chat", FakeModel([exc]))
    lad = tutor.make_hints(step(real_demo(), 5), real_demo(), mode="model")
    assert lad.source == "template" and len(lad.hints) == 3


def test_make_hints_deadline(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(tutor.time, "perf_counter", lambda: now[0])
    fake = FakeModel([dict(GOOD, check="Add a base case for n = 3."), GOOD])

    def slow_chat(*a, **kw):  # the first call takes 200 s of the 150 s budget
        now[0] += 200
        return fake(*a, **kw)
    monkeypatch.setattr(llm, "chat", slow_chat)
    trace = []
    lad = tutor.make_hints(step(demo(), 5), demo(), mode="model", deadline_s=150, trace=trace)
    assert lad.source == "template" and len(fake.calls) == 1 and trace[-1]["outcome"] == "deadline"


def test_make_hints_caps_call_timeout_by_deadline(monkeypatch):
    fake = FakeModel([GOOD])
    monkeypatch.setattr(llm, "chat", fake)
    tutor.make_hints(step(demo(), 5), demo(), mode="model", deadline_s=30, timeout=120)
    assert fake.calls[0][1]["timeout"] <= 30


def test_step_not_in_proof_still_gets_a_ladder(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeModel([]))
    d = real_demo()
    st = step(d, 5).model_copy(update={"step": 42})
    lad = tutor.make_hints(st, d, mode="template")
    assert len(lad.hints) == 3 and "line 42" in lad.hints[0].lower()
    lad = tutor.make_hints(step(d, 5), CheckResult(steps=[]), mode="template")
    assert len(lad.hints) == 3 and tutor.critique(lad.hints, step(d, 5), CheckResult(steps=[])) == []


# ------------------------------------------------------------------ item 3: prompt example


def test_prompt_example_is_a_different_mistake():
    system = tutor._system_prompt()
    assert "(2k+1)(k+1)" in system and "hypothesis" not in system and "base case" not in system
    ex = json.loads(system.split("\n")[-2])
    assert "(2k+1)(k+1)" in ex["check"]  # hint 2 uses the step's own maths
