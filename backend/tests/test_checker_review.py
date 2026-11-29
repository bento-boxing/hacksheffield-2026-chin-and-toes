"""Checker fixes from the review: Lean's failure modes (with a fake runner) and the reviewer's probes (real Lean)."""

import json
import re

import pytest

from margin import checker, config, guard, numeric
from margin.lean_runner import LeanMessage, LeanRun
from margin.schemas import ProofSpec, StepSpec, Variable

HAVE_LEAN = (config.LEAN_DIR / ".lake").exists()
PROOFS = config.FIXTURES_DIR / "proofs"  # read at import: tests/conftest.py points FIXTURES_DIR at a temp dir
lean = pytest.mark.skipif(not HAVE_LEAN, reason="no Lean project (set MARGIN_LEAN_DIR)")


def S(n, kind, lean_text, line=None):
    return StepSpec(step=n, student_line=line or (lean_text or kind), readback=line or (lean_text or kind),
                    kind=kind, lean=lean_text)


# ---------------------------------------------------------------- a fake Lean


def blocks(src: str):
    """[(first line, proof line, conclusion, proof text)] for each example in a generated file."""
    lines = src.split("\n")
    out, start, concl = [], None, None
    for n, line in enumerate(lines, 1):
        if line.startswith("example"):
            start = n
        elif line.startswith("    : ") and start:
            concl = line[6:]
        elif line.startswith("    := by ") and start:
            out.append((start, n, concl, line[10:]))
            start = None
    return out


def fake_lean(decide, exit_code=0, extra=()):
    """A run_lean stand-in: `decide(concl, proof)` returns "pass", "fail" or None (silent)."""
    calls = []

    def run(src, timeout=0):
        calls.append(src)
        msgs = list(extra)
        for start, proof_line, concl, proof in blocks(src):
            if proof.startswith('fail "MARGIN:probe"'):
                msgs.append(LeanMessage("error", proof_line, 0, "MARGIN:probe\n⊢ False"))
                continue
            d = decide(concl, proof)
            if d == "pass":
                msgs.append(LeanMessage("information", proof_line, 0, "MARGIN:norm_num"))
            elif d == "fail":
                msgs.append(LeanMessage("error", proof_line, 0, "MARGIN:none"))
        return LeanRun(exit_code=exit_code if exit_code else (1 if any(m.severity == "error" for m in msgs) else 0),
                       messages=msgs)

    run.calls = calls
    return run


def test_silence_is_never_a_pass(monkeypatch):
    """Lean says nothing about an example (stopped, crashed): that example did not pass."""
    monkeypatch.setattr(checker, "run_lean", fake_lean(lambda c, p: None))
    spec = ProofSpec(binders="(x : ℝ)", steps=[S(1, "claim", "x = x"), S(2, "claim", "x + 0 = x")])
    r = checker.check_proof(spec)
    assert [s.status for s in r.steps] == ["not_justified", "not_justified"]


def test_crash_with_partial_output(monkeypatch):
    """Lean killed after its first message (exit -9): nothing after it may come out verified."""
    def crash(src, timeout=0):
        first = next(b for b in blocks(src) if "margin_auto" in b[3])
        return LeanRun(exit_code=-9, messages=[LeanMessage("information", first[1], 0, "MARGIN:norm_num")])

    monkeypatch.setattr(checker, "run_lean", crash)
    fx = json.loads((PROOFS / "sgt1_theta.json").read_text())
    r = checker.check_proof(ProofSpec(**fx["spec"]))
    assert all(s.status != "verified" for s in r.steps)
    assert r.steps[6].status != "verified"  # the known false line


def test_error_limit_cuts_the_rest(monkeypatch):
    """After Lean's 100-error limit, later examples are silent or half-reported: none of them passes."""
    def limit(src, timeout=0):
        bs = [b for b in blocks(src) if "margin_auto" in b[3]]
        msgs = [LeanMessage("error", bs[0][1], 0, "MARGIN:none"),
                LeanMessage("error", bs[0][1], 0, "maximum number of errors (100) reached, aborting")]
        msgs += [LeanMessage("information", b[1], 0, "MARGIN:ring") for b in bs[1:]]  # traces, errors lost
        return LeanRun(exit_code=1, messages=msgs)

    monkeypatch.setattr(checker, "run_lean", limit)
    spec = ProofSpec(binders="(x : ℝ)", steps=[S(i, "claim", f"x + {i} = {i} + x") for i in range(1, 6)])
    r = checker.check_proof(spec)
    assert all(s.status != "verified" for s in r.steps)


def test_message_on_a_preamble_line_spoils_the_run(monkeypatch):
    """An error in our own macros means nothing in that run can be trusted."""
    monkeypatch.setattr(checker, "run_lean",
                        fake_lean(lambda c, p: "pass", extra=[LeanMessage("error", 3, 0, "unknown tactic")]))
    r = checker.check_proof(ProofSpec(binders="(x : ℝ)", steps=[S(1, "claim", "x = x")]))
    assert r.steps[0].status != "verified"


