"""Deterministic fakes of parts 1 to 5, built from the demo proof (fixtures/transcriptions/demo_q1iii_tidy.json).

`FakeParts().agents()` gives a supervisor registry. Knobs let a test make any agent fail, hang or misbehave.
"""

import json
import threading
import time
import urllib.parse
from pathlib import Path

from margin import llm
from margin.schemas import (CheckResult, EmailDraft, HintLadder, Line, ProofSpec, StepDetail, StepResult, StepSpec,
                            TAView, Transcription)
from margin.supervisor import Agents

DEMO = json.loads((Path(__file__).resolve().parent.parent / "fixtures/transcriptions/demo_q1iii_tidy.json")
                  .read_text(encoding="utf-8"))
LINES = DEMO["lines"]
CONTEXT = DEMO["context"]
CLAIM = DEMO["claim"]
CE = "n = 2: left side is 1, right side is 0"
HINTS = [
    "Check the range of k for which you are allowed to use the induction hypothesis.",
    "The hypothesis needs k ≥ 2. What is k = ⌈(n+1)/3⌉ when n = 2?",
    "When n = 2 you get k = 1, and T(1) = 1 is bigger than 2 log₂ 1 = 0. Which values of n does your inductive "
    "step really cover?",
]
REASONS = {
    "norm_num": "Arithmetic.", "omega": "Integer arithmetic.", "log": "Log rules.",
    "hypothesis": "Uses an earlier line, and its conditions hold.",
    "linarith": "Follows from the lines above by combining inequalities.",
}
TACTICS = ["log", None, "hypothesis", "omega", None, "log", "log", "linarith"]


def reason_for(status, *, tactic=None, depends_on=None, passes_with=None, counterexample=None, inconsistent=False):
    if status == "verified":
        if depends_on:
            return f"A valid step, but it rests on line {depends_on[0]}, which has a problem."
        return REASONS.get(tactic or "", "Follows from the lines above.")
    if status == "missing_condition":
        return f"This only holds when {passes_with}. For example it fails at {counterexample}."
    if status == "assumption":
        return "This is your assumption. It is taken as given."
    if status == "translation_failed":
        return ("We could not turn this line into something we can check. That is our limitation, not a mistake "
                "of yours.")
    if status == "not_justified":
        return "We could not confirm this follows from the lines above. Add a step explaining why."
    return "No claim to check on this line."


