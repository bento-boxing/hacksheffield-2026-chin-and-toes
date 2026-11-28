"""Checker: ProofSpec -> per-step verdicts. Deterministic code, no model. Spec: docs/backend-plan.md, part 1."""

from .schemas import CheckResult, ProofSpec, Status


def validate_spec(spec: ProofSpec) -> dict[int, str]:
    """Problems found by the guard, as {step: reason}. Key 0 = the binders or the goal. Empty = all fine."""
    raise NotImplementedError("checker not built yet")


def check_proof(spec: ProofSpec) -> CheckResult:
    """Check every step with Lean, assuming the earlier steps hold. One StepResult per StepSpec, in order.
    Leaves `hints` empty."""
    raise NotImplementedError("checker not built yet")


def reason_for(
    status: Status,
    *,
    tactic: str | None = None,
    depends_on: list[int] | None = None,
    passes_with: str | None = None,
    counterexample: str | None = None,
    inconsistent: bool = False,
) -> str:
    """The student-facing `reason` text for a step. One place, so the checker and a TA override agree."""
    raise NotImplementedError("checker not built yet")