def test_message_on_an_unmapped_line_is_ignored_but_needs_own_trace(monkeypatch):
    def run(src, timeout=0):
        n_lines = src.count("\n") + 5
        return LeanRun(exit_code=0, messages=[LeanMessage("information", n_lines, 0, "MARGIN:ring")])

    monkeypatch.setattr(checker, "run_lean", run)
    r = checker.check_proof(ProofSpec(binders="(x : ℝ)", steps=[S(1, "claim", "x = x")]))
    assert r.steps[0].status == "not_justified"


def test_trace_plus_error_is_a_failure(monkeypatch):
    def run(src, timeout=0):
        msgs = []
        for start, pl, concl, proof in blocks(src):
            if proof.startswith('fail "MARGIN:probe"'):
                msgs.append(LeanMessage("error", pl, 0, "MARGIN:probe\nx : ℝ\nstep1 : x = (1 : ℝ)\n⊢ False"))
            else:
                msgs += [LeanMessage("information", pl, 0, "MARGIN:ring"), LeanMessage("error", pl, 0, "MARGIN:none")]
        return LeanRun(exit_code=1, messages=msgs)

    monkeypatch.setattr(checker, "run_lean", run)
    r = checker.check_proof(ProofSpec(binders="(x : ℝ)", steps=[S(1, "claim", "x = 1")]))
    assert r.steps[0].status in ("false", "not_justified")


def test_timeout_stops_and_reaches_is_unknown(monkeypatch):
    calls = []

    def run(src, timeout=0):
        calls.append(1)
        return LeanRun(exit_code=-1, timed_out=True)

    monkeypatch.setattr(checker, "run_lean", run)
    spec = ProofSpec(binders="(n : ℕ)", goal="n = n",
                     steps=[S(3, "claim", "n = n"), S(4, "assumption", "n = 1"), S(7, "claim", "n + 0 = n")])
    r = checker.check_proof(spec)
    assert [s.status for s in r.steps] == ["not_justified", "assumption", "not_justified"]
    assert r.reaches_claim is None
    assert len(calls) == 1 and r.lean_runs == 1  # no pass B after a timeout


def test_heartbeat_error_on_set_option_line_counts_as_failure(monkeypatch):
    calls = []

    def run(src, timeout=0):
        calls.append(src)
        lines = src.split("\n")
        msgs = []
        for start, pl, concl, proof in blocks(src):
            if proof.startswith('fail "MARGIN:probe"'):
                msgs.append(LeanMessage("error", pl, 0, "MARGIN:probe\nx : ℝ\nstep1 : x = (1 : ℝ)\n⊢ False"))
            elif len(calls) == 1:
                msgs.append(LeanMessage("error", pl, 0, "MARGIN:none"))
        if len(calls) > 1:  # pass B: every example's error lands on its `set_option ... in` line, plus a trace
            for n, line in enumerate(lines, 1):
                if line.startswith("set_option maxHeartbeats"):
                    msgs.append(LeanMessage("error", n, 0, "(deterministic) timeout at `whnf`"))
                    msgs.append(LeanMessage("information", n + 3, 0, "MARGIN:ring"))
        return LeanRun(exit_code=1, messages=msgs)

    monkeypatch.setattr(checker, "run_lean", run)
    spec = ProofSpec(binders="(x : ℝ)", steps=[S(1, "claim", "x = 1")])
    r = checker.check_proof(spec)
    assert r.steps[0].status != "missing_condition" and r.steps[0].passes_with is None


def test_empty_binders_are_fine(monkeypatch):
    monkeypatch.setattr(checker, "run_lean", fake_lean(lambda c, p: "pass" if c != "False" else "fail"))
    assert checker.validate_spec(ProofSpec(binders="", steps=[])) == {}
    r = checker.check_proof(ProofSpec(binders="", steps=[S(1, "claim", "(2 : ℕ) + 2 = 4")]))
    assert r.steps[0].status == "verified"


def test_duplicate_step_numbers_do_not_collide(monkeypatch):
    monkeypatch.setattr(checker, "run_lean",
                        fake_lean(lambda c, p: "pass" if c == "n = n" else ("fail" if c != "False" else "fail")))
    r = checker.check_proof(ProofSpec(binders="(n : ℕ)", steps=[S(1, "claim", "n = n"), S(1, "claim", "n = n + 1")]))
    assert [(s.step, s.status) for s in r.steps][0] == (1, "verified")
    assert r.steps[1].status != "verified"


