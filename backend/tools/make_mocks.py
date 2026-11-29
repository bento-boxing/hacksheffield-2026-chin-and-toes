"""Regenerate frontend/mocks/ from the real backend: every mock is a real response (docs/api.md, "Mocks").

Starts the real app (uvicorn, real agents) on a spare port with MARGIN_GOLDEN=1 and MARGIN_HINTS=template and a
temporary data folder, drives the demo story over HTTP, times each stage, compares the result with the expected
table in fixtures/transcriptions/demo_q1iii_tidy.json, and writes frontend/mocks/api/*.json,
frontend/mocks/api/events_example.txt and frontend/mocks/week3_proof.json. Needs Lean: two checks, 15 to 70 s each.

    cd backend
    MARGIN_LEAN_DIR=/workspaces/hacksheffield-2026-chin-and-toes/lean .venv/bin/python tools/make_mocks.py
    options: --port 8771  --no-write (report only)  --hints model (model hints; implies --no-write)

The run is typed (the photo reader is slow and its output varies), so four mocks are derived by hand from real
responses, and say so in docs/api.md: the two photo-reading states, the flagged line on the confirm screen, and
the failed state. Every session mock says `"source": "photo"` to tell the photo story; the rest is as returned.
"""

import argparse
import copy
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
MOCKS = REPO / "frontend" / "mocks"
DEMO = json.loads((BACKEND / "fixtures/transcriptions/demo_q1iii_tidy.json").read_text(encoding="utf-8"))
FLAG = "This says T(n), but the lines around it use T(n+1). Please check what you wrote."
TA_NOTE = "k = 1 only happens for n = 2, and T(3) = 2 ≤ 2 log₂ 3 holds. Fine, but say so in the proof."
DISPUTE = "k = 1 only happens when n = 2, and I checked T(3) separately."
DENY_NOTE = "Line 5 uses the hypothesis at k = 1 when n = 2, where it does not hold."  # docs/api.md's example
DENY_HINT = "What is k when n = 2?"
FIXED_PROOF = BACKEND / "fixtures/transcriptions/demo_q1iii_fixed.json"
FIXED_GOLDEN = BACKEND / "fixtures/proofs/demo_q1iii_fixed.json"
TYPO_LINES = list(DEMO["lines"])
TYPO_LINES[4] = TYPO_LINES[4].rstrip(".")  # one character off the golden store: as a slip on stage would be


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """The real app in its own process, so the run is end to end over HTTP. Always stopped on exit."""

    def __init__(self, port: int, env: dict, log: Path):
        self.port, self.env, self.log = port, env, log
        self.proc: subprocess.Popen | None = None

    def __enter__(self) -> "Server":
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(self.port),
             "--log-level", "warning"],
            cwd=BACKEND, env=self.env, stdout=open(self.log, "w"), stderr=subprocess.STDOUT)
        url = f"http://127.0.0.1:{self.port}/health"
        for _ in range(240):
            try:
                if httpx.get(url, timeout=1).status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited; see {self.log}")
            time.sleep(0.25)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Story:
    def __init__(self, base: str):
        self.c = httpx.Client(base_url=base, timeout=600)
        self.got: dict[str, object] = {}
        self.times: list[tuple[str, float]] = []

    def timed(self, stage: str, fn):
        t0 = time.perf_counter()
        out = fn()
        self.times.append((stage, round(time.perf_counter() - t0, 2)))
        return out

    def ok(self, r: httpx.Response) -> dict:
        if r.status_code >= 400:
            raise RuntimeError(f"{r.request.method} {r.request.url}: {r.status_code} {r.text[:300]}")
        return r.json()

    def wait_state(self, sid: str, states: tuple, timeout: float = 900) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            s = self.ok(self.c.get(f"/sessions/{sid}"))
            if s["state"] in states and s["progress"] is None:
                return s
            time.sleep(0.5)
        raise RuntimeError(f"timed out waiting for {states}")

    def stream(self, sid: str, out: list) -> threading.Thread:
        """Collect the raw SSE text of the current run until `finished` (in a thread)."""

        def go() -> None:
            with httpx.Client(base_url=str(self.c.base_url), timeout=None) as c2:
                with c2.stream("GET", f"/sessions/{sid}/events") as r:
                    for line in r.iter_lines():
                        out.append(line)
                        if line.startswith("data: ") and json.loads(line[6:])["phase"] == "finished":
                            return

        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t

    def check_run(self, sid: str, lines: list[str], capture_checking: bool = True) -> tuple[dict, list[str]]:
        sse: list[str] = []
        t0 = time.perf_counter()
        posted = self.ok(self.c.post(f"/sessions/{sid}/lines", json={"lines": [{"text": x} for x in lines]}))
        th = self.stream(sid, sse)
        checking = None
        while True:
            s = self.ok(self.c.get(f"/sessions/{sid}"))
            if s["state"] == "checking" and s["progress"] and checking is None:
                checking = s
            if s["state"] in ("done", "failed") and s["progress"] is None:
                break
            time.sleep(0.3)
        th.join(30)
        self.times.append(("confirm -> done (formalise + check)", round(time.perf_counter() - t0, 2)))
        return {"post_lines": posted, "checking": checking, "done": s}, sse


