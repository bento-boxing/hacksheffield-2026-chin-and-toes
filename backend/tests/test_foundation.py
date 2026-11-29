import pytest

from margin import schemas
from margin.lean_runner import run_lean


def test_public_result_hides_internal_detail():
    r = schemas.StepResult(step=1, student_line="x", readback="x", status="verified", reason="Arithmetic.")
    r.detail.lean_message = "raw lean error"
    assert "detail" not in r.public()
    assert set(r.public()) == {"step", "student_line", "readback", "status", "reason", "counterexample", "passes_with", "hints", "depends_on"}


@pytest.mark.lean
def test_lean_runs_and_reports_lines():
    from margin import config

    if not (config.LEAN_DIR / ".lake" / "packages" / "mathlib").exists():
        # e.g. a git worktree: without this, lake would start downloading mathlib into it
        pytest.skip("no mathlib in LEAN_DIR; set MARGIN_LEAN_DIR to the main checkout's lean/")
    ok = run_lean("import Mathlib\n\nexample (n : ℕ) (h : 3 ≤ n) : 2 ≤ (n + 1 + 2) / 3 := by omega\n")
    assert ok.clean
    bad = run_lean("import Mathlib\n\nexample (n : ℕ) (h : 2 ≤ n) : 2 ≤ (n + 1 + 2) / 3 := by omega\n")
    assert not bad.clean and bad.errors[0].line == 3
    sorry = run_lean("import Mathlib\n\nexample : (1 : ℕ) = 1 := by sorry\n")
    assert sorry.exit_code == 0 and not sorry.clean


def test_guard_refuses_commands_and_accepts_propositions():
    from margin.guard import validate_binders, validate_lean_prop

    assert validate_lean_prop("(T (n + 1) : ℝ) ≤ 2 * Real.logb 2 (n + 1)") is None
    assert validate_binders("(T : ℕ → ℕ) (hT1 : T 1 = 1) (n : ℕ) (hn : 2 ≤ n)") is None
    for bad in ["1 = 1 := by simp", "#eval 1", "True\nimport Lean", "(1 + 2 = 3", "x = sorry", "IO.println 1 = 1"]:
        assert validate_lean_prop(bad) is not None, bad


def test_guard_refuses_code_running_escapes():
    """Found by the prover review: Lean runs `run_meta` at compile time, so no model-written text may carry it."""
    from margin.guard import validate_binders, validate_lean_prop

    for bad in [
        "True | _ => trivial run_meta (pure () : MetaM Unit)",
        "(1 : ℕ) = 1 run_meta pure ()",
        "(1 : ℕ) = _root_.id 1",
        "True ∧ (eval% (1 : ℕ)) = 1",
        "(BaseIO.toIO x) = y",
        'String.length "abc" = 3',
        "Unit → Unit | _ => ()",
    ]:
        assert validate_lean_prop(bad) is not None, bad
    assert validate_binders("(n : ℕ) (h : True) run_meta pure ()") is not None
    # ordinary maths is untouched, including absolute values and percent-free arithmetic
    for good in ["|x - 1| ≤ 2", "(T (n + 1) : ℝ) ≤ 2 * Real.logb 2 (n + 1)", "n % 3 = 1 → (n + 2) % 3 = 0"]:
        assert validate_lean_prop(good) is None, good
