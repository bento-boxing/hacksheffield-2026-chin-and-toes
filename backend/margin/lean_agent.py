"""Lean agent: confirmed lines -> ProofSpec. Spec: docs/backend-plan.md, part 2."""

from .schemas import Line, ProofSpec


def formalise(lines: list[Line], context: str = "") -> ProofSpec:
    """Formalise a whole proof. `context` is any text the student gave about the question (definitions, the claim)."""
    raise NotImplementedError("lean agent not built yet")
