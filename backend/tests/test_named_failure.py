"""A false line names its failing link: the checker's reason ("at k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3",
plus "exactly 1 more" when the difference is constant) and the hint ladder built from it.

The case behind this (29 Nov): line 4 "= k² + 2k = (k+1)²" lost the + 1 of line 3 "T(k+1) = T(k) + 2k + 1", and
the student was told "left side is 4, right side is 3" on a line with no obvious sides."""

import pytest

from margin import checker, numeric, tutor
from margin.lean_runner import LeanMessage, LeanRun
from margin.schemas import CheckResult, ProofSpec, StepResult, StepSpec, StudentProfile, Variable

# ---------------------------------------------------------------- a fake Lean that prints a real-looking probe


def _blocks(src: str):
    lines = src.split("\n")
    out, start, concl = [], None, None
    for n, line in enumerate(lines, 1):
        if line.startswith("example"):
            start = n
        elif line.startswith("    : ") and start:
            concl = line[6:]
        elif line.startswith("    := by ") and start:
            out.append((n, concl, line[10:]))
            start = None
    return out


def fake_lean(probe: str, passing: set[str]):
    """Lean stand-in: the probe prints `probe`; an example passes when its conclusion is in `passing`."""
    def run(src, timeout=0):
        msgs = []
        for line, concl, proof in _blocks(src):
            if proof.startswith('fail "MARGIN:probe"'):
                msgs.append(LeanMessage("error", line, 0, "MARGIN:probe\n" + probe + "\n⊢ False"))
            elif concl in passing:
                msgs.append(LeanMessage("information", line, 0, "MARGIN:ring"))
            else:
                msgs.append(LeanMessage("error", line, 0, "MARGIN:none"))
        return LeanRun(exit_code=1, messages=msgs)
    return run


T_BINDERS = ("(T : ℕ → ℝ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 1 ≤ m → T (m + 1) = T m + 2 * m + 1) "
             "(k : ℕ) (hk : 1 ≤ k)")
T_PROBE = ("T : ℕ → ℝ\nhT1 : T (1 : ℕ) = (1 : ℝ)\n"
           "hT : ∀ (m : ℕ), (1 : ℕ) ≤ m → T (m + (1 : ℕ)) = T m + (2 : ℝ) * (↑m : ℝ) + (1 : ℝ)\n"
           "k : ℕ\nhk : (1 : ℕ) ≤ k\n"
           "step1 : T (1 : ℕ) = (1 : ℝ)\n"
           "step2 : T k = (↑k : ℝ) ^ (2 : ℕ)\n"
           "step3 : T (k + (1 : ℕ)) = T k + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ)\n")


def t_spec(line4_lean: str, line4_text: str, line4_readback: str, probe4: str):
    spec = ProofSpec(binders=T_BINDERS, variables=[Variable(name="k", type="nat", min=1)], steps=[
        StepSpec(step=1, student_line="Base: T(1) = 1", readback="T(1) = 1", kind="claim", lean="T 1 = 1"),
        StepSpec(step=2, student_line="Assume T(k) = k² for some k ≥ 1", readback="Assumed: T(k) = k²",
                 kind="assumption", lean="T k = k ^ 2"),
        StepSpec(step=3, student_line="Now, T(k+1) = T(k) + 2k + 1", readback="T(k + 1) = T(k) + 2·k + 1",
                 kind="claim", lean="T (k + 1) = T k + 2 * k + 1"),
        StepSpec(step=4, student_line=line4_text, readback=line4_readback, kind="claim", lean=line4_lean),
        StepSpec(step=5, student_line="Q.E.D", readback="No claim to check.", kind="note", lean=None),
    ])
    passing = {"T 1 = 1", "T (k + 1) = T k + 2 * k + 1"}
    return spec, fake_lean(T_PROBE + "step4 : " + probe4, passing)