def test_pass_b_is_capped(monkeypatch):
    """However many variables and failed steps, no Lean run gets more examples than the cap."""
    fake = fake_lean(lambda c, p: "fail")
    monkeypatch.setattr(checker, "run_lean", fake)
    names = " ".join("abcdefgh")
    spec = ProofSpec(binders=f"(k : ℕ) (hk : 1 ≤ k) ({names} : ℝ)", goal="k = 5", steps=[
        S(1, "claim", "a = b"), S(2, "claim", "c = d"), S(3, "claim", "e = f"), S(4, "claim", "g = h"),
        S(5, "claim", "k = 0"), S(6, "claim", "k = 5")])
    checker.check_proof(spec)
    assert fake.calls and all(len(blocks(src)) <= checker.MAX_EXAMPLES for src in fake.calls)


def test_side_conditions_only_for_variables_in_the_step(monkeypatch):
    fake = fake_lean(lambda c, p: "fail")
    monkeypatch.setattr(checker, "run_lean", fake)
    spec = ProofSpec(binders="(x y z : ℝ)", steps=[S(1, "claim", "x = 1")])
    checker.check_proof(spec)
    conds = set(re.findall(r"\(margin_cond : (\w+) ", "\n".join(fake.calls)))
    assert conds == {"x"}


# ---------------------------------------------------------------- guard and numeric robustness


def test_guard_refuses_context_changing_commands():
    for bad in ["True variable (hx : False) include hx", "Nat → True | _ => trivial variable (hy : False)",
                "infixl:65 \" +++ \" => HAdd.hAdd", "macro_rules | `(x) => `(y)", "universe u",
                "noncomputable x = 1", "omit hx"]:
        assert guard.validate_lean_prop(bad) is not None, bad


def test_deep_nesting_is_refused_and_never_crashes():
    deep = "(" * 100 + "x" + ")" * 100 + " = 1"
    assert guard.validate_lean_prop(deep) is not None
    with pytest.raises(numeric.Unsupported):
        numeric.parse_lean(deep)
    hyps, _ = numeric.parse_context("x : ℝ\nh : " + deep + "\n⊢ False")
    m, cons = numeric.build_model(hyps)
    assert m.unparsed  # remembered as unreadable, not dropped silently


def test_unreadable_fact_blocks_the_search():
    hyps, _ = numeric.parse_context("n : ℕ\nhn : (2 : ℕ) ∣ n\n⊢ False")
    m, cons = numeric.build_model(hyps)
    assert m.unparsed == ["(2 : ℕ) ∣ n"]


def test_near_ties_never_make_counterexamples():
    m = numeric.Model(var_types={"m": "nat"})
    target = numeric.parse_lean("Real.logb (2 : ℝ) ((2 : ℝ) ^ m + (1 : ℝ)) ≠ (↑m : ℝ)")
    assert numeric.search(m, [numeric.Var("m", "nat")], target, []) is None


def test_variables_tied_by_a_fact_are_searched_together():
    hyps, _ = numeric.parse_context("u v : ℝ\nhuv : u = v ^ (2 : ℕ) + (1 : ℝ)\n⊢ False")
    m, cons = numeric.build_model(hyps)
    target = numeric.parse_lean("u ≥ (1 : ℝ)")
    out = numeric.search_detail(m, [numeric.Var("u", "real"), numeric.Var("v", "real")], target, cons)
    assert out.found is None and out.evaluated > 0


# ---------------------------------------------------------------- the reviewer's probes, on real Lean


def run(spec):
    return checker.check_proof(spec)


def status(r):
    return [s.status for s in r.steps]


@pytest.mark.lean
@lean
def test_probe_nat_traps():
    r = run(ProofSpec(binders="(a b c : ℕ) (x : ℝ)", steps=[
        S(1, "claim", "a - 1 + 1 = a"), S(2, "claim", "b / 2 * 2 = b"), S(3, "claim", "c * c ≥ 2 * c"),
        S(4, "claim", "(x - 1) ^ 2 > 0")]))
    assert status(r) == ["missing_condition", "false", "false", "false"]
    assert r.steps[0].passes_with == "a >= 1" and r.steps[0].counterexample.startswith("a = 0:")
    assert r.steps[1].counterexample.startswith("b = 1:")
    assert r.steps[2].counterexample.startswith("c = 1:")
    assert r.steps[3].counterexample.startswith("x = 1:")
    assert r.proved_under == ["a >= 1"]


