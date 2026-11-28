"""Checker: ProofSpec -> per-step verdicts. Deterministic code, no model. Spec: docs/backend-plan.md, part 1."""

from .schemas import CheckResult, ProofSpec


def check_proof(spec: ProofSpec) -> CheckResult:
    """Check every step with Lean, assuming the earlier steps hold. Leaves `hints` empty."""
    raise NotImplementedError("checker not built yet")