def run(base: str, hints_mode: str) -> Story:
    st = Story(base)
    c, ok = st.c, st.ok
    body = {"lines": DEMO["lines"], "context": DEMO["context"], "claim": DEMO["claim"]}
    created = st.timed("create (typed)", lambda: ok(c.post("/sessions", json=body)))
    sid = created["session_id"]
    st.got["created"] = created
    st.got["awaiting"] = ok(c.get(f"/sessions/{sid}"))
    res, sse = st.check_run(sid, DEMO["lines"])
    st.got.update(res)
    st.got["sse"] = sse
    for k in (1, 2, 3):
        st.got[f"hint_{k}"] = st.timed(f"hint {k}", lambda: ok(c.post(f"/sessions/{sid}/steps/5/hint")))
    st.got["stuck"] = st.timed("stuck", lambda: ok(c.post(f"/sessions/{sid}/steps/5/stuck")))
    eid = st.got["stuck"]["escalations"][-1]["id"]
    st.got["open"] = e = st.timed("open (draft)", lambda: ok(c.post(f"/sessions/{sid}/escalations/{eid}/open")))
    st.got["put"] = st.timed("edit draft", lambda: ok(c.put(f"/sessions/{sid}/escalations/{eid}", json={
        "body": e["draft"]["body"].rstrip() + "\nSam", "to": "ta-fc2@example.ac.uk"})))
    st.got["send"] = st.timed("send", lambda: ok(c.post(f"/sessions/{sid}/escalations/{eid}/send")))
    st.got["ta_list"] = st.timed("TA inbox", lambda: ok(c.get("/ta/escalations")))
    st.got["ta_view"] = st.timed("TA view", lambda: ok(c.get(f"/ta/escalations/{eid}")))
    st.got["override"] = st.timed("TA override", lambda: ok(c.post(f"/ta/escalations/{eid}/override",
                                                                   json={"note": TA_NOTE})))
    st.got["resumed"] = st.timed("resumed session", lambda: ok(c.get(f"/sessions/{sid}")))
    st.got["log"] = st.timed("run log", lambda: ok(c.get(f"/sessions/{sid}/log")))
    st.got["check"] = st.timed("POST /check (second check)", lambda: ok(c.post("/check", json=body)))
    other = st.got["check"]["session_id"]
    st.got["dispute"] = st.timed("dispute", lambda: ok(c.post(f"/sessions/{other}/steps/5/dispute",
                                                              json={"message": DISPUTE})))
    for k in (1, 2, 3):
        ok(c.post(f"/sessions/{other}/steps/6/hint"))
    st.got["stuck_resting"] = st.timed("stuck on line 6 (rests on 5)",
                                       lambda: ok(c.post(f"/sessions/{other}/steps/6/stuck")))
    # the TA keeps the verdict on that dispute (deny), with the reason and a hint
    deid = st.got["dispute"]["escalations"][-1]["id"]
    ok(c.post(f"/sessions/{other}/escalations/{deid}/open"))
    ok(c.post(f"/sessions/{other}/escalations/{deid}/send"))
    st.got["deny"] = st.timed("TA deny", lambda: ok(c.post(f"/ta/escalations/{deid}/deny",
                                                           json={"note": DENY_NOTE, "hint": DENY_HINT})))
    st.got["denied"] = st.timed("denied session", lambda: ok(c.get(f"/sessions/{other}")))
    if FIXED_GOLDEN.exists():
        fx = json.loads(FIXED_PROOF.read_text(encoding="utf-8"))
        fsid = ok(c.post("/sessions", json={"lines": fx["lines"], "context": fx["context"],
                                            "claim": fx["claim"]}))["session_id"]
        res, _ = st.check_run(fsid, fx["lines"])
        st.got["fixed"] = res["done"]
    st.got["patterns"] = st.timed("patterns", lambda: ok(c.get("/students/local/patterns")))
    st.got["health"] = ok(c.get("/health"))
    st.got["sid"] = sid
    return st


