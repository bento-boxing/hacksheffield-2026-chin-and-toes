"""margin backend. Run from backend/:  .venv/bin/uvicorn main:app --reload --port 8000

HTTP layer only: every decision is in margin/supervisor.py. Contract: docs/api.md. Mocks: frontend/mocks/api/.
"""

import asyncio
import contextlib
import io
import json
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from margin import config, store
from margin.supervisor import Agents, ApiError, Supervisor

# Base URL of the Ollama server. The dev container sets it (see .devcontainer/devcontainer.json).
MODEL_URL = os.environ.get("MODEL_URL")

MAX_IMAGES = 6
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FORM_PARTS = 64  # far above MAX_IMAGES, so too many images is counted (413) by us, not refused by Starlette
SSE_KEEPALIVE_SECONDS = 5.0
SSE_POLL_SECONDS = 0.2


class LineIn(BaseModel):
    text: str = ""
    unreadable: bool = False


class LinesIn(BaseModel):
    lines: list[LineIn]


class DisputeIn(BaseModel):
    message: str = ""


class DraftEdit(BaseModel):
    subject: str | None = None
    body: str | None = None
    to: str | None = None


class SendIn(BaseModel):
    to: str | None = None


class OverrideIn(BaseModel):
    note: str | None = None  # optional: none or blank gives "Accepted by your TA."


class DenyIn(BaseModel):
    note: str | None = None  # required (400 if missing or blank)
    hint: str | None = None  # optional


class CheckIn(BaseModel):
    lines: list[str]
    context: str = ""
    claim: str = ""
    title: str = ""
    student_id: str = "local"


def _is_image(data: bytes) -> bool:
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
        return False
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        return True
    except Exception:
        return False