@pytest.mark.lean
@lean
def test_probe_dropped_constraints():
    r = run(ProofSpec(binders="(n : ℕ) (hn : 2 ∣ n) (m : ℕ) (y : ℝ) (a : ℕ) (u v : ℝ) (huv : u = v ^ 2 + 1)", steps=[
        S(1, "claim", "(-1 : ℤ) ^ n = 1"), S(2, "claim", "Real.logb 2 ((2 : ℝ) ^ m + 1) ≠ m"),
        S(3, "claim", "Real.sqrt (y ^ 2) = y"), S(4, "claim", "((a / 2 : ℕ) : ℝ) = (a : ℝ) / 2"),
        S(5, "claim", "Real.sqrt u * Real.sqrt u = u")]))
    st = status(r)
    assert st[0] in ("verified", "not_justified")  # true: n is even
    assert st[1] in ("verified", "not_justified")  # true
    assert st[2] == "false" and r.steps[2].counterexample.startswith("y = -1:")
    assert st[3] == "false" and r.steps[3].counterexample.startswith("a = 1:")
    assert "≥" not in r.steps[3].reason  # ↑(a / 2) ≥ ↑a / 2 is untrue
    assert st[4] in ("verified", "not_justified")  # true, since u ≥ 1
    assert r.proved_under == []


@pytest.mark.lean
@lean
def test_probe_second_order_dependency():
    r = run(ProofSpec(binders="(k : ℕ) (hk : 1 ≤ k)", goal="(k : ℝ) = 7", steps=[
        S(1, "claim", "k = 0"), S(2, "claim", "(k : ℝ) * Real.cos 0 = 0"), S(3, "claim", "(k : ℝ) = 7")]))
    assert r.steps[0].status == "false"
    assert r.steps[1].status == "verified" and r.steps[1].depends_on == [1]
    assert not (r.steps[2].status == "verified" and not r.steps[2].depends_on)  # never plainly verified
    assert r.reaches_claim is False


@pytest.mark.lean
@lean
def test_probe_missed_inconsistency():
    r = run(ProofSpec(binders="(n : ℕ) (hn : 10 ≤ n)", steps=[
        S(1, "assumption", "∀ k : ℕ, 5 ≤ k → k ≤ n → k < 5"), S(2, "claim", "n < 5")]))
    assert r.steps[0].status == "false" and r.steps[0].detail.inconsistent
    assert r.steps[1].status == "verified" and r.steps[1].depends_on == [1]


@pytest.mark.lean
@lean
def test_probe_vacuous_conditions():
    r = run(ProofSpec(binders="(n : ℕ) (hn : 2 ≤ n) (x : ℝ)", steps=[
        S(1, "assumption", "x = 0"), S(2, "claim", "x + 1 = 2"), S(3, "assumption", "n = 2"),
        S(4, "claim", "n * n = 5")]))
    assert r.steps[1].status == "false" and r.steps[1].counterexample.startswith("x = 0:")
    assert r.steps[3].status != "missing_condition" and not (r.steps[3].status == "verified"
                                                             and not r.steps[3].depends_on)
    assert r.proved_under == []


@pytest.mark.lean
@lean
def test_probe_implications_conjunctions_chains():
    r = run(ProofSpec(binders="(c : ℝ) (n : ℕ) (hn : 1 ≤ n)", goal="(n : ℝ) ^ 3 = n", steps=[
        S(1, "claim", "c = 2 → c * 2 ^ n = (2 : ℝ) ^ (n + 1)"), S(2, "claim", "c = 2 → c * 2 ^ n = (2 : ℝ) ^ n"),
        S(3, "claim", "(n : ℝ) + 1 > n ∧ (n : ℝ) ^ 2 = n"), S(4, "claim", "n = 1"), S(5, "claim", "(n : ℝ) ^ 3 = n")]))
    assert status(r)[:4] == ["verified", "false", "false", "false"]
    assert r.steps[1].counterexample.startswith("c = 2, n = 1:")
    assert "part 2 of 2" in (r.steps[2].detail.lean_message or "")
    assert r.steps[4].status == "verified" and r.steps[4].depends_on and set(r.steps[4].depends_on) <= {3, 4}
    assert r.proved_under == [] and r.reaches_claim is False


@pytest.mark.lean
@lean
def test_probe_robustness():
    r = run(ProofSpec(binders="(n : ℕ) (hn : 1 ≤ n)", goal="n + 1 > n", steps=[
        S(5, "note", None, "Proof by ∑ magic ✓"), S(6, "claim", "n + 0 = n"), S(7, "claim", "n = zzz + 1"),
        S(8, "claim", "Nat.foo n = 1"), S(9, "claim", None, "unformalisable"), S(10, "unreadable", None, "???"),
        S(11, "claim", "2 * n = n + n"), S(12, "assumption", "(n : ℝ) = 2 ∧ n = n"), S(13, "claim", "n * 1 = 2"),
        S(14, "claim", "True variable (hx : False) include hx"),
        S(15, "claim", "Nat → True | _ => trivial variable (hy : False) include hy"), S(16, "claim", "(n : ℝ) = 1000")]))
    by = {s.step: s for s in r.steps}
    assert by[5].status == "note" and by[10].status == "unreadable"
    assert by[6].status == "verified" and by[11].status == "verified"
    assert by[7].status == by[8].status == by[9].status == "translation_failed"
    assert by[14].status == by[15].status == "translation_failed"
    assert by[14].detail.lean_message.startswith("guard:") and by[15].detail.lean_message.startswith("guard:")
    assert by[12].status == "assumption"
    assert by[13].status in ("verified", "not_justified")
    assert by[16].status == "false" and by[16].counterexample.startswith("n = 2:")
    assert r.reaches_claim is True