SLIP_LEAN = "T k + 2 * k + 1 = (k : ℝ) ^ 2 + 2 * k ∧ (k : ℝ) ^ 2 + 2 * k = ((k : ℝ) + 1) ^ 2"
SLIP_PROBE = ("T k + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) = (↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ) * (↑k : ℝ) ∧ "
              "(↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ) * (↑k : ℝ) = ((↑k : ℝ) + (1 : ℝ)) ^ (2 : ℕ)")
SLIP_READBACK = "T(k) + 2·k + 1 = k² + 2·k, and k² + 2·k = (k + 1)²"
SLIP_REASON = ("This does not hold: at k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. For every k we tried, "
               "T(k) + 2k + 1 is exactly 1 more than k² + 2k.")


def check(monkeypatch, *args) -> CheckResult:
    spec, run = t_spec(*args)
    monkeypatch.setattr(checker, "run_lean", run)
    return checker.check_proof(spec)


# ---------------------------------------------------------------- the checker names the failing link


def test_slip_reason_names_the_link_and_the_constant_difference(monkeypatch):
    r = check(monkeypatch, SLIP_LEAN, "= k² + 2k = (k+1)²", SLIP_READBACK, SLIP_PROBE)
    s4 = r.steps[3]
    assert s4.status == "false"
    assert s4.counterexample == "k = 1: left side is 4, right side is 3"  # format unchanged (docs/api.md)
    assert s4.reason == SLIP_REASON
    assert [s.status for s in r.steps] == ["verified", "assumption", "verified", "false", "note"]


def test_first_failing_link_is_named_even_when_a_later_link_fails_earlier(monkeypatch):
    """Link 1 (T(k) + 2k + 1 = k² + 2k + 1 + ⌊…⌋, wrong only from k = 3) comes first in the line; link 2 is
    wrong from k = 1. The first link is the one named, with its own counterexample."""
    lean = "T k + 2 * k + 1 = (k : ℝ) ^ 2 + 2 * k + 1 + (k / 3 : ℕ) ∧ (k : ℝ) ^ 2 = (k : ℝ) + 5"
    probe = ("T k + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) = (↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) + "
             "(↑(k / (3 : ℕ)) : ℝ) ∧ (↑k : ℝ) ^ (2 : ℕ) = (↑k : ℝ) + (5 : ℝ)")
    r = check(monkeypatch, lean, "= k² + 2k + 1 + ⌊k/3⌋, and k² = k + 5",
              "T(k) + 2·k + 1 = k² + 2·k + 1 + ⌊k/3⌋, and k² = k + 5", probe)
    s4 = r.steps[3]
    assert s4.status == "false"
    assert s4.counterexample == "k = 3: left side is 16, right side is 17"
    assert s4.reason == "This does not hold: at k = 3, T(k) + 2k + 1 is 16 but k² + 2k + 1 + ⌊k/3⌋ is 17."


def test_second_link_named_when_the_first_holds(monkeypatch):
    lean = "T k + 2 * k + 1 = (k : ℝ) ^ 2 + 2 * k + 1 ∧ (k : ℝ) ^ 2 + 2 * k + 1 = ((k : ℝ) + 1) ^ 2 + k"
    probe = ("T k + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) = (↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) ∧ "
             "(↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) = ((↑k : ℝ) + (1 : ℝ)) ^ (2 : ℕ) + (↑k : ℝ)")
    r = check(monkeypatch, lean, "= k² + 2k + 1 = (k+1)² + k",
              "T(k) + 2·k + 1 = k² + 2·k + 1, and k² + 2·k + 1 = (k + 1)² + k", probe)
    s4 = r.steps[3]
    assert s4.counterexample == "k = 1: left side is 4, right side is 5"
    assert s4.reason == ("This does not hold: at k = 1, k² + 2k + 1 is 4 but (k + 1)² + k is 5. For every k we "
                         "tried, k² + 2k + 1 is exactly k less than (k + 1)² + k.")


def test_no_pattern_when_the_difference_varies(monkeypatch):
    lean = "T k + 2 * k + 1 = 2 * (k : ℝ) ^ 2 + 2"
    probe = "T k + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) = (2 : ℝ) * (↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ)"
    r = check(monkeypatch, lean, "= 2k² + 2", "T(k) + 2·k + 1 = 2·k² + 2", probe)
    s4 = r.steps[3]
    assert s4.reason == "This does not hold: at k = 2, T(k) + 2k + 1 is 9 but 2k² + 2 is 10."
    assert s4.counterexample == "k = 2: left side is 9, right side is 10"


