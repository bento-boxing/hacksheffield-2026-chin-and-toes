"""Shared data shapes. This file is the contract between the backend modules.

Owner: the orchestrator. Feature branches must not edit it: if you need a change, say so in your report.
The student-facing JSON (docs/api.md) is `StepResult.public()` / `CheckResult.public()`.
"""

from typing import Literal

from pydantic import BaseModel, Field

Status = Literal[
    "verified",  # Lean proved the line
    "false",  # the line is wrong; see counterexample
    "missing_condition",  # holds only under an extra condition; see passes_with
    "not_justified",  # not shown wrong, but Lean could not prove it from the earlier lines
    "unreadable",  # the handwriting could not be read
    "translation_failed",  # we could not turn the line into Lean (our failure, not the student's)
    "assumption",  # the student's own hypothesis; nothing to prove
    "note",  # a heading or comment with no mathematical claim; nothing was checked
]

# ---------------------------------------------------------------- reading the photo


class Line(BaseModel):
    n: int  # 1-based position in the proof
    text: str  # verbatim transcription, plain Unicode maths (≤ ⌈ ⌉ log₂ ½ ² Σ), never corrected
    flag: str | None = None  # why the reader is unsure about this line; None = confident
    page: int | None = None  # which uploaded image it came from (1-based)


class Transcription(BaseModel):
    lines: list[Line]
    seconds: float = 0.0


# ---------------------------------------------------------------- formalised proof


class Variable(BaseModel):
    name: str  # e.g. "n"
    type: Literal["nat", "int", "real"]
    min: int | None = None  # smallest value in the proof's domain (e.g. 2 for "for all n ≥ 2"), if stated


class StepSpec(BaseModel):
    step: int
    student_line: str
    readback: str  # plain-English/maths statement of what will be checked
    kind: Literal["claim", "assumption", "note"]
    lean: str | None = None  # a single Lean proposition. None on a claim = translation failed
    py: str | None = None  # the same statement as a Python boolean expression, for numeric search


class ProofSpec(BaseModel):
    """A whole proof, formalised. Produced by the Lean agent, consumed by the checker."""

    title: str = ""
    # Lean binders shared by every step: variables, functions with their defining facts, standing hypotheses.
    # e.g. "(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1) (n : ℕ) (hn : 2 ≤ n)"
    binders: str
    py_setup: str = ""  # Python definitions for the functions used in `py` (e.g. "def T(n): ...")
    variables: list[Variable] = Field(default_factory=list)
    goal: str | None = None  # Lean proposition the final step should establish
    goal_readback: str = ""
    steps: list[StepSpec]
    source: Literal["model", "golden"] = "model"  # "golden" = a stored formalisation, not a live model call
    attempts: int = 1  # model calls used, including repairs


# ---------------------------------------------------------------- results


class StepDetail(BaseModel):
    """Internal detail. Shown to the TA and in logs, never to the student."""

    lean: str | None = None
    tactic: str | None = None  # which tactic closed the goal
    lean_message: str | None = None  # raw Lean error, if any
    depends_on_failed: list[int] = Field(default_factory=list)  # earlier failed steps this one relies on
    mistake_type: str | None = None  # e.g. "hypothesis_out_of_range"; see tutor.classify_mistake
    overridden_by: str | None = None  # "ta" when a TA accepted the step


class StepResult(BaseModel):
    step: int
    student_line: str
    readback: str
    status: Status
    reason: str  # always present, in words for the student; never a raw Lean error
    counterexample: str | None = None
    passes_with: str | None = None
    hints: list[str] = Field(default_factory=list)  # [] or exactly 3
    detail: StepDetail = Field(default_factory=StepDetail)

    def public(self) -> dict:
        return self.model_dump(exclude={"detail"})


class CheckResult(BaseModel):
    steps: list[StepResult]
    reaches_claim: bool | None = None  # does the last step establish the goal? None = no goal to check
    seconds: float = 0.0
    lean_runs: int = 0

    def public(self) -> dict:
        return {"steps": [s.public() for s in self.steps], "reaches_claim": self.reaches_claim}


# ---------------------------------------------------------------- hints, memory, escalation


class StudentProfile(BaseModel):
    student_id: str = "local"
    mistake_counts: dict[str, int] = Field(default_factory=dict)  # mistake_type -> times seen
    hints_used_total: int = 0


class HintLadder(BaseModel):
    hints: list[str]  # exactly 3: nudge, pointer, show the evidence. Never the corrected line.
    source: Literal["model", "template"] = "model"
    critic_rejections: int = 0
    seconds: float = 0.0


EscalationTrigger = Literal["not_justified_after_retries", "hints_exhausted", "student_dispute"]


class EmailDraft(BaseModel):
    subject: str
    body: str
    source: Literal["model", "template"] = "model"


class Escalation(BaseModel):
    step: int
    trigger: EscalationTrigger
    student_message: str = ""  # what the student said when disputing, if anything
    draft: EmailDraft | None = None
