"""Escalation to the TA: triggers, email draft, hand-over, TA override. Spec: docs/backend-plan.md, part 5."""

from .schemas import CheckResult, EmailDraft, Escalation, EscalationTrigger, StepResult, TAView


def should_escalate(step: StepResult, *, hints_shown: int, still_stuck: bool, disputed: bool) -> EscalationTrigger | None:
    """The escalation rules, in code. Returns which trigger fired, or None."""
    raise NotImplementedError("escalation not built yet")


def draft_email(escalation: Escalation, proof: CheckResult, proof_title: str = "") -> EmailDraft:
    """Draft the email to the TA. The student reviews and edits it; nothing is sent from here."""
    raise NotImplementedError("escalation not built yet")


def handoff(draft: EmailDraft, to: str = "") -> tuple[str, str]:
    """Turn a reviewed draft into (mailto link, .eml text) for the student's own mail app."""
    raise NotImplementedError("escalation not built yet")


def ta_view(proof: CheckResult, step: int) -> TAView:
    """Everything the TA needs to judge one step, internal detail included."""
    raise NotImplementedError("escalation not built yet")


def apply_override(proof: CheckResult, step: int, note: str) -> CheckResult:
    """A TA accepts a step: return a copy of `proof` with that step verified and marked as overridden."""
    raise NotImplementedError("escalation not built yet")