def test_readback_that_does_not_match_falls_back_to_the_lean_rendering(monkeypatch):
    r = check(monkeypatch, SLIP_LEAN, "= k² + 2k = (k+1)²", "line 4 as the model described it", SLIP_PROBE)
    assert r.steps[3].reason == SLIP_REASON


def test_a_side_that_is_a_number_is_not_named(monkeypatch):
    r = check(monkeypatch, "T k = (k : ℝ) ^ 2 + 1", "T(k) = k² + 1", "T(k) = k² + 1",
              "T k = (↑k : ℝ) ^ (2 : ℕ) + (1 : ℝ)")
    assert r.steps[3].reason == "This does not hold: at k = 1, T(k) is 1 but k² + 1 is 2. For every k we tried, " \
                                "T(k) is exactly 1 less than k² + 1."
    r = check(monkeypatch, "T k + 1 = 7", "T(k) + 1 = 7", "T(k) + 1 = 7", "T k + (1 : ℝ) = (7 : ℝ)")
    assert r.steps[3].reason == "This does not hold: k = 1: left side is 2, right side is 7."


def test_inequality_is_named_without_a_pattern(monkeypatch):
    r = check(monkeypatch, "T k + 2 * k + 1 ≤ (k : ℝ) ^ 2 + 2 * k", "≤ k² + 2k", "T(k) + 2·k + 1 ≤ k² + 2·k",
              "T k + (2 : ℝ) * (↑k : ℝ) + (1 : ℝ) ≤ (↑k : ℝ) ^ (2 : ℕ) + (2 : ℝ) * (↑k : ℝ)")
    s4 = r.steps[3]
    assert s4.reason == "This does not hold: at k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3."
    h = tutor.template_ladder(s4, r)
    assert tutor.critique(h, s4, r) == [] and tutor.classify_mistake(s4) == "wrong_inequality"
    assert h[2] == "At k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. Which step of your reasoning fails at that value?"


def test_missing_condition_wording_is_untouched():
    assert checker.reason_for("missing_condition", passes_with="n >= 3",
                              counterexample="n = 2: left side is 1, right side is 0") == \
        "This only holds when n ≥ 3. For example it fails at n = 2: left side is 1, right side is 0."


# ---------------------------------------------------------------- pure helpers


def P(pairs, var="k"):
    return [({var: x}, a, b) for x, a, b in pairs]


def test_difference_pattern_constant():
    pts = P([(k, k * k + 2 * k + 1, k * k + 2 * k) for k in range(1, 6)])
    assert checker.difference_pattern(pts, {"k": "nat"}) == ("k", "1", "more")
    pts = P([(k, float(k), k + 2.5) for k in range(0, 5)])
    assert checker.difference_pattern(pts, {"k": "real"}) == ("k", "2.5", "less")
    two = [({"a": a, "b": b}, a + b + 3, a + b) for a in range(3) for b in range(2)]
    assert checker.difference_pattern(two, {"a": "int", "b": "int"}) == ("case", "3", "more")


def test_difference_pattern_multiple_of_the_variable():
    pts = P([(k, (3 * k * k + 5 * k + 2) / 2, (3 * k * k + 6 * k + 2) / 2) for k in range(1, 6)])
    assert checker.difference_pattern(pts, {"k": "nat"}) == ("k", "k/2", "less")
    pts = P([(n, 3 * n + 1, n + 1) for n in range(0, 6)], "n")
    assert checker.difference_pattern(pts, {"n": "nat"}) == ("n", "2n", "more")