@pytest.mark.lean
@lean
def test_probe_inconsistent_binders():
    fx = json.loads((PROOFS / "demo_q1iii_tidy.json").read_text())["spec"]
    steps = [StepSpec(**s) for s in fx["steps"]]
    steps[1] = StepSpec(step=2, student_line=steps[1].student_line, readback=steps[1].readback, kind="note")
    binders = ("(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1) (n : ℕ) "
               "(hn : 2 ≤ n) (ih : ∀ k : ℕ, k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k)")
    r = run(ProofSpec(binders=binders, variables=[Variable(name="n", type="nat", min=2)], goal=fx["goal"],
                      steps=steps))
    claims = [s for s in r.steps if s.status not in ("note",)]
    assert claims and all(s.status == "not_justified" for s in claims)
    assert "contradict each other" in claims[0].reason
    assert r.reaches_claim is False


@pytest.mark.lean
@lean
def test_probe_many_errors():
    names = " ".join("abcdefgh")
    r = run(ProofSpec(binders=f"(k : ℕ) (hk : 1 ≤ k) ({names} : ℝ)", goal="k = 5", steps=[
        S(1, "claim", "a = b"), S(2, "claim", "c = d"), S(3, "claim", "e = f"), S(4, "claim", "k = 0"),
        S(5, "claim", "k = 5")]))
    assert status(r)[:4] == ["false"] * 4
    assert r.steps[4].status == "verified" and r.steps[4].depends_on == [4]
    assert r.reaches_claim is False


@pytest.mark.lean
@lean
def test_unshifted_recurrence_and_failing_conjunct():
    """What the Lean agent writes: T m = T (m - 1) + ... used at k + 1; a conjunction with one bad part."""
    r = run(ProofSpec(binders="(T : ℕ → ℝ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T (m - 1) + 2) "
                              "(k : ℕ) (hk : 1 ≤ k)", steps=[
        S(1, "claim", "T (k + 1) = T k + 2"),
        S(2, "claim", "T 2 = 3 ∧ T 3 = 6"),
    ]))
    assert r.steps[0].status == "verified"
    assert r.steps[1].status == "false"
    assert "part 2 of 2" in r.steps[1].detail.lean_message
    assert r.steps[1].counterexample == "left side is 5, right side is 6"


def test_probe_shows_lines_as_written(monkeypatch):
    """The cascade gets `2 = x + 1` turned round; the probe (counterexamples, left/right) must not."""
    fake = fake_lean(lambda c, p: "fail")
    monkeypatch.setattr(checker, "run_lean", fake)
    checker.check_proof(ProofSpec(binders="(x : ℝ)", steps=[S(1, "assumption", "2 = x + 1"), S(2, "claim", "x = 5")]))
    src = fake.calls[0]
    lines = src.split("\n")
    probe = next(b for b in blocks(src) if b[3].startswith('fail "MARGIN:probe"'))
    assert "(step1 : 2 = x + 1)" in "\n".join(lines[probe[0] - 1:probe[1]])
    claim = next(b for b in blocks(src) if b[2] == "x = 5")
    assert "(step1 : x + 1 = 2)" in "\n".join(lines[claim[0] - 1:claim[1]])


def test_binders_are_checked_for_consistency(monkeypatch):
    fake = fake_lean(lambda c, p: "fail")
    monkeypatch.setattr(checker, "run_lean", fake)
    checker.check_proof(ProofSpec(binders="(n : ℕ) (hn : 10 ≤ n) (ih : ∀ k : ℕ, k ≤ n → k < 5)",
                                  steps=[S(1, "claim", "n < 5")]))
    bc = [b for b in blocks(fake.calls[0]) if b[2] == "False" and "ih" in b[3]]
    assert bc and "ih 10" in bc[0][3] and "ih n" in bc[0][3]
    assert "norm_num [hn]" in bc[0][3]  # plain facts only, never [*] (a recurrence can loop)


def test_witnesses_come_from_the_question():
    w = checker._witnesses("(n : ℕ) (hn : 10 ≤ n) (T : ℕ → ℕ) (hT1 : T 1 = 7)", "∀ k, 5 ≤ k → k < 5")
    assert {"0", "1", "2", "3", "10", "7", "5", "n"} <= set(w)


