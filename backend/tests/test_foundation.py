import pytest

from margin import schemas
from margin.lean_runner import run_lean


def test_public_result_hides_internal_detail():
    r = schemas.StepResult(step=1, student_line="x", readback="x", status="verified", reason="Arithmetic.")
    r.detail.lean_message = "raw lean error"
    assert "detail" not in r.public()
    assert set(r.public()) == {"step", "student_line", "readback", "status", "reason", "counterexample", "passes_with", "hints"}


@pytest.mark.lean
def test_lean_runs_and_reports_lines():
    ok = run_lean("import Mathlib\n\nexample (n : ℕ) (h : 3 ≤ n) : 2 ≤ (n + 1 + 2) / 3 := by omega\n")
    assert ok.clean
    bad = run_lean("import Mathlib\n\nexample (n : ℕ) (h : 2 ≤ n) : 2 ≤ (n + 1 + 2) / 3 := by omega\n")
    assert not bad.clean and bad.errors[0].line == 3
    sorry = run_lean("import Mathlib\n\nexample : (1 : ℕ) = 1 := by sorry\n")
    assert sorry.exit_code == 0 and not sorry.clean