@pytest.mark.parametrize("pts,own", [
    (P([(k, k * k, k) for k in range(0, 6)]), {"k": "nat"}),  # k² − k: neither constant nor a multiple of k
    (P([(k, k + 1, k + 1) for k in range(0, 6)]), {"k": "nat"}),  # no difference at all
    (P([(k, k + 1, k) for k in range(0, 2)]), {"k": "nat"}),  # too few values
    (P([(k, k + 0.6931471805599453, k) for k in range(0, 5)]), {"k": "real"}),  # not a simple number
    (P([(k, 2 * k, k) for k in range(-2, 3)]), {"k": "int"}),  # a multiple, but k can be negative
])
def test_difference_pattern_none(pts, own):
    assert checker.difference_pattern(pts, own) is None


def test_reason_round_trip_and_rejects():
    nf = checker.NamedFailure("k = 1", "T(k) + 2k + 1", "4", "k² + 2k", "3", "k", "1", "more")
    cx = "k = 1: left side is 4, right side is 3"
    assert checker.parse_false_reason(nf.reason(), cx) == nf
    plain = checker.NamedFailure("a = 0, b = -1", "a + b", "-1", "a·b", "0")
    assert checker.parse_false_reason(plain.reason(), "a = 0, b = -1: left side is -1, right side is 0") == plain
    assert checker.parse_false_reason(nf.reason(), "k = 1: left side is 5, right side is 3") is None  # values
    assert checker.parse_false_reason(nf.reason(), "k = 2: left side is 4, right side is 3") is None  # case
    assert checker.parse_false_reason("This does not hold: k = 1: left side is 4, right side is 3.", cx) is None
    assert checker.parse_false_reason("Accepted by your TA: fine.", cx) is None
    assert checker.parse_false_reason(nf.reason(), None) is None
    same = checker.NamedFailure("x = 1", "x²", "1", "x", "1")  # x² > x fails where the two are equal
    assert same.reason() == "This does not hold: at x = 1, x² and x are both 1."
    assert checker.parse_false_reason(same.reason(), "x = 1: left side is 1, right side is 1") == same


def test_readback_links_and_pretty():
    assert checker.readback_links(SLIP_READBACK) == [("T(k) + 2·k + 1", "=", "k² + 2·k"),
                                                     ("k² + 2·k", "=", "(k + 1)²")]
    assert checker.readback_links("For n ≥ 2: a ≤ b = c") == [("a", "≤", "b"), ("b", "=", "c")]
    assert checker.readback_links("(n+1)(n+2) is even") is None
    assert checker.pretty_expr("T(k) + 2·k + 1") == "T(k) + 2k + 1"
    assert checker.pretty_expr("(k² + 2·(k + 1))") == "k² + 2(k + 1)"
    assert checker.pretty_expr("(k + 1)·(k + 2)") == "(k + 1)·(k + 2)"


def test_sample_sides_respects_the_facts():
    hyps, _ = numeric.parse_context("n m : ℕ\n⊢ False")
    model, _ = numeric.build_model(hyps)
    fact = numeric.parse_lean("n * (n + (1 : ℕ)) = (2 : ℕ) * m")
    cmp = numeric.parse_lean("(n + (1 : ℕ)) * (n + (2 : ℕ)) = n * (n + (1 : ℕ)) + (2 : ℕ) * n")
    pts = numeric.sample_sides(model, [numeric.Var("n", "nat"), numeric.Var("m", "nat")], cmp, [fact])
    assert len(pts) >= 5 and all(env["n"] * (env["n"] + 1) == 2 * env["m"] for env, _, _ in pts)
    assert {a - b for _, a, b in pts} == {2}


# ---------------------------------------------------------------- the hint ladder


def S(n, line, rb, status, reason, **kw):
    return StepResult(step=n, student_line=line, readback=rb, status=status, reason=reason, **kw)


def slip_result(reason=SLIP_REASON, cx="k = 1: left side is 4, right side is 3") -> CheckResult:
    return CheckResult(steps=[
        S(1, "Base: T(1) = 1 = 1²", "T(1) = 1, and 1 = 1²", "verified", "Uses the definition, and its conditions hold."),
        S(2, "Assume T(k) = k² for some k ≥ 1", "Assumed: T(k) = k²", "assumption",
          "This is your assumption. It is taken as given."),
        S(3, "Now, T(k+1) = T(k) + 2k + 1", "T(k + 1) = T(k) + 2·k + 1", "verified",
          "Uses the definition, and its conditions hold."),
        S(4, "= k² + 2k = (k+1)²", SLIP_READBACK, "false", reason, counterexample=cx),
        S(5, "Q.E.D", "No claim to check.", "note", "No claim to check on this line."),
    ], reaches_claim=True)


