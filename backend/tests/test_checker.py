"""Checker (part 1): guard, safe evaluator, reasons, and the golden fixtures against their expected tables."""

import json
import math

import pytest

from margin import checker, config, guard, numeric
from margin.schemas import ProofSpec, StepSpec

PROOFS = config.FIXTURES_DIR / "proofs"
FIXTURES = sorted(p.stem for p in PROOFS.glob("*.json"))
HAVE_LEAN = (config.LEAN_DIR / ".lake").exists()


def load(fid):
    return json.loads((PROOFS / f"{fid}.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- guard


@pytest.mark.parametrize("bad", [
    "1 = 1 := by simp", "#eval 1", "True\nimport Lean", "(1 + 2 = 3", "x = sorry", "IO.println 1 = 1",
    "x = 1) (h : False", "`(tactic| simp) = 1", "x = $y", "@[simp] x = 1", "⊢ False", "x = (by decide : ℕ)",
    "match x with | 0 => True", "let y := 1; y = 1", "have h : False := sorry; True", "show True from trivial",
    "x = native_decide", "Lean.Elab.Command = 1", "step3 = step3", "margin_auto = 1", "dbg_trace \"x\"; True",
    "a = b -- comment", "/- c -/ a = b", "x = 1 where y := 2", "unsafe_cast x = 1", "set_option x in True",
])
def test_guard_refuses(bad):
    assert guard.validate_lean_prop(bad) is not None


@pytest.mark.parametrize("bad", [
    "n : ℕ", "(n : ℕ) hn", "(n : ℕ) := 1", "(n : ℕ) (h : n = 1 := rfl)", "(n : ℕ) #check n", "(n : ℕ) where",
    "(n : ℕ)\n(m : ℕ)",
])
def test_guard_refuses_binders(bad):
    assert guard.validate_binders(bad) is not None


def test_guard_accepts_the_demo():
    spec = ProofSpec(**load("demo_q1iii_tidy")["spec"])
    assert checker.validate_spec(spec) == {}
    assert guard.validate_binders("(c₁ c₂ : ℝ) (n : ℕ) (hn : 1 ≤ n)") is None
    assert guard.validate_lean_prop("|x| ≤ ⌈x⌉ ∧ Nat.choose n 2 = n * (n - 1) / 2") is None


def test_validate_spec_reports_steps_and_binders():
    spec = ProofSpec(binders="(x : ℝ)", goal="x = 1 := rfl", steps=[
        StepSpec(step=1, student_line="a", readback="a", kind="claim", lean="#eval 1"),
        StepSpec(step=2, student_line="b", readback="b", kind="claim", lean="x = x"),
    ])
    p = checker.validate_spec(spec)
    assert set(p) == {0, 1}
    bad = spec.model_copy(update={"binders": "x : ℝ"})
    assert 0 in checker.validate_spec(bad)


def test_bad_binders_make_every_step_translation_failed():
    spec = ProofSpec(binders="(x : ℝ) #eval", steps=[
        StepSpec(step=1, student_line="x", readback="x", kind="claim", lean="x = x"),
        StepSpec(step=2, student_line="y", readback="y", kind="note"),
        StepSpec(step=3, student_line="z", readback="z", kind="assumption", lean="x = 1"),
    ])
    r = checker.check_proof(spec)
    assert [s.status for s in r.steps] == ["translation_failed", "note", "translation_failed"]
    assert r.lean_runs == 0


def test_statuses_without_lean():
    spec = ProofSpec(binders="(x : ℝ)", steps=[
        StepSpec(step=1, student_line="Proof.", readback="", kind="note"),
        StepSpec(step=2, student_line="???", readback="", kind="unreadable"),
        StepSpec(step=3, student_line="x is nice", readback="", kind="claim", lean=None),
    ])
    r = checker.check_proof(spec)
    assert [s.status for s in r.steps] == ["note", "unreadable", "translation_failed"]
    assert r.lean_runs == 0 and r.reaches_claim is None
    assert all(s.reason for s in r.steps)


# ---------------------------------------------------------------- reasons


def test_reason_for_every_status():
    for status in ("verified", "false", "missing_condition", "not_justified", "unreadable", "translation_failed",
                   "assumption", "note"):
        assert checker.reason_for(status)
    assert checker.reason_for("verified", tactic="ring") == "Algebra: both sides expand to the same thing."
    assert checker.reason_for("verified", tactic="omega") == "Integer arithmetic."
    assert checker.reason_for("verified", tactic="log") == "Log rules."
    assert checker.reason_for("verified", tactic="hypothesis") == "Uses an earlier line, and its conditions hold."
    assert checker.reason_for("verified", tactic="ring", depends_on=[5]) == \
        "A valid step, but it rests on line 5, which has a problem."
    assert checker.reason_for("false", counterexample="n = 2: left side is 1, right side is 0") == \
        "This does not hold: n = 2: left side is 1, right side is 0."
    assert checker.reason_for("false", inconsistent=True) == \
        "This assumption cannot hold: it contradicts the lines above."
    mc = checker.reason_for("missing_condition", passes_with="n >= 3", counterexample="n = 2: ...")
    assert mc.startswith("This only holds when n ≥ 3.") and "n = 2" in mc
    assert "not a mistake of yours" in checker.reason_for("translation_failed")
    # a false line never tells the student about the relation (it would steer them to the wrong edit)
    assert checker.reason_for("false", counterexample="k = 1: a", relation="≤") == "This does not hold: k = 1: a."
    nj = checker.reason_for("not_justified", relation="≥")
    assert nj.startswith("We could not confirm") and "≥ in place of =" in nj
    assert "contradict each other" in checker.reason_for("not_justified", inconsistent=True)


# ---------------------------------------------------------------- helpers


def test_split_eq_and_orient():
    assert checker._split_eq("a + b = c * (d = e)") == ("a + b", "c * (d = e)")
    assert checker._split_eq("a ≤ b") is None
    assert checker._split_eq("a = b ∧ c = d") is None
    assert checker._split_eq("a ≠ b") is None
    assert checker._orient("T 1 + 1 = 2 ∧ (2 : ℝ) = 2 * Real.logb 2 2") == "T 1 + 1 = 2 ∧ 2 * Real.logb 2 2 = (2 : ℝ)"
    assert checker._orient("x = 1") == "x = 1"


def test_side_condition_candidates():
    spec = ProofSpec(**load("demo_q1iii_tidy")["spec"])
    assert [c[1] for c in checker._candidates(spec, numeric.Var("n", "nat", 2))] == ["n >= 3"]
    spec_x = ProofSpec(binders="(x : ℝ)", steps=[])
    assert [c[1] for c in checker._candidates(spec_x, numeric.Var("x", "real"))] == \
        ["x != 0", "x >= 1", "x > 0", "x >= 2", "x >= 3"]
    spec_k = ProofSpec(binders="(k : ℕ)", steps=[])
    assert [c[1] for c in checker._candidates(spec_k, numeric.Var("k", "nat"))] == ["k >= 1", "k >= 2", "k >= 3"]
    spec_pos = ProofSpec(binders="(x : ℝ) (hx : x > 0)", steps=[])
    assert [c[1] for c in checker._candidates(spec_pos, numeric.Var("x", "real"))] == ["x >= 1", "x >= 2", "x >= 3"]
    spec_k1 = ProofSpec(binders="(k : ℕ) (hk : 0 < k)", steps=[])
    assert [c[1] for c in checker._candidates(spec_k1, numeric.Var("k", "nat"))] == ["k >= 2", "k >= 3"]


# ---------------------------------------------------------------- numeric: Lean semantics


def ev(text, env, var_types=None):
    m = numeric.Model(var_types=var_types or {})
    return numeric.Evaluator(m).truth(numeric.parse_lean(text), env)


def test_lean_semantics():
    assert ev("(n - (5 : ℕ)) = (0 : ℕ)", {"n": 2}, {"n": "nat"}) is True  # truncated subtraction
    assert ev("(n / (3 : ℕ)) = (0 : ℕ)", {"n": 2}, {"n": "nat"}) is True  # floor division
    assert ev("(↑n : ℝ) / (3 : ℝ) > (0 : ℝ)", {"n": 2}, {"n": "nat"}) is True  # real division after a cast
    assert ev("x / (0 : ℝ) = (0 : ℝ)", {"x": 3.0}, {"x": "real"}) is True
    assert ev("Real.logb (2 : ℝ) (0 : ℝ) = (0 : ℝ)", {}) is True
    assert ev("Real.logb (2 : ℝ) (8 : ℝ) = (3 : ℝ)", {}) is not False  # rounding never makes a counterexample
    assert ev("√(2 : ℝ) * √(2 : ℝ) = (2 : ℝ)", {}) is not False  # 2.0000000000000004: unknown, never false
    assert ev("(2 : ℝ) ^ n = (2 : ℝ) ^ (n - (1 : ℕ)) * (2 : ℝ)", {"n": 0}, {"n": "nat"}) is False
    assert ev("∀ k ≤ n, k ≤ (5 : ℕ)", {"n": 5}, {"n": "nat"}) is True
    assert ev("∀ (k : ℕ), k ≤ n → k ≤ (4 : ℕ)", {"n": 5}, {"n": "nat"}) is False
    assert ev("(0.1 : ℝ) + (0.2 : ℝ) = (0.3 : ℝ)", {}) is None  # close but not equal: unknown
    assert ev("(0.1 : ℝ) + (0.2 : ℝ) ≠ (0.3 : ℝ)", {}) is None
    assert ev("(1 : ℝ) < (1 : ℝ)", {}) is False  # an exact tie falsifies a strict inequality
    assert ev("(x - (1 : ℝ)) ^ (2 : ℕ) > (0 : ℝ)", {"x": 1.0}, {"x": "real"}) is False


def test_recursive_function_from_binder_facts():
    hyps, _ = numeric.parse_context(
        "T : ℕ → ℕ\nhT1 : T (1 : ℕ) = (1 : ℕ)\n"
        "hT : ∀ (m : ℕ), (2 : ℕ) ≤ m → T m = T ((m + (2 : ℕ)) / (3 : ℕ)) + (1 : ℕ)\nn : ℕ\nhn : (2 : ℕ) ≤ n\n⊢ False")
    m, cons = numeric.build_model(hyps)
    e = numeric.Evaluator(m)
    vals = [e.value(("call", "T", [("num", x, "nat")]), {}, {}) for x in (1, 2, 3, 4, 9, 10)]
    assert vals == [1, 2, 2, 3, 3, 4]
    with pytest.raises(numeric.Undefined):
        e.value(("call", "T", [("num", 0, "nat")]), {}, {})
    target = numeric.parse_lean("(↑(T ((n + (1 : ℕ) + (2 : ℕ)) / (3 : ℕ))) : ℝ) ≤ "
                                "(2 : ℝ) * Real.logb (2 : ℝ) (↑((n + (1 : ℕ) + (2 : ℕ)) / (3 : ℕ)) : ℝ)")
    found = numeric.search(m, [numeric.Var("n", "nat", 2)], target, cons)
    assert found.text == "n = 2: left side is 1, right side is 0"


def test_deep_recursion_is_capped():
    hyps, _ = numeric.parse_context("F : ℕ → ℕ\nh : ∀ (m : ℕ), F m = F (m + (1 : ℕ)) + (1 : ℕ)\n⊢ False")
    m, _ = numeric.build_model(hyps)
    assert numeric.Evaluator(m).truth(numeric.parse_lean("F (0 : ℕ) = (0 : ℕ)"), {}) is None


def test_huge_powers_are_refused():
    assert ev("(2 : ℕ) ^ (100000 : ℕ) = (0 : ℕ)", {}) is None
    assert ev("(10 : ℕ) ^ ((10 : ℕ) ^ (10 : ℕ)) = (0 : ℕ)", {}) is None


# ---------------------------------------------------------------- numeric: the Python whitelist


@pytest.mark.parametrize("src", [
    "__import__('os').system('true')", "x.__class__", "open('/etc/passwd')", "[x for x in range(3)]",
    "(lambda: 1)()", "x[0]", "exec('1')", "eval('1')", "globals()", "'a' * 3", "f'{x}'", "{1: 2}",
    "(x := 1)", "range(3)", "print(1)", "_secret", "getattr(x, 'y')", "x if True else __builtins__",
])
def test_py_whitelist_refuses(src):
    with pytest.raises(numeric.Unsupported):
        numeric.parse_py(src)


@pytest.mark.parametrize("src", [
    "import os", "def f(x):\n    import os\n    return 1", "def f(x):\n    for i in range(3):\n        pass\n    return 1",
    "def f(x):\n    while True:\n        pass", "x = 1", "class A: pass", "@dec\ndef f(x):\n    return 1",
    "def f(*a):\n    return 1", "def f(x=1):\n    return x", "def f(x):\n    return x.y",
    "def __init__(x):\n    return 1", "def f(x):\n    with open('a') as g:\n        return 1",
    "def f(x):\n    try:\n        return 1\n    except Exception:\n        return 2",
])
def test_py_setup_refuses(src):
    with pytest.raises(numeric.Unsupported):
        numeric.parse_py_setup(src)


def test_py_forms_evaluate():
    m = numeric.Model(var_types={"n": "nat"})
    m.py_funcs = numeric.parse_py_setup(
        "def T(n):\n    if n == 1:\n        return 1\n    return T(ceil(n / 3)) + 1\n"
        "def loop(n):\n    return loop(n + 1)\n")
    e = numeric.Evaluator(m)
    node = numeric.parse_py("T(ceil((n + 1) / 3)) <= 2 * log2(ceil((n + 1) / 3))", {"T"})
    assert e.truth(node, {"n": 2}) is False
    assert e.truth(node, {"n": 3}) is True
    assert e.truth(numeric.parse_py("loop(0) == 1", {"loop"}), {}) is None  # depth cap, no crash
    assert e.truth(numeric.parse_py("2 ** 100000 > 1"), {}) is None  # exponent cap
    assert e.truth(numeric.parse_py("1 / 0 == 1"), {}) is None


def test_search_prefers_small_values_and_breaks_the_condition():
    m = numeric.Model(var_types={"x": "real"})
    target = numeric.parse_lean("x = (1 : ℝ)")
    cons = [numeric.parse_lean("x ^ (2 : ℕ) = x")]
    found = numeric.search(m, [numeric.Var("x", "real")], target, cons, avoid=numeric.parse_lean("x ≠ 0"))
    assert found.text == "x = 0: left side is 0, right side is 1"


def test_numeric_runs_in_a_thread():
    import threading

    out = []
    t = threading.Thread(target=lambda: out.append(ev("(2 : ℕ) + (2 : ℕ) = (4 : ℕ)", {})))
    t.start()
    t.join(10)
    assert out == [True]


def test_fmt_num():
    assert numeric.fmt_num(3.0) == "3"
    assert numeric.fmt_num(3.1699) == "3.17"
    assert numeric.fmt_num(5) == "5"
    assert numeric.fmt_num(0.004) == "0.004"
    assert not math.isnan(float(numeric.fmt_num(0.5)))


# ---------------------------------------------------------------- fixtures (Lean)


def test_fixture_format():
    assert "demo_q1iii_tidy" in FIXTURES
    for fid in FIXTURES:
        fx = load(fid)
        assert set(fx) >= {"id", "context", "claim", "lines", "spec", "expected"}, fid
        spec = ProofSpec(**fx["spec"])
        assert [s.step for s in spec.steps] == list(range(1, len(fx["lines"]) + 1)), fid
        assert [s.student_line for s in spec.steps] == fx["lines"], fid
        assert [e["step"] for e in fx["expected"]] == [s.step for s in spec.steps], fid
        assert checker.validate_spec(spec) == {}, fid


def check_against_expected(fid):
    fx = load(fid)
    r = checker.check_proof(ProofSpec(**fx["spec"]))
    assert len(r.steps) == len(fx["expected"])
    got = [(s.step, s.status, s.passes_with, s.depends_on) for s in r.steps]
    want = [(e["step"], e["status"], e.get("passes_with"), e.get("depends_on", [])) for e in fx["expected"]]
    assert got == want, fid
    for s, e in zip(r.steps, fx["expected"]):
        assert s.reason and "MARGIN" not in s.reason
        if "counterexample_at" in e:
            assert s.counterexample and s.counterexample.startswith(e["counterexample_at"] + ":"), s.counterexample
        if e.get("inconsistent"):
            assert s.detail.inconsistent
        if s.status == "false" and not s.detail.inconsistent:
            assert s.counterexample, (fid, s.step)
        if s.status == "verified":
            assert s.detail.tactic in checker.TACTICS
    summary = fx.get("expected_summary")
    if summary:
        assert r.reaches_claim == summary["reaches_claim"], fid
        assert r.proved_under == summary["proved_under"], fid
    assert r.lean_runs <= 3
    return r


@pytest.mark.lean
@pytest.mark.skipif(not HAVE_LEAN, reason="no Lean project (set MARGIN_LEAN_DIR)")
@pytest.mark.parametrize("fid", FIXTURES)
def test_fixture_matches_expected(fid):
    check_against_expected(fid)


@pytest.mark.lean
@pytest.mark.skipif(not HAVE_LEAN, reason="no Lean project (set MARGIN_LEAN_DIR)")
def test_preamble_compiles_cleanly():
    """A broken macro would make every step fail silently: the preamble alone must give no errors."""
    from margin.lean_runner import run_lean

    run = run_lean(checker.PREAMBLE + "example : (1 : ℕ) + 1 = 2 := by margin_auto\n")
    assert run.exit_code == 0 and not run.errors, [m.text for m in run.errors]
    assert any("MARGIN:norm_num" in m.text for m in run.messages)


@pytest.mark.lean
@pytest.mark.skipif(not HAVE_LEAN, reason="no Lean project (set MARGIN_LEAN_DIR)")
def test_demo_x_squared_counterexample_without_py():
    """The counterexample comes from Lean's own printed goal: the fixture gives no Python form."""
    fx = load("x_squared")
    assert all(s.get("py") is None for s in fx["spec"]["steps"])
    r = checker.check_proof(ProofSpec(**fx["spec"]))
    assert r.steps[1].counterexample == "x = 0: left side is 0, right side is 1"
    assert r.steps[1].detail.tactic == "cancel"
