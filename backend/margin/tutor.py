"""Tutor and critic: a failed step -> three hints that never give the fix. Spec: docs/backend-plan.md, part 4."""

from .schemas import CheckResult, HintLadder, StepResult, StudentProfile


def classify_mistake(step: StepResult) -> str | None:
    """Name the kind of mistake (for memory and for adapting hints), or None for a step with no mistake."""
    raise NotImplementedError("tutor not built yet")


def make_hints(step: StepResult, proof: CheckResult, profile: StudentProfile | None = None) -> HintLadder:
    """Write the 3-level hint ladder for one failed step."""
    raise NotImplementedError("tutor not built yet")


def practice_questions(mistake_type: str) -> list[str]:
    """Two or three fixed practice questions for a mistake type. No model call."""
    raise NotImplementedError("tutor not built yet")