def test_binder_contradiction_marks_every_claim(monkeypatch):
    """If the binders alone prove False, no claim may come out verified."""
    def run_(src, timeout=0):
        msgs = []
        for start, pl, concl, proof in blocks(src):
            if proof.startswith('fail "MARGIN:probe"'):
                msgs.append(LeanMessage("error", pl, 0, "MARGIN:probe\n⊢ False"))
            else:
                msgs.append(LeanMessage("information", pl, 0, "MARGIN:contradiction"))
        return LeanRun(exit_code=1, messages=msgs)

    monkeypatch.setattr(checker, "run_lean", run_)
    r = checker.check_proof(ProofSpec(binders="(n : ℕ) (h : n < 0)", goal="n = 1",
                                      steps=[S(1, "claim", "n = 1"), S(2, "assumption", "n = 2")]))
    assert [s.status for s in r.steps] == ["not_justified", "assumption"]
    assert "contradict each other" in r.steps[0].reason
    assert r.reaches_claim is False


def test_conjunction_parts_and_premises():
    assert checker._conj_parts("a = 1 ∧ (b = 2 ∧ c = 3) ∧ d ≤ 4") == ["a = 1", "(b = 2 ∧ c = 3)", "d ≤ 4"]
    assert checker._conj_parts("a = 1 ∧ b = 2 → c = 3") == ["a = 1 ∧ b = 2 → c = 3"]
    assert checker._conj_parts("∀ k, k = k ∧ k = k") == ["∀ k, k = k ∧ k = k"]
    assert checker._premises("c = 2 → x = 1 → y = 2") == ["c = 2", "x = 1"]
    assert checker._premises("∀ k, k = 1 → k = 1") == []


@pytest.mark.lean
@lean
def test_warm_up():
    assert checker.warm_up() > 0


def test_counterexample_names_only_the_lines_own_variables():
    hyps, _ = numeric.parse_context("c : ℝ\nn : ℕ\nh : c = (2 : ℝ) → (↑n : ℝ) ≥ (0 : ℝ)\n⊢ False")
    m, cons = numeric.build_model(hyps)
    target = numeric.parse_lean("(↑n : ℝ) ^ (2 : ℕ) = (↑n : ℝ)")
    found = numeric.search(m, [numeric.Var("c", "real"), numeric.Var("n", "nat", 1)], target, cons)
    assert found.text == "n = 2: left side is 4, right side is 2"


# ---------------------------------------------------------------- second review


def test_no_dependency_check_means_no_plain_verified(monkeypatch):
    """Budget gone before pass B: a line passing after a problem line rests on it, and the goal is unknown."""
    monkeypatch.setattr(checker, "MAX_RUNS", 1)
    fake = fake_lean(lambda c, p: "fail" if c in ("x = 1", "False") else "pass")
    monkeypatch.setattr(checker, "run_lean", fake)
    r = checker.check_proof(ProofSpec(binders="(x : ℝ)", goal="x + 0 = x",
                                      steps=[S(1, "claim", "x = 1"), S(2, "claim", "x + 0 = x")]))
    assert len(fake.calls) == 1
    assert r.steps[0].status == "not_justified"
    assert r.steps[1].status == "verified" and r.steps[1].depends_on == [1]
    assert r.reaches_claim is None


def test_rerun_after_a_bad_statement_is_partial(monkeypatch):
    """Only the examples the untranslatable line touched are run again."""
    calls = []

    def run_(src, timeout=0):
        calls.append(src)
        lines = src.split("\n")
        msgs = []
        for start, pl, concl, proof in blocks(src):
            if proof.startswith('fail "MARGIN:probe"'):
                msgs.append(LeanMessage("error", pl, 0, "MARGIN:probe\n⊢ False"))
                for n in range(start, pl):
                    if lines[n - 1].startswith("    (step2 :"):
                        msgs.append(LeanMessage("error", n, 0, "unknown identifier 'zzz'"))
            elif concl == "zzz = 1":
                msgs.append(LeanMessage("error", pl - 1, 0, "unknown identifier 'zzz'"))
            elif concl == "False":
                msgs.append(LeanMessage("error", pl, 0, "failed"))
            else:
                msgs.append(LeanMessage("information", pl, 0, "MARGIN:ring"))
        return LeanRun(exit_code=1, messages=msgs)

    monkeypatch.setattr(checker, "run_lean", run_)
    steps = [S(1, "claim", "x + 0 = x"), S(2, "claim", "zzz = 1")] + [S(i, "claim", f"x + {i} = {i} + x")
                                                                     for i in range(3, 7)]
    r = checker.check_proof(ProofSpec(binders="(x : ℝ)", steps=steps))
    assert [s.status for s in r.steps] == ["verified", "translation_failed"] + ["verified"] * 4
    assert len(calls) == 2
    again = [b for b in blocks(calls[1])]
    assert "x + 0 = x" not in [b[2] for b in again]  # untouched examples are not re-run
    assert [b[3][:20] for b in again if b[2] == "False"] == ['fail "MARGIN:probe"']  # the probe, not the binder check
    again = [b[2] for b in again]
    assert sorted(c for c in again if c.startswith("x +")) == [f"x + {i} = {i} + x" for i in range(3, 7)]