def compare(done: dict) -> list[str]:
    """The per-line table against the fixture's expected results."""
    rows = [f"{'line':>4}  {'status':<18} {'expected':<18} {'passes_with':<11} {'depends_on':<10} counterexample"]
    steps = {s["step"]: s for s in done["result"]["steps"]}
    for exp in DEMO["expected"]:
        s = steps[exp["step"]]
        ok = s["status"] == exp["status"] and s.get("passes_with") == exp.get("passes_with") \
            and s.get("depends_on", []) == exp.get("depends_on", [])
        rows.append(f"{exp['step']:>4}  {s['status']:<18} {exp['status']:<18} {str(s['passes_with']):<11} "
                    f"{str(s['depends_on']):<10} {s['counterexample']}  {'OK' if ok else 'DIFFERS'}")
    summ = DEMO["expected_summary"]
    r = done["result"]
    rows.append(f"reaches_claim {r['reaches_claim']} (expected {summ['reaches_claim']}), proved_under "
                f"{r['proved_under']} (expected {summ['proved_under']})")
    return rows


def as_photo(session: dict) -> dict:
    d = copy.deepcopy(session)
    d["source"] = "photo"
    return d


def write(st: Story) -> None:
    g = st.got
    api = MOCKS / "api"
    api.mkdir(parents=True, exist_ok=True)

    def put(name: str, data) -> None:
        (api / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    created = g["created"]
    # hand-derived: the photo-reading states, from the real typed session
    reading = as_photo(created)
    reading.update(state="reading", lines=[], progress={
        "seq": 1, "state": "reading", "agent": "supervisor", "phase": "decision", "message": "Photo received.",
        "seconds": 0.0})
    put("post_sessions_photo.json", reading)
    reading2 = copy.deepcopy(reading)
    reading2["progress"] = {"seq": 9, "state": "reading", "agent": "vision", "phase": "heartbeat",
                            "message": "Reading your handwriting (about a minute)...", "seconds": 24.0}
    put("get_session_reading.json", reading2)
    # hand-derived: one flagged line on the confirm screen (the real run is typed)
    awaiting = as_photo(g["awaiting"])
    for ln in awaiting["lines"]:
        ln["page"] = 1
    awaiting["lines"][2].update(text="Then T(n) = T(⌈(n+1)/3⌉) + 1.", flag=FLAG)
    put("get_session_awaiting_confirmation.json", awaiting)
    put("post_lines.json", as_photo(g["post_lines"]))
    if g["checking"] is not None:
        put("get_session_checking.json", as_photo(g["checking"]))
    put("get_session_done.json", as_photo(g["done"]))
    # hand-derived: the failed state (same session, the check failing twice)
    failed = as_photo(g["post_lines"])
    failed.update(state="failed", progress=None, result=None,
                  message="We could not check this proof right now. Your lines are saved: press Check to try again.")
    put("get_session_failed.json", failed)
    for k in (1, 2, 3):
        put(f"post_hint_{k}.json", as_photo(g[f"hint_{k}"]))
    put("post_stuck.json", as_photo(g["stuck"]))
    put("post_dispute.json", g["dispute"])
    put("post_escalation_open.json", g["open"])
    put("put_escalation.json", g["put"])
    put("post_escalation_send.json", g["send"])
    put("get_ta_escalations.json", g["ta_list"])
    put("get_ta_escalation.json", g["ta_view"])
    put("post_ta_override.json", g["override"])
    put("get_session_resumed.json", as_photo(g["resumed"]))
    put("post_ta_deny.json", g["deny"])
    put("get_session_denied.json", g["denied"])
    put("get_session_log.json", g["log"])
    put("get_student_patterns.json", g["patterns"])
    put("post_stuck_resting.json", as_photo(g["stuck_resting"]))
    if "fixed" in g:
        put("get_session_fixed.json", g["fixed"])
    if "no_model" in g:
        put("get_session_no_model.json", g["no_model"])
    (MOCKS / "week3_proof.json").write_text(json.dumps(g["check"], ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    head = [f"# Server-sent events from GET /sessions/{g['sid']}/events right after POST /lines (one run), as the",
            "# real backend sent them (golden demo proof, so formalise is instant and the time is the Lean check).",
            "# Each event is 'id: <seq>' + 'data: <json>' + a blank line. Lines starting with ':' are keepalive",
            "# comments. The stream ends after phase 'finished': call EventSource.close() then.", ""]
    (api / "events_example.txt").write_text("\n".join(head + g["sse"]) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--hints", default="template", choices=("template", "model"))
    ap.add_argument("--data-dir", default=None, help="where the server keeps its sessions (default: a new temp dir)")
    args = ap.parse_args()
    data = Path(tempfile.mkdtemp(prefix="margin-mocks-", dir=args.data_dir))
    env = {**os.environ, "MARGIN_DATA_DIR": str(data), "MARGIN_GOLDEN": "1", "MARGIN_HINTS": args.hints}
    port = args.port or free_port()
    t0 = time.perf_counter()
    with Server(port, env, data / "server.log"):
        st = run(f"http://127.0.0.1:{port}", args.hints)
    # A second server whose model address refuses connections, and the demo with one slip: what the student sees
    # when the proof is not in the golden store and no model is there to translate it.
    env2 = {**env, "MARGIN_DATA_DIR": str(data / "no-model"), "MODEL_URL": "http://127.0.0.1:9", "MARGIN_LLM_CACHE": ""}
    with Server(port, env2, data / "server-no-model.log"):
        st2 = Story(f"http://127.0.0.1:{port}")
        sid = st2.ok(st2.c.post("/sessions", json={"lines": TYPO_LINES, "context": DEMO["context"],
                                                    "claim": DEMO["claim"]}))["session_id"]
        res, _ = st2.check_run(sid, TYPO_LINES)
        st.got["no_model"] = res["done"]
        st.times.append(("no model, not golden: confirm -> failed", st2.times[-1][1]))
    total = round(time.perf_counter() - t0, 1)
    print("stages (wall-clock seconds):")
    for stage, sec in st.times:
        print(f"  {sec:8.2f}  {stage}")
    print(f"  {total:8.1f}  total, including server start")
    print("\n".join(compare(st.got["done"])))
    print("health:", st.got["health"])
    print("log:")
    for e in st.got["log"]["entries"]:
        print(f"  {e['seq']:>2} {e['by']:<10} {e['decision']:<17} {str(e['agent']):<10} {e['outcome']:<8} "
              f"{str(e['source']):<9} {e['seconds']:>7}  {e['message'][:110]}")
    (data / "story.json").write_text(json.dumps(st.got, ensure_ascii=False, indent=1), encoding="utf-8")
    print("responses saved in", data / "story.json")
    if not args.no_write and args.hints == "template":
        write(st)
        print("mocks written to", MOCKS)


if __name__ == "__main__":
    main()