def create_app(agents: Agents | None = None, supervisor: Supervisor | None = None, *, recover: bool = True,
               warm_up: bool = True) -> FastAPI:
    """`warm_up`: on server start (the ASGI lifespan, so not on a bare import or a plain TestClient), warm Lean up
    in a background thread so the first check is not about 25 s slower. /health shows `lean_warm`."""
    sup = supervisor or Supervisor(agents or Agents.real())

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        if warm_up:
            sup.warm()
        yield

    app = FastAPI(title="Proofread", lifespan=lifespan)
    app.state.supervisor = sup

    # The Vite dev server (frontend) runs on another port, so the browser needs CORS to call us.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(ApiError)
    async def api_error(_: Request, e: ApiError):
        return JSONResponse(status_code=e.status, content={"detail": e.detail})

    @app.get("/health")
    def health():
        return {"ok": True, "model_url": MODEL_URL, "lean": sup.lean_status, "lean_warm": sup.lean_warm,
                "warm_up_seconds": sup.warm_up_seconds, "lean_error": sup.lean_error, "golden": config.GOLDEN,
                "hints_mode": config.HINTS_MODE}

    # ------------------------------------------------------------ sessions

    @app.post("/sessions", status_code=201)
    async def create_session(request: Request):
        ctype = request.headers.get("content-type", "")
        if ctype.startswith("multipart/form-data"):
            # Starlette's own limits answer 400 with its own text; ours are lower and give the documented 413.
            try:
                form = await request.form(max_files=MAX_FORM_PARTS, max_fields=MAX_FORM_PARTS)
            except Exception:
                raise ApiError(413, f"Please upload at most {MAX_IMAGES} photos.") from None
            uploads = form.getlist("images")
            if not uploads:
                raise ApiError(400, "Please add at least one photo.")
            if len(uploads) > MAX_IMAGES:
                raise ApiError(413, f"Please upload at most {MAX_IMAGES} photos.")
            images = []
            for up in uploads:
                if not hasattr(up, "read"):
                    raise ApiError(415, "Please upload PNG or JPEG photos.")
                data = await up.read(MAX_IMAGE_BYTES + 1)
                if len(data) > MAX_IMAGE_BYTES:
                    raise ApiError(413, "Each photo must be at most 10 MB.")
                if not _is_image(data):
                    raise ApiError(415, "Please upload PNG or JPEG photos.")
                images.append(data)
            s = sup.create_session(images=images, context=str(form.get("context") or ""),
                                   claim=str(form.get("claim") or ""), title=str(form.get("title") or ""),
                                   student_id=str(form.get("student_id") or "local"))
            return sup.public(s)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ApiError(400, "Send photos as multipart/form-data, or typed lines as JSON.") from None
        if not isinstance(body, dict) or not isinstance(body.get("lines"), list):
            raise ApiError(400, "Please type at least one line.")
        if not all(isinstance(t, str) for t in body["lines"]):
            raise ApiError(400, "Each line must be text.")
        for k in ("context", "claim", "title", "student_id"):
            if body.get(k) is not None and not isinstance(body[k], str):
                raise ApiError(400, f"'{k}' must be text.")
        s = sup.create_session(lines=list(body["lines"]), context=str(body.get("context") or ""),
                               claim=str(body.get("claim") or ""), title=str(body.get("title") or ""),
                               student_id=str(body.get("student_id") or "local"))
        return sup.public(s)

    @app.get("/sessions/{sid}")
    def get_session(sid: str):
        return sup.public(sup.load(sid))

    @app.get("/sessions/{sid}/events")
    async def events(sid: str, request: Request, after: int | None = None):
        sup.load(sid)  # 404 if unknown
        last = after
        if last is None:
            try:
                last = int(request.headers.get("last-event-id", "0"))
            except ValueError:
                last = 0

        def frame(ev: dict) -> str:
            return f"id: {ev['seq']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"

        def finished_event() -> dict:
            s = store.load(sid)
            return sup.events.emit(sid, s.state, "supervisor", "finished", s.message or "Done.")

        async def stream():
            # A session at rest: one `finished` event (with its own id), nothing replayed.
            if not sup.is_active(sid) and store.load(sid).state not in store.RUNNING_STATES:
                yield frame(finished_event())
                return
            # A run in progress (or queued): replay this run's events, then follow live ones.
            seen = last if last <= sup.events.last_seq(sid) else 0  # an id from before a restart: replay all
            quiet = 0.0
            while True:
                if await request.is_disconnected():
                    return
                for ev in sup.events.since(sid, seen):
                    seen = ev["seq"]
                    quiet = 0.0
                    yield frame(ev)
                    if ev["phase"] == "finished":
                        return
                if not sup.is_active(sid) and not sup.events.since(sid, seen):
                    if store.load(sid).state not in store.RUNNING_STATES:
                        yield frame(finished_event())
                        return
                await asyncio.sleep(SSE_POLL_SECONDS)
                quiet += SSE_POLL_SECONDS
                if quiet >= SSE_KEEPALIVE_SECONDS:
                    quiet = 0.0
                    yield ": keepalive\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/sessions/{sid}/lines", status_code=202)
    def confirm_lines(sid: str, body: LinesIn):
        return sup.public(sup.confirm_lines(sid, [ln.model_dump() for ln in body.lines]))

    @app.post("/sessions/{sid}/steps/{n}/hint")
    def hint(sid: str, n: int):
        return sup.public(sup.hint(sid, n))

    @app.post("/sessions/{sid}/steps/{n}/stuck")
    def stuck(sid: str, n: int):
        return sup.public(sup.stuck(sid, n))

    @app.post("/sessions/{sid}/steps/{n}/dispute")
    def dispute(sid: str, n: int, body: DisputeIn | None = None):
        return sup.public(sup.dispute(sid, n, body.message if body else ""))

    @app.post("/sessions/{sid}/escalations/{eid}/open")
    def open_escalation(sid: str, eid: str):
        return sup.open_escalation(sid, eid).public()

    @app.put("/sessions/{sid}/escalations/{eid}")
    def edit_escalation(sid: str, eid: str, body: DraftEdit):
        return sup.edit_escalation(sid, eid, body.subject, body.body, body.to).public()

    @app.post("/sessions/{sid}/escalations/{eid}/send")
    def send_escalation(sid: str, eid: str, body: SendIn | None = None):
        return sup.send_escalation(sid, eid, body.to if body else None).public()

    @app.get("/sessions/{sid}/log")
    def log(sid: str):
        return sup.log_view(sid)

    @app.get("/students/{student_id}/patterns")
    def patterns(student_id: str):
        return sup.patterns(student_id)

    # ------------------------------------------------------------ TA

    @app.get("/ta/escalations")
    def ta_list():
        return sup.ta_list()

    @app.get("/ta/escalations/{eid}")
    def ta_detail(eid: str):
        return sup.ta_detail(eid)

    @app.post("/ta/escalations/{eid}/override")
    def ta_override(eid: str, body: OverrideIn | None = None):
        return sup.override(eid, body.note if body else None)

    @app.post("/ta/escalations/{eid}/deny")
    def ta_deny(eid: str, body: DenyIn | None = None):
        return sup.deny(eid, body.note if body else None, body.hint if body else None)

    # ------------------------------------------------------------ one-shot check

    @app.post("/check")
    def check(body: CheckIn):
        s = sup.check_sync(body.lines, context=body.context, claim=body.claim, student_id=body.student_id,
                           title=body.title)
        if s.state != "done" or s.result is None:
            raise ApiError(503, s.message or "We could not check this proof right now.")
        return {**s.public_result(), "session_id": s.id}

    if recover:
        sup.recover()
    return app


app = create_app()
