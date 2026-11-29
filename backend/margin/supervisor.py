"""Supervisor: the orchestrator. A plan/act/observe loop with a step budget (docs/backend-plan.md, part 6).

Each turn of `run`:
  observe  read the session from the store and summarise it (`Observation`),
  plan     choose the next action in code (`plan`: a pure function of the observation, with the rule that chose it),
  act      run one agent through the registry (`Agents`) as a tool, with a timeout and heartbeats,
and the run log records all three. A run stops when the plan says to wait for a human, when the proof is
done, or when the budget (agent actions and wall-clock seconds) runs out.

Human checkpoints are enforced here, not in the UI: nothing is formalised or checked unless the student
confirmed the lines; an escalation is not "sent" before the student opened (and so saw) its draft; a TA
override needs a note and a sent escalation from the current run.

The agents (parts 1 to 5) are reached only through `Agents`. Tests pass fakes; `Agents.real()` binds the real
modules, so merging those parts changes nothing here. Every agent output is re-validated at the boundary
(`call(..., expect=...)`): anything an agent returns that breaks the shared schemas, and any exception
(including the stubs' NotImplementedError), is an agent failure. The session then ends in a clear state with a
student-safe message, or a deterministic fallback is used, and the log says which.

Concurrency: one supervisor run at a time (a single worker). Student and TA actions on a session hold the
session's action lock (`actions:<sid>`); re-confirming lines takes the same lock. A write that was prepared on
an earlier run, or while the session was not `done`, is refused with 409 inside the write.
"""

import contextlib
import email.policy
import inspect
import json
import os
import re
import threading
import time
import urllib.parse
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Callable, get_args

from pydantic import BaseModel

from . import config, memory, runlog, store
from .schemas import (CheckResult, EmailDraft, Escalation, EscalationTrigger, HintLadder, Line, ProofSpec,
                      StepResult, TAView, Transcription)
from .store import EscalationRecord, Session

MAX_ACTIONS = int(os.environ.get("MARGIN_MAX_ACTIONS", "12"))
MAX_SECONDS = float(os.environ.get("MARGIN_RUN_SECONDS", "600"))
# How many supervisor runs go at once. The scarce things are guarded machine-wide (one model call at a time, two Lean
# processes: margin.locks), so a stored proof's Lean check can go ahead while a live session waits on a long
# formalise. A run beyond this many waits its turn ("Another proof is being checked: yours is next.").
MAX_RUNS = config.MAX_RUNS
HEARTBEAT_SECONDS = 3.0
MAX_TURNS = 30  # hard stop for the loop itself, independent of the budget
# Time kept back from a formalise call so a golden fallback and the check still fit in the budget. A real check
# is 2 to 3 Lean runs: about 16 s quiet, 30 to 70 s under load, plus about 25 s if Lean is cold.
CHECK_RESERVE_SECONDS = 120.0
CHECK_RESERVE_FRACTION = 0.2  # of the budget, if that is smaller (short test budgets)
# A reformalise is one model call for a few lines plus one compile check; only start it with this much time left
# on top of the check reserve.
REFORMALISE_MIN_SECONDS = 120.0
ACTION_LABEL = {"read": "read_images", "formalise": "formalise", "reformalise": "formalise(only_steps)",
                "golden": "golden_lookup", "check": "check_proof", "remember": "classify_mistake",
                "offer_escalation": "should_escalate"}
HINTABLE = ("false", "missing_condition", "not_justified")  # plus "verified" with depends_on: see hintable()


def hintable(step: StepResult) -> bool:
    """The steps the tutor writes hints for (tutor.make_hints raises ValueError for the others)."""
    return step.status in HINTABLE or (step.status == "verified" and bool(step.depends_on))


def check_reserve(seconds_max: float) -> float:
    return min(CHECK_RESERVE_SECONDS, CHECK_RESERVE_FRACTION * seconds_max)


def accepts(fn: Callable, name: str) -> bool:
    """Does `fn` take keyword `name`? (The real agents take extras such as `trace`; fakes may not.)"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
AUTO_ESCALATE = ("not_justified", "translation_failed")
TRIGGERS = set(get_args(EscalationTrigger))
# Lines that stay not_justified/translation_failed each get a TA offer only up to this many; above it the session
# gets one message instead (a proof that mostly failed to translate is our problem, not a list of questions).
MAX_LINE_OFFERS = 2
MODEL_PROBE_SECONDS = 3.0  # a quick reachability check before a long model call (an unroutable address takes minutes)
MODEL_PROBE_CACHE_SECONDS = 15.0
_probe = {"at": 0.0, "up": False}
_probe_lock = threading.Lock()


def model_reachable() -> bool:
    """Is the model server answering? A cheap GET with a short timeout, cached for a few seconds, so an unroutable
    or stopped server costs 3 s instead of the 2 minutes a full model call takes to fail."""
    with _probe_lock:
        if time.monotonic() - _probe["at"] < MODEL_PROBE_CACHE_SECONDS:
            return _probe["up"]
    up = False
    if config.MODEL_URL:
        try:
            import httpx

            up = httpx.get(f"{config.MODEL_URL}/api/tags", timeout=MODEL_PROBE_SECONDS).status_code == 200
        except Exception:  # noqa: BLE001 - any failure means "not reachable"
            up = False
    with _probe_lock:
        _probe.update(at=time.monotonic(), up=up)
    return up


def warm_lean() -> float:
    """Warm Lean up: the checker's warm_up(), and the run must be clean, or this raises (so /health says
    `failed`, not `ready`, for a broken or missing Lean folder)."""
    from . import checker
    from .lean_runner import HEADER, run_lean

    seconds = float(checker.warm_up())
    run = run_lean(HEADER + "example : (1 : ℕ) + 1 = 2 := by norm_num\n", timeout=300)
    if not run.clean:
        detail = (run.errors[0].text if run.errors else run.raw or f"exit code {run.exit_code}")[:300]
        raise RuntimeError(f"Lean is not working: {'timed out' if run.timed_out else detail}")
    return seconds + run.seconds


def strip_markers(text: str | None) -> str | None:
    """Drop the checker's internal marker lines (e.g. "MARGIN:none") from a Lean message, keep the goal text."""
    if text is None:
        return None
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("MARGIN:")).strip() or None

# Student-facing messages. Never an exception text.
MSG = {
    "read_failed": "We could not read the photo. Please type your lines below.",
    "formalise_failed": "We could not turn your lines into something we can check right now. "
                        "Your lines are saved: press Check to try again.",
    "check_failed": "We could not check this proof right now. Your lines are saved: press Check to try again.",
    "budget": "This proof is taking longer than we allow for one check. Your lines are saved: "
              "press Check to try again.",
    "not_confirmed": "Please confirm your lines before we check them.",
    "rechecking": "This proof is being checked again. Please wait for the new result.",
    "unread_flag": "We could not read this image. Please type your lines.",
    "reader_unavailable": "The handwriting reader is not available right now. Please type your lines below.",
    "model_unavailable": "We could not check this proof: the model that turns your lines into Lean is not "
                         "available right now. Your lines are saved: press Check to try again.",
    "untranslatable": "We could not turn your lines into something we can check. That is our limitation, not a "
                      "mistake of yours. Your lines are saved: you can write a line more plainly and press Check "
                      "again.",
    "unread_flag_time": "We could not read this image in time. Please type your lines.",
}
PROGRESS = {
    "read": "Reading your handwriting...",
    "formalise": "Turning your lines into Lean...",
    "reformalise": "Turning your lines into Lean again...",  # with the lines named: reformalise_progress()
    "golden": "Using the stored version of this proof...",
    "check": "Checking every line with Lean...",
    "remember": "Updating your mistake patterns...",
    "offer_escalation": "Looking for lines your TA should see...",
    "tutor": "Writing hints for this line...",
}
FINISHED = {
    "read_images": "Lines read: please check them.",
    "formalise": "Lines turned into Lean.",
    "golden": "Stored version found.",
    "check_proof": "All lines checked.",
    "classify_mistake": "Patterns updated.",
    "should_escalate": "Done.",
    "make_hints": "Hints ready.",
    "draft_email": "Email draft ready.",
    "handoff": "Email ready for your mail app.",
    "apply_override": "TA decision applied.",
    "ta_view": "Done.",
}


