"""Memory: a small per-student record of mistake types and hint use (docs/backend-plan.md, part 6.6).

After each check, every problem step is classified (tutor.classify_mistake, code only) and counted once per
session: re-checking the same session replaces its earlier contribution instead of adding to it.
A type seen PATTERN_AT times or more is a "pattern spotted", with targeted practice questions.
"""

from typing import Callable, get_args

from . import store
from .schemas import CheckResult, MistakeType, StudentProfile

MISTAKE_TYPES = set(get_args(MistakeType))

PATTERN_AT = 2
PROBLEM_STATUSES = ("false", "missing_condition", "not_justified")

LABELS = {
    "hypothesis_out_of_range": "Using a hypothesis outside its range",
    "division_by_possible_zero": "Dividing by something that could be 0",
    "arithmetic_slip": "An arithmetic slip in an equation",
    "wrong_inequality": "An inequality that does not hold",
    "unjustified_step": "A step that needs more justification",
}
_PHRASES = {
    "hypothesis_out_of_range": "a hypothesis was used outside the range it covers",
    "division_by_possible_zero": "something that could be 0 was divided by",
    "arithmetic_slip": "an equation had an arithmetic slip",
    "wrong_inequality": "an inequality did not hold",
    "unjustified_step": "a step needed more justification",
}


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def pattern_message(mistake_type: str, count: int) -> str:
    if count < PATTERN_AT:
        return ""
    return f"Pattern spotted: this is the {_ordinal(count)} time {_PHRASES.get(mistake_type, mistake_type)}."


def classify_result(result: CheckResult, classify: Callable) -> tuple[list[tuple[int, str]], int]:
    """(step, mistake_type) for every problem step, and how many steps the classifier failed on (an exception,
    or a value that is not a schemas.MistakeType: those are dropped). Sets `detail.mistake_type` on the steps."""
    found, failures = [], 0
    for step in result.steps:
        if step.status not in PROBLEM_STATUSES:
            continue
        try:
            mt = classify(step)
        except Exception:
            failures += 1
            continue
        if mt is None:
            continue
        if not isinstance(mt, str) or mt not in MISTAKE_TYPES:
            failures += 1
            continue
        step.detail.mistake_type = mt
        found.append((step.step, mt))
    return found, failures


def record_session(student_id: str, previous: list[str], current: list[str]) -> StudentProfile:
    """Replace this session's earlier contribution (`previous`) with `current` in the student's counts."""

    def apply(p: StudentProfile) -> None:
        for mt in previous:
            p.mistake_counts[mt] = max(0, p.mistake_counts.get(mt, 0) - 1)
            if p.mistake_counts[mt] == 0:
                del p.mistake_counts[mt]
        for mt in current:
            p.mistake_counts[mt] = p.mistake_counts.get(mt, 0) + 1

    return store.update_profile(student_id, apply)


def note_hint(student_id: str, first_on_step: bool) -> StudentProfile:
    def apply(p: StudentProfile) -> None:
        p.hints_used_total += 1
        if first_on_step:
            p.ladders_started += 1

    return store.update_profile(student_id, apply)


def patterns(student_id: str, practice: Callable[[str], list[str]]) -> dict:
    prof = store.load_profile(student_id)
    out = []
    for mt, count in sorted(prof.mistake_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        spotted = count >= PATTERN_AT
        questions: list[str] = []
        if spotted:
            try:
                questions = list(practice(mt))
            except Exception:
                questions = []  # the pattern still shows without practice questions
        out.append({
            "mistake_type": mt,
            "label": LABELS.get(mt, mt.replace("_", " ")),
            "count": count,
            "spotted": spotted,
            "message": pattern_message(mt, count),
            "practice_questions": questions,
        })
    return {
        "student_id": prof.student_id,
        "mistake_counts": dict(prof.mistake_counts),
        "patterns": out,
        "hints_used_total": prof.hints_used_total,
        "ladders_started": prof.ladders_started,
    }