def test_definition_wording():
    assert checker.reason_for("verified", tactic="hypothesis", definition=True) == \
        "Uses the definition, and its conditions hold."
    assert checker.reason_for("verified", tactic="hypothesis") == "Uses an earlier line, and its conditions hold."
    assert checker.reason_for("verified", tactic="ring", definition=True).startswith("Algebra")


def test_definition_trace_is_tried_first_without_the_students_lines():
    assert checker._claim_tactic(["step1", "step2"]) == "first | (clear step2 step1; margin_defn) | margin_auto"
    assert checker._claim_tactic([]) == "first | (margin_defn) | margin_auto"


@pytest.mark.lean
@lean
def test_probe_budget_and_bad_statement():
    """P12: a long proof with an untranslatable line; nothing after the false line 1 may be plainly verified."""
    filler = [S(i, "claim", f"x + {i} = {i} + x ∧ x * {i} = {i} * x ∧ x - {i} = -{i} + x") for i in range(4, 25)]
    r = run(ProofSpec(binders="(k : ℕ) (hk : 1 ≤ k) (x : ℝ)", steps=[
        S(1, "claim", "k = 0"), S(2, "claim", "(k : ℝ) * Real.cos 0 = 5"), S(3, "claim", "zzz = 1")] + filler))
    assert r.steps[0].status == "false"
    assert r.steps[1].status == "verified" and r.steps[1].depends_on == [1]
    assert r.steps[2].status == "translation_failed"
    assert all(s.status == "verified" and not s.depends_on for s in r.steps[3:]), \
        [(s.step, s.status, s.depends_on) for s in r.steps[3:]]
    assert r.lean_runs <= checker.MAX_RUNS


@pytest.mark.lean
@lean
def test_probe_implied_condition_middle_part_and_reachable_goal():
    r = run(ProofSpec(binders="(x y z : ℝ) (k : ℕ) (hk : 1 ≤ k)", goal="z = 3", steps=[
        S(1, "assumption", "0 ≠ x"), S(2, "assumption", "x ^ 2 = x"), S(3, "claim", "x = 1"),
        S(4, "claim", "y + 0 = y ∧ y = 2 ∧ y * 1 = y"), S(5, "assumption", "2 * z = 6"), S(6, "claim", "k = 0"),
        S(7, "claim", "z = 3"), S(8, "claim", "z * k = 0")]))
    assert status(r) == ["assumption", "assumption", "verified", "false", "assumption", "false", "verified",
                         "verified"]
    assert "part 2 of 3" in r.steps[3].detail.lean_message
    assert r.steps[3].counterexample.startswith("y = 0:")
    assert r.steps[6].depends_on == [] and r.steps[7].depends_on == [6]
    assert r.reaches_claim is True  # the goal follows from line 7, without the false line 6


@pytest.mark.lean
@lean
def test_demo_line_one_uses_the_definition():
    fx = json.loads((PROOFS / "demo_q1iii_tidy.json").read_text())
    r = run(ProofSpec(**fx["spec"]))
    assert r.steps[0].reason == "Uses the definition, and its conditions hold."
    assert r.steps[0].detail.tactic == "hypothesis"


# ---------------------------------------------------------------- warm-up and the corrected demo


@pytest.mark.parametrize("fake_run", [
    LeanRun(exit_code=1, raw="error: unknown package 'mathlib'"),  # a broken Lean folder
    LeanRun(exit_code=-1, timed_out=True),
    LeanRun(exit_code=0),  # said nothing at all
    LeanRun(exit_code=1, messages=[LeanMessage("error", 40, 0, "unknown tactic")]),  # macros broken
])
def test_warm_up_fails_unless_lean_really_works(monkeypatch, fake_run):
    monkeypatch.setattr(checker, "run_lean", lambda src, timeout=0: fake_run)
    with pytest.raises(checker.LeanUnavailable):
        checker.warm_up()


def test_warm_up_returns_seconds_when_clean(monkeypatch):
    ok = LeanRun(exit_code=0, seconds=3.5, messages=[LeanMessage("information", 70, 0, "MARGIN:norm_num")])
    monkeypatch.setattr(checker, "run_lean", lambda src, timeout=0: ok)
    assert checker.warm_up() == 3.5