class FakeParts:
    def __init__(self):
        self.calls: list[tuple] = []
        self.fail: set[str] = set()  # names of functions that raise
        self.not_implemented: set[str] = set()  # names that raise NotImplementedError like the real stubs
        self.hang: dict[str, float] = {}  # name -> seconds to sleep before answering
        # name -> Event: the call signals `entered[name]`, then blocks until the test sets the gate.
        self.gates: dict[str, threading.Event] = {}
        self.entered: dict[str, threading.Event] = {}
        self.untranslated_first: list[int] = []  # steps formalise leaves without Lean on the first call
        self.untranslated_always: list[int] = []
        self.formalise_source = "model"
        self.fake_model_calls = 0  # model calls each formalise pretends to make (exercises the run log counter)
        self.check_failures_left = 0
        self.golden_spec: ProofSpec | None = None

    def _enter(self, name, *args, **kw):
        self.calls.append((name, args, kw))
        if name in self.gates:
            self.entered.setdefault(name, threading.Event()).set()
            self.gates[name].wait(30)
        if name in self.hang:
            time.sleep(self.hang[name])
        if name in self.not_implemented:
            raise NotImplementedError(f"{name} not built yet")
        if name in self.fail:
            raise RuntimeError(f"fake {name} failure")

    def names(self):
        return [c[0] for c in self.calls]

    # part 3
    def read_images(self, images, context=""):
        self._enter("read_images", images, context=context)
        lines = [Line(n=i, text=t, page=1) for i, t in enumerate(LINES, 1)]
        lines[2] = Line(n=3, text="Then T(n) = T(⌈(n+1)/3⌉) + 1.", page=1,
                        flag="This says T(n), but the lines around it use T(n+1). Please check what you wrote.")
        return Transcription(lines=lines, seconds=1.0, source="model")

    # part 2
    def formalise(self, lines, context="", claim="", *, only_steps=None, previous=None):
        self._enter("formalise", lines, context, claim, only_steps=only_steps, previous=previous)
        for _ in range(self.fake_model_calls):
            llm._notify("lean", "fake", llm.LLMReply(text="{}", seconds=0.0, prompt_tokens=100, output_tokens=50))
        first = previous is None
        missing = set(self.untranslated_always) | (set(self.untranslated_first) if first else set())
        steps = []
        for ln in lines:
            kind = "unreadable" if ln.unreadable else ("assumption" if ln.n == 2 else "claim")
            steps.append(StepSpec(step=ln.n, student_line=ln.text, readback=f"readback {ln.n}", kind=kind,
                                  lean=None if ln.n in missing or ln.unreadable else f"fake_prop_{ln.n}"))
        return ProofSpec(binders="(n : ℕ) (hn : 2 ≤ n)", steps=steps, goal="fake_goal", goal_readback="T(n+1) ≤ 2 log₂(n+1)",
                         source=self.formalise_source, attempts=2 if first else 1)

    # part 1
    def validate_spec(self, spec):
        self._enter("validate_spec", spec)
        return {}

    def check_proof(self, spec):
        self._enter("check_proof", spec)
        if self.check_failures_left > 0:
            self.check_failures_left -= 1
            raise RuntimeError("lean timed out (cold)")
        out = []
        for st in spec.steps:
            i = st.step - 1
            if st.kind == "unreadable":
                r = StepResult(step=st.step, student_line=st.student_line, readback=st.readback, status="unreadable",
                               reason="This line could not be read.")
            elif st.lean is None:
                r = StepResult(step=st.step, student_line=st.student_line, readback=st.readback,
                               status="translation_failed", reason=reason_for("translation_failed"))
            elif st.step == 2:
                r = StepResult(step=2, student_line=st.student_line, readback=st.readback, status="assumption",
                               reason=reason_for("assumption"))
            elif st.step == 5:
                r = StepResult(step=5, student_line=st.student_line, readback=st.readback, status="missing_condition",
                               reason=reason_for("missing_condition", passes_with="n >= 3", counterexample=CE),
                               counterexample=CE, passes_with="n >= 3",
                               detail=StepDetail(lean=st.lean, lean_message="MARGIN:none"))
            elif st.step == 6:
                r = StepResult(step=6, student_line=st.student_line, readback=st.readback, status="verified",
                               reason=reason_for("verified", tactic="log", depends_on=[5]), depends_on=[5],
                               detail=StepDetail(lean=st.lean, tactic="log"))
            else:
                tac = TACTICS[i] if i < len(TACTICS) else "norm_num"
                r = StepResult(step=st.step, student_line=st.student_line, readback=st.readback, status="verified",
                               reason=reason_for("verified", tactic=tac), detail=StepDetail(lean=st.lean, tactic=tac))
            out.append(r)
        pu = ["n >= 3"] if any(r.status == "missing_condition" for r in out) else []
        return CheckResult(steps=out, reaches_claim=True, proved_under=pu, seconds=0.1, lean_runs=2)

    def reason_for(self, status, **kw):
        self._enter("reason_for", status)
        return reason_for(status, **kw)

    # part 4
    def make_hints(self, step, proof, profile=None):
        self._enter("make_hints", step, proof, profile)
        return HintLadder(hints=list(HINTS), source="model", critic_rejections=1, seconds=0.2)

    def classify_mistake(self, step):
        self._enter("classify_mistake", step)
        return {"missing_condition": "hypothesis_out_of_range", "not_justified": "unjustified_step"}.get(step.status)

    def practice_questions(self, mistake_type):
        self._enter("practice_questions", mistake_type)
        return [f"Practice 1 for {mistake_type}", f"Practice 2 for {mistake_type}"]

    # part 5
    def should_escalate(self, step, *, hints_shown, still_stuck, disputed):
        self._enter("should_escalate", step, hints_shown=hints_shown, still_stuck=still_stuck, disputed=disputed)
        if disputed:
            return "student_dispute"
        if step.status in ("verified", "assumption", "note", "unreadable"):
            return None
        if hints_shown >= 3 and still_stuck:
            return "hints_exhausted"
        if step.status in ("not_justified", "translation_failed"):
            return "not_justified_after_retries"
        return None

    def gate(self, name: str) -> threading.Event:
        """Hold `name` open until the returned event is set; `self.entered[name]` is set once it is called."""
        self.gates[name] = threading.Event()
        self.entered[name] = threading.Event()
        return self.gates[name]

    def draft_email(self, escalation, proof, proof_title="", *, claim="", context=""):
        self._enter("draft_email", escalation, proof, proof_title, claim=claim, context=context)
        st = next(s for s in proof.steps if s.step == escalation.step)
        return EmailDraft(subject=f"Question about line {escalation.step} of my proof: {proof_title}",
                          body=f"Hello,\n\nLine {st.step} says: {st.student_line}\n\nmargin says: {st.reason}\n",
                          source="template")

    def handoff(self, draft, to=""):
        self._enter("handoff", draft, to)
        q = urllib.parse.urlencode({"subject": draft.subject, "body": draft.body}, quote_via=urllib.parse.quote)
        return f"mailto:{to}?{q}", f"To: {to}\nSubject: {draft.subject}\n\n{draft.body}"

    def ta_view(self, proof, step):
        self._enter("ta_view", proof, step)
        st = next(s for s in proof.steps if s.step == step)
        return TAView(step=step, student_line=st.student_line, readback=st.readback, status=st.status,
                      reason=st.reason, counterexample=st.counterexample, passes_with=st.passes_with,
                      depends_on=st.depends_on, lean=st.detail.lean, lean_message=st.detail.lean_message,
                      tactic=st.detail.tactic, hints_revealed=st.hints)

    def apply_override(self, proof, step, note):
        self._enter("apply_override", proof, step, note)
        out = proof.model_copy(deep=True)
        for st in out.steps:
            if st.step == step:
                st.status, st.reason, st.hints = "verified", f"Accepted by your TA: {note}", []
                st.counterexample = st.passes_with = None
                st.detail.overridden_by = "ta"
            elif step in st.depends_on:
                st.depends_on = [k for k in st.depends_on if k != step]
                st.reason = reason_for(st.status, tactic=st.detail.tactic, depends_on=st.depends_on)
        out.proved_under = sorted({s.passes_with for s in out.steps if s.status == "missing_condition"})
        return out

    def golden(self, lines):
        self._enter("golden", lines)
        return self.golden_spec

    def agents(self, real_escalation: bool = False) -> Agents:
        """With `real_escalation`, part 5 is the real margin.escalation (merged and reviewed); the rest are fakes."""
        a = Agents(**{name: getattr(self, name) for name in (
            "read_images", "formalise", "validate_spec", "check_proof", "reason_for", "make_hints",
            "classify_mistake", "practice_questions", "should_escalate", "draft_email", "handoff", "ta_view",
            "apply_override", "golden")}, model_up=lambda: True)
        if real_escalation:
            from margin import escalation

            for name in ("should_escalate", "draft_email", "handoff", "ta_view", "apply_override"):
                setattr(a, name, getattr(escalation, name))
        return a
