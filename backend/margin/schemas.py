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
    unreadable: bool = False  # nobody could read this line (set by the reader or by the student at the confirm step)


class Transcription(BaseModel):
    lines: list[Line]
    seconds: float = 0.0
    source: Literal["model", "fallback", "typed", "golden"] = "model"


# ---------------------------------------------------------------- formalised proof


class Variable(BaseModel):
    name: str  # e.g. "n"
    type: Literal["nat", "int", "real"]
    min: int | None = None  # smallest value in the proof's domain (e.g. 2 for "for all n ≥ 2"), if stated


class StepSpec(BaseModel):
    step: int
    student_line: str
    readback: str  # plain-English/maths statement of what will be checked
    # claim = something to prove; assumption = taken as given; note = heading/comment/restated theorem;
    # unreadable = the line could not be read (copied from Line.unreadable).
    kind: Literal["claim", "assumption", "note", "unreadable"]
    lean: str | None = None  # a single Lean proposition. None on a claim or assumption = translation failed
    # Optional hand-written Python form of the same statement, for numeric search. The model never writes this:
    # normally the checker derives it from `lean`. Only golden fixtures set it.
    py: str | None = None


class ProofSpec(BaseModel):
    """A whole proof, formalised. Produced by the Lean agent, consumed by the checker."""

    title: str = ""
    # Lean binders shared by every step: variables, functions with their defining facts, standing hypotheses.
    # e.g. "(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1) (n : ℕ) (hn : 2 ≤ n)"
    binders: str
    # Optional hand-written Python definitions of the functions in the binders (e.g. "def T(n): ...").
    # Like `py`, never written by the model; the checker derives evaluators from the binders when it can.
    py_setup: str = ""
    variables: list[Variable] = Field(default_factory=list)
    # Lean proposition the proof should end at, under the binders. For an induction this is the conclusion of
    # the inductive step (e.g. "(T (n + 1) : ℝ) ≤ 2 * Real.logb 2 (n + 1)"), not the "for all n" statement.
    goal: str | None = None
    goal_readback: str = ""
    steps: list[StepSpec]
    # "golden" = a stored formalisation, not a live model call; "fallback" = the model gave nothing usable
    source: Literal["model", "golden", "fallback"] = "model"
    attempts: int = 1  # model calls used, including repairs


# ---------------------------------------------------------------- results


# Vocabulary for StepDetail.tactic. "hypothesis" = applied an earlier line and discharged its conditions.
# "prover" = a proof written by the small prover model and accepted by Lean (experimental, off by default).
TACTICS = ("norm_num", "ring", "omega", "linarith", "nlinarith", "simp", "decide", "positivity", "field_simp",
           "hypothesis", "cancel", "log", "prover")

MistakeType = Literal[
    "hypothesis_out_of_range",  # missing_condition on a step that applies an earlier hypothesis
    "division_by_possible_zero",  # missing_condition whose condition is "!= 0" or "> 0"
    "arithmetic_slip",  # false, on an equation
    "wrong_inequality",  # false, on an inequality
    "unjustified_step",  # not_justified
]


class StepDetail(BaseModel):
    """Internal detail. Shown to the TA and in logs, never to the student."""

    lean: str | None = None
    # Which cascade entry closed the goal (in pass A or pass B). One of TACTICS below.
    tactic: str | None = None
    inconsistent: bool = False  # this assumption contradicts the definitions or the earlier lines
    lean_message: str | None = None  # raw Lean error, if any
    mistake_type: MistakeType | None = None  # filled by tutor.classify_mistake
    overridden_by: str | None = None  # "ta" when a TA accepted the step


class StepResult(BaseModel):
    step: int
    student_line: str
    readback: str
    status: Status
    reason: str  # always present, in words for the student; never a raw Lean error
    counterexample: str | None = None
    # Grammar: "<variable> <op> <integer>" with op one of >=, >, != (e.g. "n >= 3", "x != 0").
    passes_with: str | None = None
    # Hints REVEALED to the student so far (0 to 3). The checker leaves this empty. The full ladder is kept
    # by the session store and never sent before the student asks for it.
    hints: list[str] = Field(default_factory=list)
    # Earlier steps with a problem that this step rests on. A verified step with a non-empty list is
    # "a valid step, but it rests on step K": true only if step K is.
    depends_on: list[int] = Field(default_factory=list)
    detail: StepDetail = Field(default_factory=StepDetail)

    def public(self) -> dict:
        return self.model_dump(exclude={"detail"})


class CheckResult(BaseModel):
    steps: list[StepResult]
    reaches_claim: bool | None = None  # does the last step establish the goal? None = no goal to check
    # Extra conditions the proof as a whole needs, collected from its missing_condition steps (e.g. ["n >= 3"]).
    # Empty when the proof needs none. With reaches_claim this says what the proof actually establishes.
    proved_under: list[str] = Field(default_factory=list)
    seconds: float = 0.0
    lean_runs: int = 0

    def public(self) -> dict:
        return {
            "steps": [s.public() for s in self.steps],
            "reaches_claim": self.reaches_claim,
            "proved_under": self.proved_under,
        }


# ---------------------------------------------------------------- hints, memory, escalation


class StudentProfile(BaseModel):
    student_id: str = "local"
    mistake_counts: dict[str, int] = Field(default_factory=dict)  # mistake_type -> times seen
    hints_used_total: int = 0  # individual hints revealed, over all sessions
    ladders_started: int = 0  # steps on which the student asked for at least one hint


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


class TAView(BaseModel):
    """Everything a TA needs to judge one step. Includes internal detail; never shown to the student."""

    step: int
    student_line: str
    readback: str
    status: Status
    reason: str
    counterexample: str | None = None
    passes_with: str | None = None
    depends_on: list[int] = Field(default_factory=list)
    lean: str | None = None
    lean_message: str | None = None
    tactic: str | None = None
    hints_revealed: list[str] = Field(default_factory=list)
