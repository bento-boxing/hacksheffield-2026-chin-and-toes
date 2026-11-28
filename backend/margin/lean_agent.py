"""Lean agent: confirmed lines -> ProofSpec. Spec: docs/backend-plan.md, part 2."""

from .schemas import Line, ProofSpec


def formalise(
    lines: list[Line],
    context: str = "",
    claim: str = "",
    *,
    only_steps: list[int] | None = None,
    previous: ProofSpec | None = None,
) -> ProofSpec:
    """Formalise a whole proof.

    `context`: the definitions the question gives (e.g. "T(1) = 1, T(n) = T(⌈n/3⌉) + 1").
    `claim`: what is to be proved (e.g. "T(n) ≤ 2 log₂ n for all n ≥ 2").
    `only_steps` + `previous`: re-formalise just those steps of an earlier ProofSpec (the supervisor's one retry).
    """
    raise NotImplementedError("lean agent not built yet")
