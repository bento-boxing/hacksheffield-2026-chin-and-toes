"""Session storage: one JSON file per session in config.DATA_DIR, plus one file of student profiles.

Everything survives a restart, so a session can resume after a TA override or an interrupted run.
The full hint ladders and the formalised proof live here and are never sent to the student:
`Session.public()` is the student-facing view (docs/api.md, "Session").
"""

import contextlib
import json
import os
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Literal

from pydantic import BaseModel, Field

from . import config
from .schemas import CheckResult, EmailDraft, EscalationTrigger, HintLadder, Line, ProofSpec, StudentProfile

SessionState = Literal["reading", "awaiting_confirmation", "formalising", "checking", "done", "failed"]
RUNNING_STATES = ("reading", "formalising", "checking")
# resolved = the TA accepted the line (override); denied = the TA kept margin's verdict (deny).
# stale = sent, but the student re-checked the proof since, so its line number may mean another line now.
EscalationStatus = Literal["offered", "opened", "sent", "resolved", "denied", "stale"]
DECIDED = ("resolved", "denied")  # the TA has answered; kept as history after a re-check
CORRUPT_MESSAGE = ("Something went wrong on our side with this proof. Your lines are saved: "
                   "press Check to try again.")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


class EscalationRecord(BaseModel):
    id: str
    session_id: str
    step: int
    trigger: EscalationTrigger
    run: int = 0  # the session run (check) this escalation belongs to
    status: EscalationStatus = "offered"
    student_message: str = ""
    draft: EmailDraft | None = None
    to: str = ""
    mailto: str | None = None
    eml: str | None = None
    ta_note: str | None = None
    ta_hint: str | None = None  # the TA's optional hint when denying; None otherwise
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    def public(self) -> dict:
        d = self.model_dump(exclude={"run"})
        if self.draft is not None:
            d["draft"] = {"subject": self.draft.subject, "body": self.draft.body}
        return d


class Budget(BaseModel):
    actions_used: int = 0
    actions_max: int = 12
    seconds_max: float = 600.0
    started_at: float | None = None  # time.time() when the current run started
    ended_at: float | None = None  # time.time() when it stopped; None while it is going

    def seconds_used(self) -> float:
        """Wall-clock seconds of the current run: counting while it goes, fixed once it has stopped."""
        if self.started_at is None:
            return 0.0
        return max(0.0, (self.ended_at if self.ended_at is not None else time.time()) - self.started_at)

    def public(self) -> dict:
        return {
            "actions_used": self.actions_used,
            "actions_max": self.actions_max,
            "seconds_used": round(self.seconds_used(), 1),
            "seconds_max": self.seconds_max,
        }