CONSEC_REASON = ("This does not hold: at n = 0, (n+1)(n+2) is 2 but n(n+1) + 2n is 0. For every n we tried, "
                 "(n+1)(n+2) is exactly 2 more than n(n+1) + 2n.")


def consecutive_result(reason=CONSEC_REASON) -> CheckResult:
    return CheckResult(steps=[
        S(1, "Base case: 0·1 = 0 = 2·0, which is even.", "0·1 = 0 and 0 = 2·0", "verified", "Arithmetic."),
        S(2, "Assume n(n+1) = 2m for some m.", "n(n+1) = 2m", "assumption",
          "This is your assumption. It is taken as given."),
        S(3, "Then (n+1)(n+2) = n(n+1) + 2n", "(n+1)(n+2) = n(n+1) + 2n", "false", reason,
          counterexample="n = 0: left side is 2, right side is 0"),
        S(4, "= 2m + 2n", "n(n+1) + 2n = 2m + 2n", "verified", "Arithmetic."),
    ], reaches_claim=False)


def chain_result() -> CheckResult:
    """The slip inside one line: a = b = c where the second link is wrong and does not continue line 1."""
    return CheckResult(steps=[
        S(1, "Assume T(k) = k²", "Assumed: T(k) = k²", "assumption", "This is your assumption. It is taken as given."),
        S(2, "T(k) + 2k + 1 = k² + 2k + 1 = (k+1)² + k", "T(k) + 2·k + 1 = k² + 2·k + 1, and k² + 2·k + 1 = (k + 1)² + k",
          "false", "This does not hold: at k = 1, k² + 2k + 1 is 4 but (k + 1)² + k is 5. For every k we tried, "
                   "k² + 2k + 1 is exactly k less than (k + 1)² + k.",
          counterexample="k = 1: left side is 4, right side is 5"),
    ])


def ladder(r: CheckResult, n: int, profile=None) -> list[str]:
    st = next(s for s in r.steps if s.step == n)
    h = tutor.template_ladder(st, r, profile)
    assert tutor.critique(h, st, r) == [], h
    assert h != tutor._generic_hints(tutor._context(st, r, profile, True)), "fell back to the generic ladder"
    return h


def test_slip_ladder_points_at_the_step_between_line_3_and_line_4():
    h = ladder(slip_result(), 4)
    assert h[0] == ("Line 4 rewrites the right-hand side of line 3. Check that every term made it across unchanged, "
                    "and that nothing new appeared.")
    assert h[1] == ("In line 4, T(k) + 2k + 1 became k² + 2k. Put in what line 2 says about T(k), then count the "
                    "terms before and after.")
    assert h[2].startswith("At k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. For every k we tried, T(k) + 2k + 1 is "
                           "exactly 1 more than k² + 2k.") and h[2].endswith("?")
    early = h[0] + h[1]
    for leak in ("k = 1", "is 4", "is 3", "exactly", "more than"):
        assert leak not in early, leak
    for fix in ("k² + 2k + 1", "the + 1", "dropped", "missing", "lost"):
        assert fix not in " ".join(h), fix


@pytest.mark.parametrize("profile", [StudentProfile(mistake_counts={"arithmetic_slip": 3}),
                                     StudentProfile(hints_used_total=9, ladders_started=3)])
def test_adapted_slip_ladders_pass_the_critic(profile):
    for r, n in ((slip_result(), 4), (consecutive_result(), 3), (chain_result(), 2)):
        h = ladder(r, n, profile)
        assert "exactly" not in h[0] + h[1]