def test_fixed_demo_fixture_matches_its_transcription():
    fx = json.loads((PROOFS / "demo_q1iii_fixed.json").read_text())
    tr = json.loads((PROOFS.parent / "transcriptions" / "demo_q1iii_fixed.json").read_text())
    assert fx["lines"] == tr["lines"]
    assert [(e["step"], e["status"]) for e in fx["expected"]] == [(e["step"], e["status"]) for e in tr["expected"]]
    assert fx["expected_summary"] == tr["expected_summary"]
    assert "(hn : 2 ≤ n)" in fx["spec"]["binders"]
    ih = fx["spec"]["steps"][2]
    assert ih["kind"] == "assumption" and ih["lean"].startswith("3 ≤ n ∧ ∀ k : ℕ, 2 ≤ k → k ≤ n →")


# ---------------------------------------------------------------- demo fixtures: wording


def _definition_trace_run(src, timeout=0):
    """Fake Lean where every claim is closed by the definition-only attempt."""
    msgs = []
    for start, pl, concl, proof in blocks(src):
        if proof.startswith('fail "MARGIN:probe"'):
            msgs.append(LeanMessage("error", pl, 0, "MARGIN:probe\n⊢ False"))
        elif concl == "False":
            msgs.append(LeanMessage("error", pl, 0, "failed"))
        else:
            msgs.append(LeanMessage("information", pl, 0, "MARGIN:definition"))
    return LeanRun(exit_code=1, messages=msgs)


def test_definition_wording_needs_a_fact_in_the_binders(monkeypatch):
    monkeypatch.setattr(checker, "run_lean", _definition_trace_run)
    plain = checker.check_proof(ProofSpec(binders="(n m : ℕ)", steps=[S(1, "claim", "0 * 1 = 0")]))
    assert plain.steps[0].reason != "Uses the definition, and its conditions hold."
    with_fact = checker.check_proof(ProofSpec(binders="(T : ℕ → ℕ) (hT1 : T 1 = 1)", steps=[S(1, "claim", "T 1 = 1")]))
    assert with_fact.steps[0].reason == "Uses the definition, and its conditions hold."


def test_definition_attempt_only_applies_hypotheses():
    """`apply_assumption` alone also tries rfl and trivial, which would label plain arithmetic a definition."""
    assert "apply_assumption only [*]" in checker.MACROS


@pytest.mark.lean
@lean
def test_plain_arithmetic_base_case_reads_arithmetic():
    fx = json.loads((PROOFS / "demo_consecutive_fixed.json").read_text())
    r = run(ProofSpec(**fx["spec"]))
    assert r.steps[0].reason == "Arithmetic."
    assert r.steps[0].status == "verified"


# ---------------------------------------------------------------- demo fixtures match their transcriptions

DEMO_FIXTURES = sorted(p.stem for p in PROOFS.glob("demo_*.json"))


@pytest.mark.parametrize("fid", DEMO_FIXTURES)
def test_demo_fixture_matches_its_transcription(fid):
    fx = json.loads((PROOFS / f"{fid}.json").read_text())
    tr = json.loads((PROOFS.parent / "transcriptions" / f"{fid}.json").read_text())
    assert fx["lines"] == tr["lines"]
    ignore = {"acceptable_until_log_support"}  # demo_q1iii_tidy: a note for before log support landed
    assert fx["expected"] == [{k: v for k, v in e.items() if k not in ignore} for e in tr["expected"]]
    assert fx["expected_summary"] == tr["expected_summary"]


def test_every_demo_transcription_with_a_fixture_is_covered():
    assert {"demo_q1iii_tidy", "demo_q1iii_fixed", "demo_consecutive_slip", "demo_consecutive_fixed",
            "demo_x_squared_fixed"} <= set(DEMO_FIXTURES)
    assert "demo_live_odd_sum" not in DEMO_FIXTURES  # must stay out of the golden store


@pytest.mark.lean
@lean
def test_consecutive_slip_on_lean():
    """'Does not reach the claim' holds only because the cascade cannot connect n(n+1) to (n+1)(n+2) without
    line 3: a cascade change that flips it should fail here."""
    fx = json.loads((PROOFS / "demo_consecutive_slip.json").read_text())
    r = run(ProofSpec(**fx["spec"]))
    s = {x.step: x for x in r.steps}
    assert s[3].status == "false" and s[3].counterexample.startswith("n = 0:")
    assert s[3].counterexample == "n = 0: left side is 2, right side is 0"
    # the reason names the two expressions and the constant gap (the term the student dropped is worth 2)
    assert s[3].reason == ("This does not hold: at n = 0, (n+1)(n+2) is 2 but n(n+1) + 2n is 0. For every n we "
                           "tried, (n+1)(n+2) is exactly 2 more than n(n+1) + 2n.")
    assert "in place of =" in (s[3].detail.lean_message or "")  # the relation stays visible to the TA
    assert s[4].status == "verified" and s[4].depends_on == []
    assert s[5].status == "verified" and s[5].depends_on == []
    assert s[6].status == "verified" and s[6].depends_on == [3]
    assert r.reaches_claim is False
