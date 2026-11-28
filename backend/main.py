"""margin backend. Run from backend/:  .venv/bin/uvicorn main:app --reload --port 8000

HTTP layer only: every decision is in margin/supervisor.py. Contract: docs/api.md. Mocks: frontend/mocks/api/.
"""

import asyncio
import io
import json
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from margin import store
from margin.supervisor import Agents, ApiError, Supervisor

# Base URL of the Ollama server. The dev container sets it (see .devcontainer/devcontainer.json).
MODEL_URL = os.environ.get("MODEL_URL")

MAX_IMAGES = 6
MAX_IMAGE_BYTES = 10 * 1024 * 1024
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
    note: str = ""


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


def create_app(agents: Agents | None = None, supervisor: Supervisor | None = None, *, recover: bool = True) -> FastAPI:
    sup = supervisor or Supervisor(agents or Agents.real())
    app = FastAPI(title="margin")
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
        return {"ok": True, "model_url": MODEL_URL}

    # ------------------------------------------------------------ sessions

    @app.post("/sessions", status_code=201)
    async def create_session(request: Request):
        ctype = request.headers.get("content-type", "")
        if ctype.startswith("multipart/form-data"):
            form = await request.form(max_files=MAX_IMAGES + 1)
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
        s = sup.create_session(lines=[str(t) for t in body["lines"]], context=str(body.get("context") or ""),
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

        async def stream():
            seen = last
            quiet = 0.0
            while True:
                if await request.is_disconnected():
                    return
                for ev in sup.events.since(sid, seen):
                    seen = ev["seq"]
                    quiet = 0.0
                    yield f"id: {ev['seq']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    if ev["phase"] == "finished" and not sup.is_running(sid):
                        return
                if not sup.is_running(sid) and not sup.events.since(sid, seen):
                    s = store.load(sid)
                    if s.state not in store.RUNNING_STATES:
                        ev = {"seq": seen, "state": s.state, "agent": "supervisor", "phase": "finished",
                              "message": s.message or "Done.", "seconds": 0.0}
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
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
    def ta_override(eid: str, body: OverrideIn):
        return sup.override(eid, body.note)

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