class Session(BaseModel):
    id: str
    student_id: str = "local"
    state: SessionState
    message: str = ""
    source: Literal["photo", "typed"] = "typed"
    title: str = ""
    context: str = ""
    claim: str = ""
    image_count: int = 0
    lines: list[Line] = Field(default_factory=list)
    transcription_source: str | None = None
    confirmed: bool = False  # the human checkpoint: set only by POST /lines (or POST /check's typed lines)

    # Supervisor working state (private).
    run: int = 0
    budget: Budget = Field(default_factory=Budget)
    spec: ProofSpec | None = None
    guard_problems: dict[int, str] = Field(default_factory=dict)
    formalise_failed: bool = False
    golden_tried: bool = False
    reformalised: bool = False
    check_failures: int = 0
    result: CheckResult | None = None
    remembered: bool = False
    offers_checked: bool = False
    counted_mistakes: list[str] = Field(default_factory=list)  # this session's contribution to the profile

    ladders: dict[int, HintLadder] = Field(default_factory=dict)  # full ladders; only revealed hints go out
    escalations: list[EscalationRecord] = Field(default_factory=list)
    log: list[dict] = Field(default_factory=list)
    # A one-off sentence answering the request just made (e.g. "still stuck" on a line that rests on another).
    # Never stored: excluded from the file, set only on the object an endpoint returns.
    notice: str | None = Field(default=None, exclude=True)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    def step(self, n: int):
        if self.result is None:
            return None
        for s in self.result.steps:
            if s.step == n:
                return s
        return None

    def escalation(self, eid: str) -> EscalationRecord | None:
        return next((e for e in self.escalations if e.id == eid), None)

    def public_result(self) -> dict | None:
        if self.result is None:
            return None
        d = self.result.public()
        d["goal_readback"] = self.spec.goal_readback if self.spec else ""
        return d

    def public(self, progress: dict | None = None) -> dict:
        return {
            "session_id": self.id,
            "student_id": self.student_id,
            "state": self.state,
            "message": self.message,
            "source": self.source,
            "title": self.title,
            "context": self.context,
            "claim": self.claim,
            "lines": [ln.model_dump() for ln in self.lines],
            "result": self.public_result(),
            "escalations": [e.public() for e in self.escalations],
            "progress": progress,
            "notice": self.notice,
            "budget": self.budget.public(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


# ---------------------------------------------------------------- files


def _dir() -> Path:
    d = Path(config.DATA_DIR) / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(sid: str) -> Path:
    if not sid or not all(c.isalnum() or c == "-" for c in sid):
        raise KeyError(sid)
    return _dir() / f"{sid}.json"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


@contextlib.contextmanager
def lock(key: str) -> Iterator[None]:
    with _locks_guard:
        lk = _locks.setdefault(key, threading.RLock())
    with lk:
        yield


def save(s: Session) -> None:
    """Write a session. It is re-validated first (pydantic does not validate assignment), so an invalid value
    raises here and never reaches the disk."""
    s.updated_at = now_iso()
    checked = Session.model_validate(s.model_dump(warnings=False))
    _write_atomic(_path(s.id), checked.model_dump_json(indent=1))


def load(sid: str) -> Session:
    """Load a session. A damaged file is never a crash: it is kept aside as <id>.corrupt and replaced by a
    `failed` session that keeps what can be kept (the lines, the question), so the student can check again."""
    p = _path(sid)
    if not p.exists():
        raise KeyError(sid)
    text = p.read_text(encoding="utf-8", errors="replace")
    try:
        return Session.model_validate_json(text)
    except ValueError:
        return _salvage(sid, p, text)


def _salvage(sid: str, p: Path, text: str) -> Session:
    with lock(sid):
        try:
            raw = json.loads(text)
        except ValueError:
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        keep = {k: raw[k] for k in ("student_id", "source", "title", "context", "claim", "image_count", "run",
                                    "created_at") if k in raw}
        lines = []
        for ln in raw.get("lines", []) if isinstance(raw.get("lines"), list) else []:
            try:
                lines.append(Line.model_validate(ln))
            except ValueError:
                pass
        try:
            s = Session.model_validate({**keep, "id": sid, "state": "failed", "message": CORRUPT_MESSAGE,
                                        "lines": [ln.model_dump() for ln in lines]})
        except ValueError:
            s = Session(id=sid, state="failed", message=CORRUPT_MESSAGE)
        try:
            p.with_suffix(".corrupt").write_text(text, encoding="utf-8")
        except OSError:
            pass
        save(s)
        return s


def exists(sid: str) -> bool:
    try:
        return _path(sid).exists()
    except KeyError:
        return False


def mutate(sid: str, fn: Callable[[Session], object]) -> Session:
    """Load the latest copy, apply `fn`, save. Under the session lock, so concurrent writers never clobber."""
    with lock(sid):
        s = load(sid)
        fn(s)
        save(s)
        return s


def all_sessions() -> list[Session]:
    out = []
    for p in sorted(_dir().glob("*.json")):
        try:
            out.append(load(p.stem))  # a damaged file is salvaged, never takes down the TA inbox or recovery
        except (OSError, KeyError, ValueError):
            continue
    return out


def save_images(sid: str, images: list[bytes]) -> None:
    d = _dir() / sid
    d.mkdir(parents=True, exist_ok=True)
    for i, data in enumerate(images, 1):
        (d / f"page{i}.img").write_bytes(data)


def load_images(sid: str, count: int) -> list[bytes]:
    d = _dir() / sid
    return [(d / f"page{i}.img").read_bytes() for i in range(1, count + 1)]


# ---------------------------------------------------------------- student profiles


def _profiles_path() -> Path:
    return Path(config.DATA_DIR) / "profiles.json"


def load_profile(student_id: str) -> StudentProfile:
    p = _profiles_path()
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if student_id in d:
                return StudentProfile.model_validate(d[student_id])
        except (OSError, ValueError):
            pass
    return StudentProfile(student_id=student_id)


def update_profile(student_id: str, fn: Callable[[StudentProfile], object]) -> StudentProfile:
    with lock("profiles"):
        p = _profiles_path()
        d = {}
        if p.exists():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                d = {}
        prof = StudentProfile.model_validate(d[student_id]) if student_id in d else StudentProfile(student_id=student_id)
        fn(prof)
        d[student_id] = prof.model_dump()
        _write_atomic(p, json.dumps(d, ensure_ascii=False, indent=1))
        return prof