class ApiError(Exception):
    """A refusal the API turns into an HTTP status with a student-safe `detail`."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class AgentFailed(Exception):
    def __init__(self, kind: str, error: BaseException | None, seconds: float = 0.0,
                 stats: runlog.CallStats | None = None):
        super().__init__(f"{kind}: {error!r}")
        self.kind = kind  # "error" | "timeout" | "invalid"
        self.error = error
        self.seconds = seconds
        self.stats = stats or runlog.CallStats()

    def summary(self) -> str:
        """Safe for the observability panel: the kind and the exception class, never its text."""
        return f"{self.kind}: {type(self.error).__name__}" if self.error is not None else self.kind

    def raw(self) -> str:
        """The full text, for the JSONL file only."""
        return f"{self.kind}: {type(self.error).__name__}: {self.error}" if self.error is not None else self.kind


@dataclass
class CallResult:
    value: Any
    seconds: float
    stats: runlog.CallStats


def coerce(cls: type[BaseModel], value: Any) -> BaseModel:
    """Re-validate an agent's output against the shared schema. pydantic does not validate assignment, so an
    agent can hand back a model holding values the schema forbids; this catches that before it is stored."""
    if not isinstance(value, cls):
        raise TypeError(f"expected {cls.__name__}, got {type(value).__name__}")
    return cls.model_validate(value.model_dump(warnings=False))


# ---------------------------------------------------------------- the tool registry


def golden_lookup(lines: list[Line]) -> ProofSpec | None:
    """A stored formalisation whose `lines` match the confirmed lines, spacing aside (fixtures/proofs/*.json), or
    None. The matching is the Lean agent's, so the two can never disagree about what counts as a stored proof."""
    from . import lean_agent  # imported here: the Lean agent is one of the tools, not a dependency of this module

    return lean_agent.golden_lookup(lines, config.FIXTURES_DIR / "proofs")


@dataclass
class Agents:
    """Every call into parts 1 to 5 goes through one of these. Swap any of them in tests."""

    read_images: Callable  # vision.read_images(images, *, context) -> Transcription
    formalise: Callable  # lean_agent.formalise(lines, context, claim, *, only_steps, previous) -> ProofSpec
    validate_spec: Callable  # checker.validate_spec(spec) -> {step: reason}
    check_proof: Callable  # checker.check_proof(spec) -> CheckResult
    reason_for: Callable  # checker.reason_for(status, ...) -> str
    make_hints: Callable  # tutor.make_hints(step, proof, profile) -> HintLadder
    classify_mistake: Callable  # tutor.classify_mistake(step) -> MistakeType | None
    practice_questions: Callable  # tutor.practice_questions(mistake_type) -> list[str]
    should_escalate: Callable  # escalation.should_escalate(step, *, hints_shown, still_stuck, disputed)
    draft_email: Callable  # escalation.draft_email(escalation, proof, proof_title, *, claim, context) -> EmailDraft
    handoff: Callable  # escalation.handoff(draft, to) -> (mailto, eml)
    ta_view: Callable  # escalation.ta_view(proof, step) -> TAView
    apply_override: Callable  # escalation.apply_override(proof, step, note) -> CheckResult
    golden: Callable = golden_lookup  # supervisor's own safety net: lines -> ProofSpec | None
    warm_up: Callable | None = None  # -> seconds; raises if Lean does not work (see warm_lean)
    model_up: Callable = model_reachable  # quick check before a long model call; tests pass a fake

    @classmethod
    def real(cls) -> "Agents":
        from . import checker, escalation, lean_agent, tutor, vision

        return cls(
            read_images=vision.read_images,
            formalise=lean_agent.formalise,
            validate_spec=checker.validate_spec,
            check_proof=checker.check_proof,
            reason_for=checker.reason_for,
            make_hints=tutor.make_hints,
            classify_mistake=tutor.classify_mistake,
            practice_questions=tutor.practice_questions,
            should_escalate=escalation.should_escalate,
            draft_email=escalation.draft_email,
            handoff=escalation.handoff,
            ta_view=escalation.ta_view,
            apply_override=escalation.apply_override,
            warm_up=warm_lean,
        )


# ---------------------------------------------------------------- observe / plan


@dataclass
class Observation:
    state: str
    confirmed: bool
    lines: int
    flagged: int
    has_spec: bool
    spec_source: str | None
    untranslated: list[int]
    binders_bad: bool
    reformalised: bool
    formalise_failed: bool
    golden_tried: bool
    check_failures: int
    has_result: bool
    remembered: bool
    offers_checked: bool
    actions_used: int
    actions_max: int
    seconds_used: float
    seconds_max: float

    @property
    def seconds_left(self) -> float:
        return max(0.0, self.seconds_max - self.seconds_used)

    @property
    def budget_left(self) -> bool:
        return self.actions_used < self.actions_max and self.seconds_used < self.seconds_max

    def summary(self) -> str:
        parts = [f"state {self.state}"]
        if self.state == "reading":
            parts.append("no lines yet" if not self.lines else f"{self.lines} lines")
        else:
            parts.append(f"{self.lines} lines" + (" confirmed" if self.confirmed else " not confirmed")
                         + (f", {self.flagged} flagged" if self.flagged and not self.confirmed else ""))
        if self.has_spec:
            parts.append(f"formalised ({self.spec_source})"
                         + (f", {len(self.untranslated)} untranslated {self.untranslated}" if self.untranslated else "")
                         + (", binders rejected" if self.binders_bad else ""))
        elif self.formalise_failed:
            parts.append("formalise failed")
        if self.has_result:
            parts.append("result in" + ("" if self.remembered else ", memory not updated"))
        parts.append(f"budget {self.actions_used}/{self.actions_max} actions, "
                     f"{self.seconds_used:.0f} s of {self.seconds_max:.0f}")
        return "; ".join(parts)


def observe(s: Session) -> Observation:
    untranslated: list[int] = []
    if s.spec is not None:
        untranslated = sorted({st.step for st in s.spec.steps if st.kind in ("claim", "assumption") and st.lean is None}
                              | {k for k in s.guard_problems if k > 0})
    return Observation(
        state=s.state, confirmed=s.confirmed, lines=len(s.lines), flagged=sum(1 for ln in s.lines if ln.flag),
        has_spec=s.spec is not None, spec_source=s.spec.source if s.spec else None, untranslated=untranslated,
        binders_bad=0 in s.guard_problems, reformalised=s.reformalised, formalise_failed=s.formalise_failed,
        golden_tried=s.golden_tried, check_failures=s.check_failures, has_result=s.result is not None,
        remembered=s.remembered, offers_checked=s.offers_checked, actions_used=s.budget.actions_used,
        actions_max=s.budget.actions_max, seconds_used=s.budget.seconds_used(), seconds_max=s.budget.seconds_max,
    )


@dataclass
class Decision:
    name: str
    why: str
    agent: str | None = None  # None = no agent runs (a resting or terminal decision)
    charged: bool = True  # False for code-only bookkeeping, which never counts against the budget

    @property
    def stops(self) -> bool:
        return self.agent is None


def plan(o: Observation) -> Decision:
    """Choose the next action. Pure code over the observation; every branch names its rule."""
    if o.state == "awaiting_confirmation":
        return Decision("wait_for_student", "the student must confirm the lines before anything is checked")
    if o.state == "failed":
        return Decision("wait_for_student", "the session failed; the student can retry from the confirm screen")
    if o.state == "reading":
        if not o.budget_left:
            return Decision("stop_budget", "budget used up while reading: let the student type the lines")
        return Decision("read", "a photo was uploaded and nothing is transcribed yet", "vision")
    # From here on we are formalising, checking or wrapping up: the confirm checkpoint must have been passed.
    if not o.confirmed:
        return Decision("wait_for_student", "checkpoint: the lines are not confirmed, so nothing may be checked")
    if o.has_result:
        # Code-only bookkeeping on a result we already have: not charged, so it runs even on a spent budget
        # (a run stopped by its budget still records mistakes and still offers escalations).
        if not o.remembered:
            return Decision("remember", "a new result has not been added to the student's memory", "memory",
                            charged=False)
        if not o.offers_checked:
            return Decision("offer_escalation", "lines that stay not_justified or translation_failed after the "
                                                "retries get a TA offer", "escalation", charged=False)
        return Decision("finish", "nothing left to do until the student acts")
    if not o.budget_left:
        return Decision("stop_budget", "budget used up before the check finished")
    if not o.has_spec:
        if o.formalise_failed:
            if not o.golden_tried:
                return Decision("golden", "the Lean agent failed: try the stored formalisation", "lean")
            return Decision("fail", "the Lean agent failed and there is no stored formalisation")
        return Decision("formalise", "lines are confirmed and nothing is formalised yet", "lean")
    if o.spec_source == "fallback" and not o.golden_tried:
        return Decision("golden", "the Lean agent gave its fallback (model unusable): try the stored formalisation",
                        "lean")
    if o.spec_source == "fallback":
        # nothing was translated and no stored formalisation matches: a retry cannot help, and a check would only
        # mark every line translation_failed
        return Decision("fail", "the Lean agent translated nothing (fallback) and no stored formalisation matches")
    if (o.untranslated or o.binders_bad) and not o.reformalised:
        # keep one action and the check's time for the check itself
        if (o.actions_used + 2 <= o.actions_max
                and o.seconds_left >= REFORMALISE_MIN_SECONDS + check_reserve(o.seconds_max)):
            n = "the binders" if o.binders_bad else f"{len(o.untranslated)} step(s) {o.untranslated}"
            return Decision("reformalise", f"{n} could not be translated, not retried yet, and the budget allows "
                                           "one retry", "lean")
        # otherwise fall through: check now; those steps become translation_failed (and get a TA offer)
    if o.check_failures >= 2:
        return Decision("fail", "the checker failed twice")
    if o.check_failures == 1:
        return Decision("check", "the checker failed once (Lean may have been cold): retry once", "checker")
    return Decision("check", "every step is formalised, or has had its one retry", "checker")


# ---------------------------------------------------------------- fallbacks (deterministic, no model)


def fallback_ladder(step: StepResult) -> HintLadder:
    n = step.step
    third = (f"Try the case {step.counterexample.split(':')[0].strip()} by hand. What happens to line {n} there?"
             if step.counterexample else
             f"Which earlier line, or which rule, takes you to line {n}? Try saying that reason out loud.")
    return HintLadder(hints=[f"Look again at line {n} and the earlier lines it relies on.", step.reason, third],
                      source="template")


def fallback_trigger(step: StepResult, hints_shown: int, still_stuck: bool, disputed: bool) -> str | None:
    if disputed:
        return "student_dispute"
    if step.status in ("verified", "assumption", "note", "unreadable"):
        return None
    if hints_shown >= 3 and still_stuck:
        return "hints_exhausted"
    if step.status in AUTO_ESCALATE:
        return "not_justified_after_retries"
    return None


def fallback_draft(esc: EscalationRecord, step: StepResult | None, s: Session) -> EmailDraft:
    line = step.student_line if step else ""
    said = step.reason if step else ""
    what = s.claim or s.title
    body = ["Hello,", ""]
    if what:
        body += [f"I am working on: {what}" + (f", where {s.context}" if s.context else "") + ".", ""]
    body += [f"Line {esc.step} of my proof says:", f"    {line}", "", f"Proofread says: {said}"]
    if esc.student_message:
        body += ["", f"What I think: {esc.student_message}"]
    body += ["", "Could you have a look at this line?", "", "Thank you"]
    return EmailDraft(subject=f"Question about line {esc.step} of my proof", body="\n".join(body), source="template")


def fallback_handoff(draft: EmailDraft, to: str) -> tuple[str, str]:
    """Used only while the real handoff is missing (NotImplementedError). Encodes like the real one: the address
    must parse, headers carry no line breaks, the email library writes the .eml."""
    to = to.strip()
    if to:
        _, addr = parseaddr(to)
        if "\n" in to or "\r" in to or "@" not in addr or any(c in addr for c in " \t<>\",;"):
            raise ApiError(400, "That does not look like an email address. Please check the To field.")
        to = addr
    subject = re.sub(r"\s+", " ", draft.subject).strip()
    body = draft.body.replace("\r\n", "\n")
    mailto = ("mailto:" + urllib.parse.quote(to, safe="@") + "?subject=" + urllib.parse.quote(subject, safe="")
              + "&body=" + urllib.parse.quote(body.replace("\n", "\r\n"), safe=""))
    policy = email.policy.default.clone(linesep="\r\n")
    msg = EmailMessage(policy=policy)
    if to:
        msg["To"] = to
    msg["Subject"] = subject
    msg["X-Unsent"] = "1"
    msg.set_content(body)
    return mailto, msg.as_bytes(policy=policy).decode("utf-8")


def fallback_ta_view(result: CheckResult, n: int) -> TAView:
    st = next(x for x in result.steps if x.step == n)
    return TAView(step=n, student_line=st.student_line, readback=st.readback, status=st.status, reason=st.reason,
                  counterexample=st.counterexample, passes_with=st.passes_with, depends_on=st.depends_on,
                  lean=st.detail.lean, lean_message=st.detail.lean_message, tactic=st.detail.tactic,
                  hints_revealed=st.hints)


def fallback_override(result: CheckResult, n: int, note: str, reason_for: Callable) -> CheckResult:
    out = result.model_copy(deep=True)
    for st in out.steps:
        if st.step == n:
            st.status, st.reason, st.hints = "verified", f"Accepted by your TA: {note}", []
            st.counterexample = st.passes_with = None
            st.depends_on = []
            st.detail.overridden_by = "ta"
            st.detail.mistake_type = None
        elif n in st.depends_on:
            st.depends_on = [k for k in st.depends_on if k != n]
            try:
                st.reason = reason_for(st.status, tactic=st.detail.tactic, depends_on=st.depends_on,
                                       passes_with=st.passes_with, counterexample=st.counterexample,
                                       inconsistent=st.detail.inconsistent)
            except Exception:
                if not st.depends_on:
                    st.reason = "Follows from the lines above."
    seen: list[str] = []
    for st in out.steps:
        if st.status == "missing_condition" and st.passes_with and st.passes_with not in seen:
            seen.append(st.passes_with)
    out.proved_under = seen
    return out


# ---------------------------------------------------------------- the supervisor


class Supervisor:
    def __init__(self, agents: Agents, *, max_actions: int = MAX_ACTIONS, max_seconds: float = MAX_SECONDS,
                 heartbeat: float = HEARTBEAT_SECONDS, agent_timeout: float = 300.0, max_runs: int = MAX_RUNS):
        self.agents = agents
        self.max_runs = max(1, int(max_runs))
        self.max_actions = max_actions
        self.max_seconds = max_seconds
        self.heartbeat = heartbeat
        self.agent_timeout = agent_timeout  # cap for student-triggered agent calls (hints, drafts)
        self.events = runlog.EventBus()
        # up to max_runs sessions at once; still one run per session at a time (start_run)
        self._executor = ThreadPoolExecutor(max_workers=self.max_runs, thread_name_prefix="supervisor")
        self._active: dict[str, Future] = {}
        self._active_lock = threading.Lock()
        self._acting: dict[str, int] = {}  # sid -> student/TA agent calls in progress (a model hint can take minutes)
        self.lean_warm: bool | None = None  # None: no warm-up was asked for; False: warming or failed; True: ready
        self.lean_status: str = "off"  # "off" | "warming" | "ready" | "failed"
        self.lean_error: str | None = None
        self.warm_up_seconds: float | None = None

    # ------------------------------------------------------------ runs

    def is_running(self, sid: str) -> bool:
        with self._active_lock:
            f = self._active.get(sid)
            return f is not None and not f.done()

    def start_run(self, sid: str) -> Future:
        with self._active_lock:
            f = self._active.get(sid)
            if f is not None and not f.done():
                return f
            f = self._executor.submit(self._run_safely, sid)
            self._active[sid] = f
            return f

    def is_active(self, sid: str) -> bool:
        """A supervisor run, or an agent call the student or TA caused (hints, a draft), is in progress."""
        if self.is_running(sid):
            return True
        with self._active_lock:
            return self._acting.get(sid, 0) > 0

    @contextlib.contextmanager
    def acting(self, sid: str, state: str):
        """Around a student/TA-triggered agent call: the stream and `progress` show it like a run, in a window
        of its own, closed by one `finished` event."""
        with self._active_lock:
            first = self._acting.get(sid, 0) == 0
            self._acting[sid] = self._acting.get(sid, 0) + 1
            if first:
                self.events.new_run(sid)
            window = self.events.window(sid)
        try:
            yield
        finally:
            with self._active_lock:
                self._acting[sid] -= 1
                last = self._acting[sid] == 0
            if last:
                # only into the window it opened: never into a run that started meanwhile
                self.events.emit_in_window(sid, window, state, "supervisor", "finished", "Done.")

    def warm(self) -> None:
        """Warm Lean up in the background (server start), so the first check does not pay about 25 s."""
        if self.agents.warm_up is None:
            return
        self.lean_warm, self.lean_status, self.lean_error = False, "warming", None
        start = time.monotonic()

        def go() -> None:
            try:
                self.agents.warm_up()
                self.warm_up_seconds = round(time.monotonic() - start, 1)
                self.lean_warm, self.lean_status = True, "ready"
            except Exception as e:  # noqa: BLE001 - reported in /health and logged; checks will fail clearly
                self.warm_up_seconds = round(time.monotonic() - start, 1)
                self.lean_warm, self.lean_status = False, "failed"
                self.lean_error = f"{type(e).__name__}"
                runlog.record_system({"event": "lean_warm_up_failed", "seconds": self.warm_up_seconds,
                                      "error": f"{type(e).__name__}: {e}"[:500]})

        threading.Thread(target=go, name="lean-warm-up", daemon=True).start()

    def wait(self, sid: str, timeout: float | None = None) -> None:
        with self._active_lock:
            f = self._active.get(sid)
        if f is not None:
            f.result(timeout=timeout)

    def recover(self) -> list[str]:
        """After a restart: pick up every run that was interrupted, where it stopped."""
        resumed = []
        for s in store.all_sessions():
            if s.state in store.RUNNING_STATES:
                self.events.new_run(s.id)
                self.events.emit(s.id, s.state, "supervisor", "decision", "Picking up where we stopped...")
                self._start_or_queue(s.id, s.state)
                resumed.append(s.id)
        return resumed

    def _run_safely(self, sid: str) -> None:
        try:
            self.run(sid)
        except Exception as e:  # a bug in the loop itself must still leave a clear state
            def fail(s: Session) -> None:
                s.state, s.message = "failed", MSG["check_failed"]
            try:
                store.mutate(sid, fail)
                self._log(sid, by="supervisor", decision="fail", why="supervisor error", outcome="error",
                          message=f"supervisor error: {type(e).__name__}", raw=f"{type(e).__name__}: {e}")
            finally:
                self.events.emit(sid, "failed", "supervisor", "finished", MSG["check_failed"])

    def run(self, sid: str) -> None:
        """The plan/act/observe loop for one session, until it rests or the budget is used up."""
        # The wall clock starts when the run starts in the worker, not when it was queued.
        def started(x: Session) -> None:
            x.budget.started_at, x.budget.ended_at = time.time(), None
        store.mutate(sid, started)
        try:
            for turn in range(1, MAX_TURNS + 1):
                s = store.load(sid)
                o = observe(s)
                d = plan(o)
                if d.stops:
                    self._rest(s, o, d, turn)
                    return
                self._act(s, o, d, turn)
            s = store.load(sid)
            self._rest(s, observe(s),
                       Decision("stop_budget", f"the loop reached its hard limit of {MAX_TURNS} turns"), MAX_TURNS + 1)
        finally:
            # The budget's clock stops with the run: time spent waiting for the student is not the run's time.
            try:
                store.mutate(sid, lambda x: setattr(x.budget, "ended_at", time.time()))
            except Exception:  # noqa: BLE001 - a damaged session file is reported elsewhere
                pass

    def _rest(self, s: Session, o: Observation, d: Decision, turn: int) -> None:
        sid = s.id
        if d.name == "wait_for_student" and s.state in store.RUNNING_STATES:
            # Checkpoint: a run reached formalising/checking without confirmed lines. Send it back to the student.
            def back(x: Session) -> None:
                x.state, x.message = "awaiting_confirmation", MSG["not_confirmed"]
            s = store.mutate(sid, back)
            message = "sent back to the confirm step"
        elif d.name == "stop_budget":
            def stop(x: Session) -> None:
                if x.state == "reading":
                    x.lines = [Line(n=1, text="", flag=MSG["unread_flag_time"])]
                    x.state, x.message, x.transcription_source = "awaiting_confirmation", MSG["read_failed"], "fallback"
                elif x.result is not None:
                    x.state = "done"
                else:
                    x.state, x.message = "failed", MSG["budget"]
            s = store.mutate(sid, stop)
            message = s.message or "stopped: budget used up"
        elif d.name == "fail":
            def fail(x: Session) -> None:
                x.state = "failed"
                x.message = x.message or (MSG["check_failed"] if x.spec is not None else MSG["formalise_failed"])
            s = store.mutate(sid, fail)
            message = s.message
        elif d.name == "finish":
            s = store.mutate(sid, lambda x: setattr(x, "state", "done"))
            message = "check finished"
        else:
            message = d.why
        self._log(sid, run=s.run, turn=turn, by="supervisor", observed=o.summary(), decision=d.name, why=d.why,
                  outcome="ok" if d.name in ("finish", "wait_for_student") else "skipped", message=message)
        self.events.emit(sid, s.state, "supervisor", "decision", _student_decision(d, s))
        self.events.emit(sid, s.state, "supervisor", "finished", s.message or "Done.")

    def _act(self, s: Session, o: Observation, d: Decision, turn: int) -> None:
        sid = s.id
        self.events.emit(sid, s.state, "supervisor", "decision", _student_decision(d, s))
        if d.charged:
            store.mutate(sid, lambda x: setattr(x.budget, "actions_used", x.budget.actions_used + 1))
        remaining = max(1.0, s.budget.seconds_max - o.seconds_used)
        base = dict(run=s.run, turn=turn, by="supervisor", observed=o.summary(), decision=d.name, why=d.why,
                    agent=d.agent)
        handler = getattr(self, f"_do_{d.name}")
        try:
            extra = handler(s, remaining) or {}
        except Exception as e:  # noqa: BLE001 - an agent failure, or output our own code could not use
            f = e if isinstance(e, AgentFailed) else AgentFailed("invalid", e)
            extra = self._after_failure(sid, d, f)
            extra.update(seconds=f.seconds, stats=f.stats)
        self._log(sid, **base, **extra)

    def _after_failure(self, sid: str, d: Decision, f: AgentFailed) -> dict:
        """An agent failed (an exception, a timeout, or output that breaks the contract). Record it in the
        session so the next plan() sees it and chooses: a fallback, a retry, or a clear failure."""
        safe = {"read": MSG["read_failed"], "formalise": MSG["formalise_failed"],
                "golden": MSG["formalise_failed"], "check": MSG["check_failed"]}.get(d.name, "")

        def note(x: Session) -> None:
            if d.name == "read":
                x.lines = [Line(n=1, text="", flag=MSG["unread_flag"])]
                x.state, x.message, x.transcription_source = "awaiting_confirmation", MSG["read_failed"], "fallback"
            elif d.name == "formalise":
                x.formalise_failed = True
                if f.kind == "unavailable":
                    x.message = MSG["model_unavailable"]
            elif d.name == "golden":
                x.golden_tried = True
                if x.spec is None:
                    x.message = MSG["formalise_failed"]
            elif d.name == "reformalise":
                x.reformalised = True  # keep the earlier spec; those steps become translation_failed
            elif d.name == "check":
                x.check_failures += 1
                x.message = MSG["check_failed"] if x.check_failures >= 2 else ""
            elif d.name == "remember":
                x.remembered = True
            elif d.name == "offer_escalation":
                x.offers_checked = True

        s = store.mutate(sid, note)
        self.events.emit(sid, s.state, d.agent or "supervisor", "error", safe or "That step did not work; moving on.")
        return {"action": ACTION_LABEL.get(d.name), "outcome": "timeout" if f.kind == "timeout" else "error",
                "message": f.summary(), "raw": f.raw()}

    # ------------------------------------------------------------ acting: one agent call per decision

    def call(self, sid: str, agent: str, label: str, fn: Callable, *args, timeout: float, state: str = "",
             progress: str = "", expect: type[BaseModel] | None = None,
             finished: Callable[[Any], str] | None = None, **kwargs) -> CallResult:
        """Run one agent function in its own thread, with a timeout, heartbeats on the event stream, and its
        model calls counted. With `expect`, the output is re-validated against that schema. `finished` turns the
        output into the "end" message (default: FINISHED[label]). Raises AgentFailed on any exception, timeout or
        invalid output."""
        box: dict = {}

        def target() -> None:
            stats = runlog.start_collecting()
            box["stats"] = stats
            try:
                box["value"] = fn(*args, **kwargs)
            except BaseException as e:  # noqa: BLE001 - every agent failure is handled the same way
                box["error"] = e
            finally:
                runlog.stop_collecting()

        t = threading.Thread(target=target, name=f"agent-{agent}", daemon=True)
        start = time.monotonic()
        t.start()
        self.events.emit(sid, state, agent, "start", progress or label)
        while True:
            elapsed = time.monotonic() - start
            t.join(max(0.01, min(self.heartbeat, timeout - elapsed)))
            elapsed = time.monotonic() - start
            if not t.is_alive():
                break
            if elapsed >= timeout:
                raise AgentFailed("timeout", TimeoutError(f"{label} took more than {timeout:.0f} s"), elapsed,
                                  box.get("stats"))
            self.events.emit(sid, state, agent, "heartbeat", progress or label, elapsed)
        stats = box.get("stats") or runlog.CallStats()
        if "error" in box:
            raise AgentFailed("error", box["error"], elapsed, stats)
        value = box.get("value")
        if expect is not None:
            try:
                value = coerce(expect, value)
            except (TypeError, ValueError) as e:
                raise AgentFailed("invalid", e, elapsed, stats) from None
        end = FINISHED.get(label, "Finished.")
        if finished is not None:
            try:
                end = finished(value) or end
            except Exception:  # noqa: BLE001 - a progress sentence must never fail the call
                pass
        self.events.emit(sid, state, agent, "end", end, elapsed)
        return CallResult(value, elapsed, stats)

    def _model_up(self) -> bool:
        try:
            return bool(self.agents.model_up())
        except Exception:  # noqa: BLE001
            return False

    def _do_read(self, s: Session, remaining: float) -> dict:
        if not self._model_up():
            def typed(x: Session) -> None:
                x.lines = [Line(n=1, text="", flag=MSG["unread_flag"])]
                x.state, x.message, x.transcription_source = ("awaiting_confirmation", MSG["reader_unavailable"],
                                                              "fallback")
            store.mutate(s.id, typed)
            return dict(action="read_images (not called)", source="fallback", outcome="fallback",
                        message="the model server is not reachable: the student types the lines")
        images = store.load_images(s.id, s.image_count)
        r = self.call(s.id, "vision", "read_images", self.agents.read_images, images, timeout=remaining,
                      state=s.state, progress=PROGRESS["read"], expect=Transcription,
                      context=" ".join(x for x in (s.context, s.claim) if x))
        tr: Transcription = r.value
        if not tr.lines:
            raise AgentFailed("invalid", ValueError("no lines"), r.seconds, r.stats)
        lines = [ln.model_copy(update={"n": i}) for i, ln in enumerate(tr.lines, 1)]

        def apply(x: Session) -> None:
            x.lines, x.transcription_source, x.state = lines, tr.source, "awaiting_confirmation"
            x.message = MSG["read_failed"] if tr.source == "fallback" else ""

        store.mutate(s.id, apply)
        flagged = sum(1 for ln in lines if ln.flag)
        return dict(action=f"read_images({s.image_count} image(s))", source=tr.source, seconds=r.seconds,
                    stats=r.stats, outcome="fallback" if tr.source == "fallback" else "ok",
                    message=f"{len(lines)} lines read, {flagged} flagged")

    def _valid_spec(self, spec: ProofSpec, s: Session, r: CallResult) -> ProofSpec:
        if [st.step for st in spec.steps] != list(range(1, len(s.lines) + 1)):
            raise AgentFailed("invalid", ValueError(f"spec has {len(spec.steps)} steps for {len(s.lines)} lines"),
                              r.seconds, r.stats)
        return spec

    def _guard(self, spec: ProofSpec) -> dict[int, str]:
        try:
            problems = self.agents.validate_spec(spec) or {}
            return {int(k): str(v) for k, v in dict(problems).items()}
        except Exception:
            return {}  # the checker runs the guard again itself; this is only for deciding a retry

    def _store_spec(self, s: Session, spec: ProofSpec, **flags) -> dict[int, str]:
        problems = self._guard(spec)

        def apply(x: Session) -> None:
            x.spec, x.guard_problems = spec, problems
            for k, v in flags.items():
                setattr(x, k, v)

        store.mutate(s.id, apply)
        return problems

    def _spec_message(self, spec: ProofSpec, problems: dict[int, str]) -> str:
        missing = [st.step for st in spec.steps if st.kind in ("claim", "assumption") and st.lean is None]
        bad = sorted(set(missing) | {k for k in problems if k > 0})
        return f"{len(spec.steps)} steps formalised" + (f", {len(bad)} without Lean {bad}" if bad else "")

    @staticmethod
    def _formalise_timeout(s: Session, remaining: float) -> float:
        return max(1.0, remaining - check_reserve(s.budget.seconds_max))

    @staticmethod
    def _trace_summary(trace: list[dict]) -> tuple[int, str, str]:
        """(Lean runs, a safe one-line summary, the raw trace for the JSONL file) from the Lean agent's trace."""
        events = [e.get("event") for e in trace if isinstance(e, dict)]
        lean_runs = events.count("lean_run")
        notes = []
        if events.count("model_call"):
            notes.append(f"{events.count('model_call')} model call(s)")
        if events.count("model_error"):
            notes.append(f"{events.count('model_error')} model error(s)")
        if lean_runs:
            notes.append(f"{lean_runs} compile check(s)")
        if "compile_errors" in events:
            notes.append("repair needed")
        if "unfaithful" in events:
            notes.append("unfaithful lines re-sent")
        try:
            raw = json.dumps(trace, ensure_ascii=False, default=str)[:4000]
        except (TypeError, ValueError):
            raw = ""
        return lean_runs, ", ".join(notes), raw

    def _formalise_call(self, s: Session, remaining: float, progress: str, **kw) -> tuple[CallResult, list]:
        trace: list = []
        if accepts(self.agents.formalise, "trace"):
            kw["trace"] = trace
        r = self.call(s.id, "lean", "formalise", self.agents.formalise, s.lines, s.context, s.claim,
                      timeout=self._formalise_timeout(s, remaining), state=s.state, progress=progress,
                      expect=ProofSpec, finished=translated_message, **kw)
        return r, trace

    def _needs_model(self, s: Session) -> bool:
        """False when the Lean agent will answer from the golden store (MARGIN_GOLDEN and the lines match)."""
        try:
            return not (config.GOLDEN and self.agents.golden(s.lines) is not None)
        except Exception:  # noqa: BLE001
            return True

    @staticmethod
    def _fallback_message(trace: list) -> str:
        """Why the Lean agent gave its fallback: the model was not reachable, or it answered and nothing usable came
        back. Read from its trace."""
        events = [e.get("event") for e in trace if isinstance(e, dict)]
        if "model_error" in events and "model_call" not in events:
            return MSG["model_unavailable"]
        return MSG["untranslatable"]

    def _do_formalise(self, s: Session, remaining: float) -> dict:
        if self._needs_model(s) and not self._model_up():
            store.mutate(s.id, lambda x: setattr(x, "message", MSG["model_unavailable"]))
            raise AgentFailed("unavailable", ConnectionError("the model server is not reachable"))
        r, trace = self._formalise_call(s, remaining, PROGRESS["formalise"])
        spec = self._valid_spec(r.value, s, r)
        problems = self._store_spec(s, spec, message=self._fallback_message(trace) if spec.source == "fallback"
                                    else "")
        lean_runs, notes, raw = self._trace_summary(trace)
        if spec.source == "golden":  # MARGIN_GOLDEN: the Lean agent answered from the stored formalisation
            message = "golden hit: the stored formalisation of these lines was used, no model call; "
        else:
            message = ""
        message += self._spec_message(spec, problems) + (f" ({notes})" if notes else "")
        return dict(action=f"formalise({len(s.lines)} lines)", source=spec.source, seconds=r.seconds, stats=r.stats,
                    retries=max(0, spec.attempts - 1), outcome="fallback" if spec.source == "fallback" else "ok",
                    lean_runs=lean_runs, message=message, raw=raw)

    def _do_reformalise(self, s: Session, remaining: float) -> dict:
        o = observe(s)
        only = None if o.binders_bad else o.untranslated
        if not self._model_up():
            store.mutate(s.id, lambda x: setattr(x, "reformalised", True))
            return dict(action=f"formalise(only_steps={only}) (not called)", source=None, outcome="skipped",
                        message="the model server is not reachable: no retry; those lines stay translation_failed")
        r, trace = self._formalise_call(s, remaining, reformalise_progress(s), only_steps=only, previous=s.spec)
        spec = self._valid_spec(r.value, s, r)
        problems = self._store_spec(s, spec, reformalised=True)
        lean_runs, notes, raw = self._trace_summary(trace)
        fixed = [n for n in o.untranslated if (st := next((x for x in spec.steps if x.step == n), None)) and st.lean]
        return dict(action=f"formalise(only_steps={only})", source=spec.source, seconds=r.seconds, stats=r.stats,
                    retries=max(0, spec.attempts - (s.spec.attempts if s.spec else 0) - 1), lean_runs=lean_runs,
                    message=f"{len(fixed)} of {len(o.untranslated)} retried step(s) now translated; "
                            + self._spec_message(spec, problems) + (f" ({notes})" if notes else ""), raw=raw)

    def _do_golden(self, s: Session, remaining: float) -> dict:
        r = self.call(s.id, "lean", "golden", self.agents.golden, s.lines, timeout=min(remaining, 30),
                      state=s.state, progress=PROGRESS["golden"])
        if r.value is None:
            store.mutate(s.id, lambda x: setattr(x, "golden_tried", True))
            return dict(action="golden_lookup", source=None, seconds=r.seconds, outcome="skipped",
                        message="no stored formalisation matches these lines")
        try:
            spec = coerce(ProofSpec, r.value)
        except (TypeError, ValueError) as e:
            raise AgentFailed("invalid", e, r.seconds, r.stats) from None
        spec = self._valid_spec(spec, s, r).model_copy(update={"source": "golden"})
        self._store_spec(s, spec, golden_tried=True, formalise_failed=False, reformalised=True, message="")
        return dict(action="golden_lookup", source="golden", seconds=r.seconds, outcome="fallback",
                    message="golden fallback: the stored formalisation of these lines was used instead")

    def _do_check(self, s: Session, remaining: float) -> dict:
        store.mutate(s.id, lambda x: setattr(x, "state", "checking"))
        r = self.call(s.id, "checker", "check_proof", self.agents.check_proof, s.spec, timeout=remaining,
                      state="checking", progress=PROGRESS["check"], expect=CheckResult)
        res: CheckResult = r.value
        want = [st.step for st in s.spec.steps]
        if [x.step for x in res.steps] != want:
            raise AgentFailed("invalid", ValueError("check result does not match the steps"), r.seconds, r.stats)
        for st in res.steps:
            st.hints = []  # revealed hints only; the checker leaves this empty anyway

        def apply(x: Session) -> None:
            x.result, x.message = res, ""

        store.mutate(s.id, apply)
        counts: dict[str, int] = {}
        for st in res.steps:
            counts[st.status] = counts.get(st.status, 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in counts.items())
        return dict(action=f"check_proof({len(want)} steps)", source="code", seconds=r.seconds, stats=r.stats,
                    lean_runs=res.lean_runs, message=f"{summary}; reaches_claim={res.reaches_claim}, "
                                                     f"proved_under={res.proved_under}")

    def _do_remember(self, s: Session, remaining: float) -> dict:
        res = s.result.model_copy(deep=True)
        r = self.call(s.id, "memory", "classify_mistake", memory.classify_result, res, self.agents.classify_mistake,
                      timeout=min(remaining, 30), state=s.state, progress=PROGRESS["remember"])
        found, failures = r.value
        types = [mt for _, mt in found]
        prof = memory.record_session(s.student_id, s.counted_mistakes, types)

        def apply(x: Session) -> None:
            if x.result is not None:
                by_step = dict(found)
                for st in x.result.steps:
                    st.detail.mistake_type = by_step.get(st.step, st.detail.mistake_type)
            x.counted_mistakes, x.remembered = types, True

        store.mutate(s.id, apply)
        spotted = [f"{mt} (seen {prof.mistake_counts.get(mt, 0)}x" +
                   (": pattern spotted)" if prof.mistake_counts.get(mt, 0) >= memory.PATTERN_AT else ")")
                   for mt in dict.fromkeys(types)]
        for mt in dict.fromkeys(types):
            msg = memory.pattern_message(mt, prof.mistake_counts.get(mt, 0))
            if msg:
                self.events.emit(s.id, s.state, "memory", "end", msg)
        return dict(action=f"classify_mistake({[n for n, _ in found] or 'no problem steps'})", source="code",
                    seconds=r.seconds, outcome="fallback" if failures else "ok",
                    message=(", ".join(spotted) or "no mistakes to record")
                    + (f"; classifier failed or gave an unknown type on {failures} step(s)" if failures else ""))

    def _trigger(self, step: StepResult, *, hints_shown: int, still_stuck: bool, disputed: bool) -> tuple[str | None, str]:
        try:
            trig = self.agents.should_escalate(step, hints_shown=hints_shown, still_stuck=still_stuck,
                                               disputed=disputed)
            if trig is None or trig in TRIGGERS:
                return trig, "code"
        except Exception:
            pass
        return fallback_trigger(step, hints_shown, still_stuck, disputed), "fallback"

    def _do_offer_escalation(self, s: Session, remaining: float) -> dict:
        offered, sources = [], set()
        for st in s.result.steps:
            if st.status not in AUTO_ESCALATE:
                continue
            trig, src = self._trigger(st, hints_shown=len(st.hints), still_stuck=False, disputed=False)
            sources.add(src)
            if trig and self._open_escalation_for(s, st.step) is None:
                offered.append((st.step, trig))

        too_many = len(offered) > MAX_LINE_OFFERS
        lines_text = _lines_phrase([n for n, _ in offered]) if too_many else ""

        def apply(x: Session) -> None:
            if too_many:
                x.message = (f"We could not check {lines_text}. That is usually our limitation, not your mistake. "
                             "You can ask your TA about any line with “I think this line is right”.")
            else:
                for n, trig in offered:
                    x.escalations.append(EscalationRecord(id=store.new_id("e"), session_id=x.id, step=n,
                                                          trigger=trig, run=x.run))
            x.offers_checked = True

        store.mutate(s.id, apply)
        if too_many:
            return dict(action="should_escalate(each not_justified/translation_failed step)", source="code",
                        outcome="ok", message=f"{len(offered)} lines need a TA (more than {MAX_LINE_OFFERS}): one "
                                              "message instead of one offer per line")
        if offered:
            self.events.emit(s.id, s.state, "escalation", "end",
                             f"Your TA can look at line(s) {', '.join(str(n) for n, _ in offered)} for you.")
        return dict(action="should_escalate(each not_justified/translation_failed step)",
                    source="fallback" if "fallback" in sources else "code",
                    outcome="fallback" if "fallback" in sources else "ok",
                    message=f"offers for steps {[n for n, _ in offered]}" if offered else "no offers needed")

    @staticmethod
    def _open_escalation_for(s: Session, n: int) -> EscalationRecord | None:
        """The line's escalation in this check that blocks a new one: offered, opened, sent, or denied (the TA has
        answered and the verdict stands). A resolved one does not block: the line is accepted."""
        return next((e for e in s.escalations if e.step == n and e.run == s.run
                     and e.status not in ("resolved", "stale")), None)

    # ------------------------------------------------------------ logging helper

    def _log(self, sid: str, **kw) -> dict:
        if "run" not in kw:
            try:
                kw["run"] = store.load(sid).run
            except KeyError:
                kw["run"] = None
        return runlog.record(sid, runlog.make_entry(**kw))

    # ------------------------------------------------------------ student and TA actions

    def progress(self, sid: str) -> dict | None:
        if not self.is_active(sid):
            return None
        return self.events.latest(sid)

    def public(self, s: Session) -> dict:
        return s.public(self.progress(s.id))

    def create_session(self, *, lines: list[str] | None = None, images: list[bytes] | None = None,
                       context: str = "", claim: str = "", title: str = "", student_id: str = "local") -> Session:
        sid = store.new_id("s")
        common = dict(id=sid, student_id=student_id or "local", context=context, claim=claim,
                      title=title or claim, budget=store.Budget(actions_max=self.max_actions,
                                                                seconds_max=self.max_seconds))
        if images:
            s = Session(state="reading", source="photo", image_count=len(images), run=1, **common)
            store.save_images(sid, images)
            store.save(s)
            self.events.new_run(sid)
            self.events.emit(sid, "reading", "supervisor", "decision", "Photo received.")
            self._start_or_queue(sid, "reading")
            return s
        texts = list(lines or [])
        if not texts or not any(t.strip() for t in texts):
            raise ApiError(400, "Please type at least one line.")
        s = Session(state="awaiting_confirmation", source="typed", transcription_source="typed",
                    lines=[Line(n=i, text=t) for i, t in enumerate(texts, 1)], **common)
        store.save(s)
        return s

    def load(self, sid: str) -> Session:
        try:
            return store.load(sid)
        except KeyError:
            raise ApiError(404, "There is no such session.") from None

    def confirm_lines(self, sid: str, lines: list[dict]) -> Session:
        """The confirm checkpoint. The only way (besides POST /check's typed lines) to set `confirmed`.
        Holds the session's action lock, so it never interleaves with a hint, an escalation step or an override."""
        with store.lock(f"actions:{sid}"):
            s = self.load(sid)
            if s.state in store.RUNNING_STATES or self.is_active(sid):  # a run, or a hint/draft being written
                raise ApiError(409, "Please wait: we are still working on this proof.")
            if not lines:
                raise ApiError(400, "Please give at least one line.")
            new_lines = []
            for i, ln in enumerate(lines, 1):
                text = str(ln.get("text", "")).strip()
                unreadable = bool(ln.get("unreadable", False))
                if not text and not unreadable:
                    raise ApiError(400, f"Line {i} is empty. Type it, delete it, or mark it as unreadable.")
                old = s.lines[i - 1] if i <= len(s.lines) else None
                new_lines.append(Line(n=i, text=text, unreadable=unreadable, page=old.page if old else None))

            self.events.new_run(sid)  # before the state changes, so no stream ever replays the previous run

            def apply(x: Session) -> None:
                x.lines, x.confirmed, x.state, x.message = new_lines, True, "formalising", ""
                x.run += 1
                x.budget = store.Budget(actions_max=self.max_actions, seconds_max=self.max_seconds)
                x.spec, x.guard_problems, x.result = None, {}, None
                x.formalise_failed = x.golden_tried = x.reformalised = x.remembered = x.offers_checked = False
                x.check_failures = 0
                x.ladders = {}
                # Offers and drafts of the old result go; a sent escalation is closed as stale, so the TA can
                # never act on a line number that now means a different line.
                kept = []
                for e in x.escalations:
                    if e.status == "sent":
                        e.status, e.updated_at = "stale", store.now_iso()
                    if e.status in ("stale", *store.DECIDED):
                        kept.append(e)
                x.escalations = kept

            s = store.mutate(sid, apply)
            self._log(sid, run=s.run, by="student", observed=f"{len(new_lines)} lines submitted at the confirm step",
                      decision="confirm", why="the student confirmed the lines: the check may start",
                      message=f"{sum(1 for ln in new_lines if ln.unreadable)} marked unreadable")
            self._start_or_queue(sid, s.state)
            return s

    def _busy(self, sid: str | None = None) -> bool:
        """Would a new run have to wait? True when max_runs runs of other sessions are going or queued."""
        with self._active_lock:
            return sum(1 for k, f in self._active.items() if k != sid and not f.done()) >= self.max_runs

    def _start_or_queue(self, sid: str, state: str) -> None:
        if self._busy(sid):
            self.events.emit(sid, state, "supervisor", "decision", "Another proof is being checked: yours is next.")
        self.start_run(sid)

    def check_sync(self, lines: list[str], context: str = "", claim: str = "", student_id: str = "local",
                   title: str = "") -> Session:
        s = self.create_session(lines=lines, context=context, claim=claim, student_id=student_id, title=title)
        self.confirm_lines(s.id, [{"text": t, "unreadable": not t.strip()} for t in lines])
        self.wait(s.id, timeout=self.max_seconds + 60)
        return store.load(s.id)

    def _require_done(self, s: Session) -> None:
        if s.state != "done" or s.result is None:
            raise ApiError(409, "This proof has not been checked yet.")

    def _require_step(self, s: Session, n: int) -> StepResult:
        st = s.step(n)
        if st is None:
            raise ApiError(404, f"There is no line {n}.")
        return st

    @staticmethod
    def _same_run(x: Session, run: int) -> None:
        """Inside a write: refuse if the session moved on (a re-check started) since the action began."""
        if x.run != run or x.state != "done" or x.result is None:
            raise ApiError(409, MSG["rechecking"])

    def hint(self, sid: str, n: int) -> Session:
        # One hint request per line at a time, so concurrent clicks reveal hints in order and write one ladder.
        # The action lock is not held while the tutor writes the ladder (a model call); the write re-checks.
        with store.lock(f"hint:{sid}:{n}"):
            with store.lock(f"actions:{sid}"):
                s = self.load(sid)
                self._require_done(s)
                st = self._require_step(s, n)
                if not hintable(st):
                    raise ApiError(409, "There are no hints for this line.")
                shown = len(st.hints)
                if shown >= 3:
                    raise ApiError(409, "You have seen all three hints for this line.")
                run, ladder, result = s.run, s.ladders.get(n), s.result
            entry: dict = dict(by="student", decision="hint",
                               observed=f"hint requested on line {n} ({st.status}), {shown} of 3 revealed")
            if ladder is None:
                # Memory first: the mistake was classified and counted after the check (the `remember` turn), so
                # the profile the tutor adapts to already includes this line; ladders_started is counted after.
                profile = store.load_profile(s.student_id)
                included = bool(st.detail.mistake_type) and st.detail.mistake_type in s.counted_mistakes
                kw: dict = {}
                trace: list = []
                if accepts(self.agents.make_hints, "profile_includes_this_step"):
                    kw["profile_includes_this_step"] = included
                entry.update(agent="tutor", action=f"make_hints(step {n})",
                             why="first hint request on this line: write the ladder")
                if accepts(self.agents.make_hints, "trace"):
                    kw["trace"] = trace
                if (config.HINTS_MODE != "template" and accepts(self.agents.make_hints, "mode")
                        and not self._model_up()):
                    kw["mode"] = "template"  # an unreachable model would take minutes to fail
                    entry["why"] = "first hint request on this line: model not reachable, template ladder"

                try:
                    with self.acting(sid, s.state):
                        r = self.call(sid, "tutor", "make_hints", self.agents.make_hints, st, result, profile,
                                      timeout=self.agent_timeout, state=s.state, progress=PROGRESS["tutor"],
                                      expect=HintLadder, **kw)
                    ladder = r.value
                    if len(ladder.hints) != 3 or not all(h.strip() for h in ladder.hints):
                        raise AgentFailed("invalid", ValueError(f"ladder has {len(ladder.hints)} usable hints"),
                                          r.seconds, r.stats)
                    rejected = self._critic_summary(trace)
                    entry.update(source=ladder.source, seconds=r.seconds, stats=r.stats,
                                 critic_rejections=ladder.critic_rejections,
                                 message=f"ladder written ({ladder.source}, {ladder.critic_rejections} critic "
                                         f"rejection(s){': ' + rejected if rejected else ''}); hint 1 revealed",
                                 raw=json.dumps(trace, ensure_ascii=False, default=str)[:4000] if trace else None)
                except AgentFailed as f:
                    if f.kind == "error" and isinstance(f.error, ValueError):
                        raise ApiError(409, "There are no hints for this line.") from None  # the tutor's rule
                    ladder = fallback_ladder(st)
                    entry.update(source="fallback", outcome="fallback", seconds=f.seconds, stats=f.stats,
                                 message=f"tutor {f.summary()}; fallback ladder used; hint 1 revealed", raw=f.raw())
            else:
                entry.update(why="ladder exists: reveal the next hint", source="code",
                             message=f"hint {shown + 1} revealed")

            with store.lock(f"actions:{sid}"):
                def apply(x: Session) -> None:
                    self._same_run(x, run)
                    step = x.step(n)
                    if step is None or len(step.hints) != shown:
                        raise ApiError(409, MSG["rechecking"])
                    # the line may have changed while the ladder was written (a TA override): hints only for the
                    # line as it was when the student asked
                    if (not hintable(step) or step.status != st.status or step.reason != st.reason
                            or step.depends_on != st.depends_on):
                        raise ApiError(409, "This line has changed: there are no hints for it now.")
                    x.ladders[n] = ladder
                    step.hints.append(ladder.hints[shown])

                s = store.mutate(sid, apply)
                memory.note_hint(s.student_id, first_on_step=shown == 0)
                self._log(sid, **entry)
                return s

    @staticmethod
    def _critic_summary(trace: list) -> str:
        """Why the critic rejected the model's ladders, as the critic's own category labels (e.g. "fix", "new_maths",
        "shape"): safe for the panel, since the rejected hints themselves may contain the fix."""
        out = []
        for i, e in enumerate(x for x in trace if isinstance(x, dict) and x.get("problems")):
            kinds = sorted({str(pr).split(":", 1)[0].strip() for pr in e["problems"]})
            out.append(f"attempt {e.get('attempt', i + 1)}: {', '.join(kinds)}")
        return "; ".join(out)

    def stuck(self, sid: str, n: int) -> Session:
        return self._escalation_request(sid, n, disputed=False, message="")

    def dispute(self, sid: str, n: int, message: str) -> Session:
        return self._escalation_request(sid, n, disputed=True, message=message.strip())

    def _escalation_request(self, sid: str, n: int, *, disputed: bool, message: str) -> Session:
        with store.lock(f"actions:{sid}"):
            s = self.load(sid)
            self._require_done(s)
            st = self._require_step(s, n)
            run = s.run
            name = "dispute" if disputed else "stuck"
            if not disputed and st.status == "verified" and st.depends_on:
                # the line itself is valid; the problem is the line it rests on, which has its own hints and offer
                rests = _lines_phrase(st.depends_on)
                s.notice = (f"Line {n} is a valid step, but it rests on {rests}, which has a problem. Work on "
                            f"{rests} first: its hints, and asking your TA, are there.")
                self._log(sid, by="student", decision=name, agent=None, source="code",
                          observed=f"stuck on line {n} (verified, rests on {st.depends_on}) after "
                                   f"{len(st.hints)} of 3 hints",
                          why="the line is valid; point the student to the line it rests on, no offer",
                          message=f"pointed to {rests}")
                return s
            trig, src = self._trigger(st, hints_shown=len(st.hints), still_stuck=not disputed, disputed=disputed)
            existing = self._open_escalation_for(s, n)
            if trig and existing is None:
                def apply(x: Session) -> None:
                    self._same_run(x, run)
                    x.escalations.append(EscalationRecord(id=store.new_id("e"), session_id=sid, step=n, trigger=trig,
                                                          student_message=message, run=run))
                s = store.mutate(sid, apply)
                msg = f"offer {s.escalations[-1].id} created ({trig})"
            elif trig:
                if disputed and message and not existing.student_message and existing.status in ("offered", "opened"):
                    def add_msg(x: Session) -> None:
                        x.escalation(existing.id).student_message = message
                    s = store.mutate(sid, add_msg)
                msg = f"offer {existing.id} already exists for this line"
            else:
                msg = "no escalation rule fired"
            self._log(sid, by="student", decision=name, agent="escalation", source=src,
                      outcome="fallback" if src == "fallback" else "ok",
                      action=f"should_escalate(step {n}, hints_shown={len(st.hints)}, "
                             f"{'disputed' if disputed else 'still_stuck'})",
                      observed=f"{name} on line {n} ({st.status}) after {len(st.hints)} of 3 hints",
                      why=f"escalation rule: {trig}" if trig else "escalation rules did not fire", message=msg)
            return s

    def _require_escalation(self, s: Session, eid: str) -> EscalationRecord:
        e = s.escalation(eid)
        if e is None:
            raise ApiError(404, "There is no such escalation.")
        return e

    def open_escalation(self, sid: str, eid: str) -> EscalationRecord:
        """Opening writes the draft. This is what makes "sent" possible (the student has seen the draft)."""
        with store.lock(f"actions:{sid}"):
            s = self.load(sid)
            e = self._require_escalation(s, eid)
            if e.draft is not None:
                return e
            if s.result is None or s.state != "done" or e.run != s.run:
                raise ApiError(409, MSG["rechecking"])
            st = s.step(e.step)
            esc = Escalation(step=e.step, trigger=e.trigger, student_message=e.student_message)
            entry = dict(by="student", decision="open", agent="escalation", action=f"draft_email(step {e.step})",
                         observed=f"escalation {eid} {e.status}, no draft",
                         why="the student opened the offer: write the draft now")
            try:
                # The title defaults to the claim; pass it only when it is a real name, or the email says it twice.
                title = s.title if s.title.strip() != s.claim.strip() else ""
                with self.acting(sid, s.state):  # the model polish (MARGIN_TA_EMAIL_MODE=model) can take a while
                    r = self.call(sid, "escalation", "draft_email", self.agents.draft_email, esc, s.result, title,
                                  claim=s.claim, context=s.context, timeout=self.agent_timeout, state=s.state,
                                  expect=EmailDraft)
                draft = r.value
                if not draft.body.strip():
                    raise AgentFailed("invalid", ValueError("empty draft"), r.seconds, r.stats)
                entry.update(source=draft.source, seconds=r.seconds, stats=r.stats, message="draft written")
            except AgentFailed as f:
                draft = fallback_draft(e, st, s)
                entry.update(source="fallback", outcome="fallback", seconds=f.seconds, stats=f.stats,
                             message=f"draft_email {f.summary()}; fallback template used", raw=f.raw())
            run = s.run

            def apply(x: Session) -> None:
                self._same_run(x, run)
                y = x.escalation(eid)
                y.draft, y.status, y.updated_at = draft, "opened", store.now_iso()
                y.to = y.to or config.TA_EMAIL

            s = store.mutate(sid, apply)
            self._log(sid, **entry)
            return s.escalation(eid)

    def edit_escalation(self, sid: str, eid: str, subject: str | None, body: str | None,
                        to: str | None) -> EscalationRecord:
        with store.lock(f"actions:{sid}"):
            s = self.load(sid)
            e = self._require_escalation(s, eid)
            if e.status != "opened" or e.draft is None:
                raise ApiError(409, "Open the email first." if e.status == "offered" else "This email was already sent.")

            def apply(x: Session) -> None:
                y = x.escalation(eid)
                y.draft = EmailDraft(subject=subject if subject is not None else y.draft.subject,
                                     body=body if body is not None else y.draft.body, source=y.draft.source)
                if to is not None:
                    y.to = to.strip()
                y.updated_at = store.now_iso()

            return store.mutate(sid, apply).escalation(eid)

    def send_escalation(self, sid: str, eid: str, to: str | None = None) -> EscalationRecord:
        with store.lock(f"actions:{sid}"):
            s = self.load(sid)
            e = self._require_escalation(s, eid)
            if e.status == "offered" or e.draft is None:
                raise ApiError(409, "Please open and read the email before sending it.")
            if e.status in ("sent", "stale", *store.DECIDED):
                return e
            address = ((to if to is not None else e.to) or config.TA_EMAIL).strip()
            entry = dict(by="student", decision="send", agent="escalation", action="handoff(draft)",
                         observed=f"question about line {e.step} ready",
                         why="the student pressed Confirm send")
            try:
                r = self.call(sid, "escalation", "handoff", self.agents.handoff, e.draft, address,
                              timeout=self.agent_timeout, state=s.state)
                value = r.value
                if (not isinstance(value, tuple) or len(value) != 2 or not all(isinstance(v, str) for v in value)
                        or not value[0].startswith("mailto:")):
                    raise AgentFailed("invalid", TypeError("handoff did not return (mailto, eml)"), r.seconds, r.stats)
                mailto, eml = value  # the .eml is served exactly as the escalation module wrote it (UTF-8 text)
                entry.update(source="code", seconds=r.seconds, message="in the TA's inbox")
            except AgentFailed as f:
                if f.kind == "error" and isinstance(f.error, NotImplementedError):
                    mailto, eml = fallback_handoff(e.draft, address)  # raises ApiError(400) on a bad address
                    entry.update(source="fallback", outcome="fallback", message="handoff missing; fallback used",
                                 raw=f.raw())
                elif f.kind == "error" and isinstance(f.error, ValueError):
                    self._log(sid, **entry, outcome="error", message="the address was refused", raw=f.raw())
                    raise ApiError(400, "That does not look like an email address. Please check the To field.") \
                        from None
                else:
                    self._log(sid, **entry, outcome="error", message=f.summary(), raw=f.raw())
                    raise ApiError(503, "We could not prepare the email right now. Please try again.") from None

            def apply(x: Session) -> None:
                y = x.escalation(eid)
                if y.status != "opened":
                    raise ApiError(409, MSG["rechecking"])
                y.to, y.mailto, y.eml, y.status, y.updated_at = address, mailto, eml, "sent", store.now_iso()

            s = store.mutate(sid, apply)
            self._log(sid, **entry)
            return s.escalation(eid)

    # ------------------------------------------------------------ TA side

    def _find_escalation(self, eid: str) -> tuple[Session, EscalationRecord]:
        for s in store.all_sessions():
            e = s.escalation(eid)
            if e is not None:
                return s, e
        raise ApiError(404, "There is no such escalation.")

    def ta_list(self) -> dict:
        items = []
        for s in store.all_sessions():
            for e in s.escalations:
                if e.status not in ("sent", "stale", *store.DECIDED):
                    continue
                st = s.step(e.step) if e.run == s.run else None
                items.append({"id": e.id, "session_id": s.id, "student_id": s.student_id, "title": s.title,
                              "step": e.step, "student_line": st.student_line if st else "",
                              "status_of_step": st.status if st else None, "trigger": e.trigger,
                              "status": e.status, "updated_at": e.updated_at})
        items.sort(key=lambda i: i["updated_at"], reverse=True)
        return {"escalations": items}

    def ta_detail(self, eid: str) -> dict:
        s, e = self._find_escalation(eid)
        if e.status not in ("sent", "stale", *store.DECIDED):
            raise ApiError(404, "There is no such escalation.")  # the TA never sees what the student has not sent
        if e.run != s.run or s.result is None or s.step(e.step) is None:
            raise ApiError(409, "The student has changed this proof since sending this question.")
        try:
            view = coerce(TAView, self.agents.ta_view(s.result, e.step))
        except Exception:
            view = fallback_ta_view(s.result, e.step)
        view = view.model_copy(update={"lean_message": strip_markers(view.lean_message)})
        return {"escalation": e.public(), "session_id": s.id, "title": s.title, "context": s.context,
                "claim": s.claim, "steps": s.public_result()["steps"], "view": view.model_dump()}

    @staticmethod
    def _require_decidable(s: Session, e: EscalationRecord) -> None:
        """The 409s shared by override and deny: only a sent escalation, on the proof as it was checked, can be
        decided, and only once."""
        if e.status in store.DECIDED:
            raise ApiError(409, "This escalation has already been answered.")
        if e.status == "stale":
            raise ApiError(409, "The student has changed this proof since sending this question.")
        if e.status != "sent":
            raise ApiError(409, "The student has not sent this escalation yet.")
        if e.run != s.run or s.state != "done" or s.result is None or s.step(e.step) is None:
            raise ApiError(409, MSG["rechecking"])

    def override(self, eid: str, note: str | None = None) -> dict:
        """The TA accepts the line. Only a sent escalation of the current run can be resolved; the note is optional
        (none: the line's reason is "Accepted by your TA.")."""
        note = (note or "").strip()
        s, _ = self._find_escalation(eid)
        with store.lock(f"actions:{s.id}"):
            s = self.load(s.id)
            e = s.escalation(eid)
            self._require_decidable(s, e)
            run = s.run
            entry = dict(by="ta", decision="override", agent="escalation", action=f"apply_override(step {e.step})",
                         observed=f"escalation {eid} sent, TA note {'given' if note else 'not given'}",
                         why=f"the TA accepted line {e.step}" + (" with a note" if note else ""))
            before = s.result
            # escalation.apply_override requires a note; without one, accept with a placeholder and set the reason
            # to exactly "Accepted by your TA." below
            call_note = note or "This step is fine."
            try:
                r = self.call(s.id, "escalation", "apply_override", self.agents.apply_override, before, e.step,
                              call_note, timeout=self.agent_timeout, state=s.state, expect=CheckResult)
                new = r.value
                if [x.step for x in new.steps] != [x.step for x in before.steps]:
                    raise AgentFailed("invalid", ValueError("override changed the steps"), r.seconds, r.stats)
                entry.update(source="code", seconds=r.seconds, message="")
            except AgentFailed as f:
                new = fallback_override(before, e.step, call_note, self.agents.reason_for)
                entry.update(source="fallback", outcome="fallback", message=f"apply_override {f.summary()}; ",
                             raw=f.raw())
            if not note:
                for st in new.steps:
                    if st.step == e.step:
                        st.reason = "Accepted by your TA."
            freed = [x.step for x in before.steps if e.step in x.depends_on]
            dropped: list[int] = []

            def apply(x: Session) -> None:
                self._same_run(x, run)
                x.result = new
                x.ladders.pop(e.step, None)
                y = x.escalation(eid)
                y.status, y.ta_note, y.ta_hint, y.updated_at = "resolved", note or None, None, store.now_iso()
                # offers not sent yet on lines the override fixed (a problem before, plainly verified now) go, as a
                # re-check would drop them; a dispute on a line that was fine all along stays
                was_fine = {st.step for st in before.steps if st.status == "verified" and not st.depends_on}
                fine = {st.step for st in new.steps if st.status == "verified" and not st.depends_on} - was_fine
                kept = []
                for other in x.escalations:
                    if other.id != eid and other.status in ("offered", "opened") and other.step in fine:
                        dropped.append(other.step)
                        continue
                    kept.append(other)
                x.escalations = kept

            s = store.mutate(s.id, apply)
            entry["message"] += (f"line {e.step} accepted; lines {freed} no longer depend on it; "
                                 f"proved_under now {new.proved_under}"
                                 + (f"; unsent offers on lines {sorted(set(dropped))} dropped" if dropped else ""))
            self._log(s.id, **entry)
            self.events.emit(s.id, s.state, "escalation", "end", f"Your TA accepted line {e.step}.")
            return self.ta_detail(eid)

    def deny(self, eid: str, note: str | None, hint: str | None = None) -> dict:
        """The TA keeps margin's verdict, with a reason (required) and an optional hint. The line is untouched:
        status, reason, counterexample, passes_with, depends_on and the hints revealed so far. No agent, no Lean."""
        note = (note or "").strip()
        if not note:
            raise ApiError(400, "Please write a note for the student explaining why the verdict stands.")
        hint = (hint or "").strip() or None
        s, _ = self._find_escalation(eid)
        with store.lock(f"actions:{s.id}"):
            s = self.load(s.id)
            e = s.escalation(eid)
            self._require_decidable(s, e)
            run = s.run

            def apply(x: Session) -> None:
                self._same_run(x, run)
                y = x.escalation(eid)
                if y.status != "sent":
                    raise ApiError(409, "This escalation has already been answered.")
                y.status, y.ta_note, y.ta_hint, y.updated_at = "denied", note, hint, store.now_iso()

            s = store.mutate(s.id, apply)
            self._log(s.id, by="ta", decision="deny", agent=None, source="code",
                      observed=f"escalation {eid} sent, TA note given" + (", with a hint" if hint else ""),
                      why=f"the TA kept the verdict on line {e.step}",
                      message=f"line {e.step} unchanged; the TA's note" + (" and hint" if hint else "")
                              + " shown to the student")
            self.events.emit(s.id, s.state, "escalation", "end", f"Your TA answered your question on line {e.step}.")
            return self.ta_detail(eid)

    # ------------------------------------------------------------ memory and log views

    def patterns(self, student_id: str) -> dict:
        return memory.patterns(student_id, self.agents.practice_questions)

    def log_view(self, sid: str) -> dict:
        s = self.load(sid)
        return {"session_id": sid, "entries": s.log, "totals": runlog.totals(s.log), "budget": s.budget.public()}


def _lines_phrase(ns: list[int]) -> str:
    if not ns:
        return ""
    if len(ns) == 1:
        return f"line {ns[0]}"
    return "lines " + ", ".join(str(n) for n in ns[:-1]) + f" and {ns[-1]}"


def _untranslated(spec: ProofSpec | None) -> list[int]:
    """The lines that need Lean (claims and assumptions) and have none."""
    if spec is None:
        return []
    return [st.step for st in spec.steps if st.kind in ("claim", "assumption") and st.lean is None]


def translated_message(spec: Any) -> str:
    """The Lean translator's finished message: honest about lines still without Lean, calm while a retry may come."""
    if not isinstance(spec, ProofSpec):
        return FINISHED["formalise"]
    need = [st.step for st in spec.steps if st.kind in ("claim", "assumption")]
    missing = _untranslated(spec)
    if not missing:
        return FINISHED["formalise"]
    if len(missing) == len(need):
        return "None of the lines could be turned into Lean."
    return f"Lines turned into Lean, except {_lines_phrase(missing)}."


def _retry_lines(s: Session) -> list[int]:
    """The lines a reformalise retries: those observe() counts as untranslated (none if the binders were bad)."""
    o = observe(s)
    return [] if o.binders_bad else o.untranslated


def reformalise_progress(s: Session) -> str:
    """What the Lean translator shows while it retries."""
    ns = _retry_lines(s)
    return f"Turning {_lines_phrase(ns)} into Lean again..." if ns else "Turning your lines into Lean again..."


def _student_decision(d: Decision, s: Session) -> str:
    """The supervisor's decision, in words for the progress display."""
    retry = _retry_lines(s) if d.name == "reformalise" else []
    still = observe(s).untranslated if d.name == "check" else []
    words = {
        "read": "Photo received.",
        "formalise": "Lines confirmed.",
        "reformalise": f"Translating {_lines_phrase(retry)} again." if retry else "Translating the proof again.",
        "golden": "Using the stored version of this proof.",
        "check": f"{_lines_phrase(still).capitalize()} could not be turned into Lean. Checking the other lines."
        if still else "Every line is ready.",
        "remember": "Looking for patterns in your mistakes.",
        "offer_escalation": "Looking for lines your TA should see.",
        "finish": "Done.",
        "wait_for_student": "Please check the lines below and confirm them." if s.state == "awaiting_confirmation"
        else (s.message or "Waiting for you."),
        "stop_budget": s.message or "Stopped: this took longer than we allow.",
        "fail": s.message or MSG["check_failed"],
    }
    return words.get(d.name, d.why)