def test_single_relation_ladder():
    h = ladder(consecutive_result(), 3)
    assert h[0] == "Look again at line 3: are its two sides really equal?"
    assert "(n+1)(n+2)" in h[1] and "n(n+1) + 2n" in h[1] and "n = 0" not in h[1]
    assert "exactly 2 more" in h[2] and "n = 0" in h[2]


def test_link_inside_the_line_ladder():
    h = ladder(chain_result(), 2)
    assert "more than one claim" in h[0] and "line 1" not in h[0]
    assert h[1].startswith("In line 2, k² + 2k + 1 became (k + 1)² + k.")
    assert "exactly k less" in h[2] and "grows with k" in h[2]


def test_no_pattern_ladder_still_names_the_expressions():
    r = slip_result("This does not hold: at k = 2, T(k) + 2k + 1 is 9 but 2k² + 2 is 10.",
                    "k = 2: left side is 9, right side is 10")
    r.steps[3].readback = "T(k) + 2·k + 1 = 2·k² + 2"
    r.steps[3].student_line = "= 2k² + 2"
    h = ladder(r, 4)
    assert "rewrites the right-hand side of line 3" in h[0]
    assert h[2] == "At k = 2, T(k) + 2k + 1 is 9 but 2k² + 2 is 10. Which term accounts for the difference?"


def test_inequality_named_evidence():
    r = CheckResult(steps=[
        S(1, "Then 2ⁿ ≥ n².", "2ⁿ ≥ n²", "false", "This does not hold: at n = 3, 2ⁿ is 8 but n² is 9.",
          counterexample="n = 3: left side is 8, right side is 9"),
    ])
    h = ladder(r, 1)
    assert h[2] == "At n = 3, 2ⁿ is 8 but n² is 9. Which step of your reasoning fails at that value?"


def test_old_reason_keeps_the_old_ladder():
    """A session checked before this change (or any reason not in the named form) gets the ladder it had."""
    r = slip_result("This does not hold: k = 1: left side is 4, right side is 3.")
    h = ladder(r, 4)
    assert h == ["Compare line 4 with line 3: something changed between them that should not have.",
                 "Work out each side of line 4 separately, term by term. Which term is different on the two sides?",
                 "Try k = 1: the left side is 4 but the right side is 3. Which term accounts for the difference?"]


# ---------------------------------------------------------------- the critic still guards the fix


def _rules(problems):
    return {p.split(":")[0] for p in problems}


@pytest.mark.parametrize("i,text,rule", [
    (1, "Is T(k) + 2k + 1 equal to k² + 2k + 1?", "new_maths"),  # the corrected expression
    (1, "Line 4 should read k² + 2k + 1 = (k+1)².", "fix"),
    (2, "At k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. You dropped the + 1, didn't you?", "fix"),
    (2, "At k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. The +1 went missing: where?", "fix"),
    (1, "Did you forget the 1 when you substituted?", "fix"),
    (1, "In line 4 the 1 is missing. Can you see where it went?", "fix"),
    (1, "Is there an extra 2k in line 4?", "fix"),
    (0, "T(k) + 2k + 1 is exactly 1 more than k² + 2k. Why?", "evidence"),  # the size of the gap, too early
    (1, "The two differ by 1. Which term?", "evidence"),
])
def test_critic_rejects_the_fix_and_early_evidence(i, text, rule):
    r = slip_result()
    st = r.steps[3]
    h = tutor.template_ladder(st, r)
    h[i] = text
    assert rule in _rules(tutor.critique(h, st, r)), (text, tutor.critique(h, st, r))


@pytest.mark.parametrize("i,text", [
    (0, "Did a term get lost between line 3 and line 4?"),
    (1, "Which term of line 3 is missing from line 4?"),
    (1, "Is anything missing from T(k) + 2k + 1 by the time you reach k² + 2k?"),
    (2, "At k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. The difference is exactly 1 every time. What could cause "
        "that?"),
])
def test_critic_allows_pointing_without_naming(i, text):
    r = slip_result()
    st = r.steps[3]
    h = tutor.template_ladder(st, r)
    h[i] = text
    assert tutor.critique(h, st, r) == []
