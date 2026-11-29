"""Part 6: supervisor loop, API, checkpoints, storage, run log, memory, streaming, resilience. All with fakes."""

import io
import json
import time

import pytest
from PIL import Image

from margin import store
from margin.schemas import ProofSpec, StepSpec
from margin.supervisor import Agents, Supervisor, observe, plan
from tests.conftest import make_client, make_supervisor
from tests.fakes import CE, CLAIM, CONTEXT, LINES, FakeParts


def typed(client, lines=LINES, **kw):
    r = client.post("/sessions", json={"lines": lines, "context": CONTEXT, "claim": CLAIM, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def confirm(client, sup, sid, lines=LINES):
    r = client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in lines]})
    assert r.status_code == 202, r.text
    sup.wait(sid, timeout=10)
    return client.get(f"/sessions/{sid}").json()


def checked(client, sup, **kw):
    s = typed(client, **kw)
    return confirm(client, sup, s["session_id"])


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    return buf.getvalue()


def decisions(client, sid):
    return [e["decision"] for e in client.get(f"/sessions/{sid}/log").json()["entries"]]


# ---------------------------------------------------------------- the whole flow


def test_whole_flow_typed_to_resume(client, sup, parts):
    s = typed(client)
    sid = s["session_id"]
    assert s["state"] == "awaiting_confirmation" and s["result"] is None and len(s["lines"]) == 8
    assert "check_proof" not in parts.names()  # checkpoint: nothing checked before confirmation

    s = confirm(client, sup, sid)
    assert s["state"] == "done"
    res = s["result"]
    assert [x["status"] for x in res["steps"]] == ["verified", "assumption", "verified", "verified",
                                                  "missing_condition", "verified", "verified", "verified"]
    step5, step6 = res["steps"][4], res["steps"][5]
    assert step5["passes_with"] == "n >= 3" and step5["counterexample"] == CE and step5["hints"] == []
    assert step6["depends_on"] == [5]
    assert res["proved_under"] == ["n >= 3"] and res["reaches_claim"] is True
    assert res["goal_readback"]
    assert "detail" not in step5  # internal detail never reaches the student
    assert s["escalations"] == []

    # hints, one at a time; the ladder is written once
    for k in range(1, 4):
        r = client.post(f"/sessions/{sid}/steps/5/hint")
        assert r.status_code == 200, r.text
        assert len(r.json()["result"]["steps"][4]["hints"]) == k
    assert parts.names().count("make_hints") == 1
    assert client.post(f"/sessions/{sid}/steps/5/hint").status_code == 409  # all 3 shown
    assert client.post(f"/sessions/{sid}/steps/1/hint").status_code == 409  # verified: no hints
    assert client.post(f"/sessions/{sid}/steps/99/hint").status_code == 404

    # stuck -> offer (no draft yet)
    s = client.post(f"/sessions/{sid}/steps/5/stuck").json()
    assert len(s["escalations"]) == 1
    esc = s["escalations"][0]
    assert esc["trigger"] == "hints_exhausted" and esc["status"] == "offered" and esc["draft"] is None
    assert "draft_email" not in parts.names()
    eid = esc["id"]
    # asking again does not create a second offer
    assert len(client.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"]) == 1

    # checkpoint: cannot send or edit before opening
    assert client.post(f"/sessions/{sid}/escalations/{eid}/send").status_code == 409
    assert client.put(f"/sessions/{sid}/escalations/{eid}", json={"body": "x"}).status_code == 409
    # the TA cannot see or override an unsent escalation
    assert client.get("/ta/escalations").json()["escalations"] == []
    assert client.post(f"/ta/escalations/{eid}/override", json={"note": "fine"}).status_code == 409
    assert client.get(f"/ta/escalations/{eid}").status_code == 404

    e = client.post(f"/sessions/{sid}/escalations/{eid}/open").json()
    assert e["status"] == "opened" and "Line 5" in e["draft"]["body"]
    e = client.put(f"/sessions/{sid}/escalations/{eid}", json={"body": e["draft"]["body"] + "\nSam",
                                                                "to": "ta@example.ac.uk"}).json()
    assert e["draft"]["body"].endswith("Sam") and e["to"] == "ta@example.ac.uk"
    e = client.post(f"/sessions/{sid}/escalations/{eid}/send").json()
    assert e["status"] == "sent" and e["mailto"].startswith("mailto:ta@example.ac.uk") and "Sam" in e["eml"]

    # TA
    inbox = client.get("/ta/escalations").json()["escalations"]
    assert [i["id"] for i in inbox] == [eid] and inbox[0]["status_of_step"] == "missing_condition"
    d = client.get(f"/ta/escalations/{eid}").json()
    assert d["view"]["lean"] == "fake_prop_5" and len(d["view"]["hints_revealed"]) == 3
    assert client.post(f"/ta/escalations/{eid}/deny", json={"note": "   "}).status_code == 400  # deny needs a note
    d = client.post(f"/ta/escalations/{eid}/override", json={"note": "T(3) checked directly. Fine."}).json()
    assert d["escalation"]["status"] == "resolved" and d["escalation"]["ta_note"] == "T(3) checked directly. Fine."
    assert client.post(f"/ta/escalations/{eid}/override", json={"note": "again"}).status_code == 409

    # the student resumes
    s = client.get(f"/sessions/{sid}").json()
    st5, st6 = s["result"]["steps"][4], s["result"]["steps"][5]
    assert st5["status"] == "verified" and st5["reason"] == "Accepted by your TA: T(3) checked directly. Fine."
    assert st5["hints"] == []
    assert st6["depends_on"] == [] and st6["reason"] == "Log rules."
    assert s["result"]["proved_under"] == []

    # run log shows the supervisor's turns and every human-caused action
    log = client.get(f"/sessions/{sid}/log").json()
    ds = [x["decision"] for x in log["entries"]]
    assert ds[:5] == ["confirm", "formalise", "check", "remember", "offer_escalation"]
    assert "finish" in ds
    for name in ("hint", "stuck", "open", "send", "override"):
        assert name in ds
    sup_turns = [x for x in log["entries"] if x["by"] == "supervisor"]
    assert all(x["observed"] and x["why"] for x in sup_turns)
    assert [x["turn"] for x in sup_turns] == list(range(1, len(sup_turns) + 1))
    assert log["totals"]["tutor"]["critic_rejections"] == 1
    assert log["totals"]["lean"]["retries"] == 1
    assert log["totals"]["checker"]["lean_runs"] == 2
    assert log["budget"]["actions_used"] == 2  # formalise + check; remember/offer are uncharged bookkeeping

    # memory
    p = client.get("/students/local/patterns").json()
    assert p["mistake_counts"] == {"hypothesis_out_of_range": 1}
    assert p["hints_used_total"] == 3 and p["ladders_started"] == 1
    assert p["patterns"][0]["spotted"] is False


def test_photo_upload_flags_then_confirm(client, sup, parts):
    r = client.post("/sessions", files=[("images", ("p1.png", png(), "image/png"))],
                    data={"context": CONTEXT, "claim": CLAIM})
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["state"] == "reading" and s["source"] == "photo"
    sup.wait(s["session_id"], timeout=10)
    s = client.get(f"/sessions/{s['session_id']}").json()
    assert s["state"] == "awaiting_confirmation"
    assert s["lines"][2]["flag"] and "T(n)" in s["lines"][2]["text"]
    assert "formalise" not in parts.names()
    assert decisions(client, s["session_id"]) == ["read", "wait_for_student"]
    # the reader is given the question's definitions and claim, for its misread flags (a π where the question has T)
    read = next(c for c in parts.calls if c[0] == "read_images")
    assert CONTEXT in read[2]["context"] and CLAIM in read[2]["context"]
    s = confirm(client, sup, s["session_id"])
    assert s["state"] == "done" and s["lines"][2]["text"] == LINES[2] and s["lines"][2]["flag"] is None


def test_dispute_creates_offer_with_message(client, sup):
    sid = checked(client, sup)["session_id"]
    s = client.post(f"/sessions/{sid}/steps/1/dispute", json={"message": "I think it is fine"}).json()
    e = s["escalations"][0]
    assert e["trigger"] == "student_dispute" and e["student_message"] == "I think it is fine" and e["step"] == 1


def test_post_check_is_synchronous(client):
    r = client.post("/check", json={"lines": LINES, "context": CONTEXT, "claim": CLAIM})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["proved_under"] == ["n >= 3"] and len(d["steps"]) == 8 and d["session_id"]
    assert client.post(f"/sessions/{d['session_id']}/steps/5/hint").status_code == 200


# ---------------------------------------------------------------- the loop's decisions


def test_reformalise_only_the_untranslated_steps_once(client, sup, parts):
    parts.untranslated_first = [7]
    s = checked(client, sup)
    assert s["result"]["steps"][6]["status"] == "verified"
    calls = [c for c in parts.calls if c[0] == "formalise"]
    assert len(calls) == 2 and calls[1][2]["only_steps"] == [7] and calls[1][2]["previous"] is not None
    log = client.get(f"/sessions/{s['session_id']}/log").json()["entries"]
    re = next(e for e in log if e["decision"] == "reformalise")
    assert "[7]" in re["why"] and "[7]" in re["observed"]


def test_still_untranslated_after_retry_offers_escalation(client, sup, parts):
    parts.untranslated_always = [7]
    s = checked(client, sup)
    assert [c[0] for c in parts.calls].count("formalise") == 2  # one retry, never more
    assert s["result"]["steps"][6]["status"] == "translation_failed"
    assert [(e["step"], e["trigger"], e["status"]) for e in s["escalations"]] == \
        [(7, "not_justified_after_retries", "offered")]


def test_plan_never_checks_unconfirmed_lines(sup):
    s = sup.create_session(lines=LINES)
    store.mutate(s.id, lambda x: setattr(x, "state", "formalising"))  # forced past the checkpoint
    assert plan(observe(store.load(s.id))).name == "wait_for_student"
    sup.start_run(s.id)
    sup.wait(s.id, timeout=5)
    s = store.load(s.id)
    assert s.state == "awaiting_confirmation" and s.spec is None and s.result is None


def test_hint_and_confirm_refused_in_wrong_state(client, sup, parts):
    sid = typed(client)["session_id"]
    assert client.post(f"/sessions/{sid}/steps/5/hint").status_code == 409
    assert client.post(f"/sessions/{sid}/steps/5/stuck").status_code == 409
    parts.hang["formalise"] = 0.5
    client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in LINES]})
    r = client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in LINES]})
    assert r.status_code == 409 and "wait" in r.json()["detail"]
    sup.wait(sid, timeout=10)
    assert client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": ""}]}).status_code == 400
    assert client.post(f"/sessions/{sid}/lines", json={"lines": []}).status_code == 400


def test_budget_actions_exhausted(parts):
    sup = make_supervisor(parts, max_actions=1)
    s = sup.create_session(lines=LINES)
    sup.confirm_lines(s.id, [{"text": t} for t in LINES])
    sup.wait(s.id, timeout=5)
    s = store.load(s.id)
    assert s.state == "failed" and "longer than we allow" in s.message
    assert "check_proof" not in parts.names()
    assert s.log[-1]["decision"] == "stop_budget" and s.budget.actions_used == 1


def test_budget_wall_clock_times_out_a_slow_agent(parts):
    gate = parts.gate("formalise")  # formalise never answers while the run is going: only the clock can stop it
    try:
        sup = make_supervisor(parts, max_seconds=0.5)
        s = sup.create_session(lines=LINES)
        sup.confirm_lines(s.id, [{"text": t} for t in LINES])
        sup.wait(s.id, timeout=20)  # finishing at all (with the agent still blocked) proves it did not wait
        assert not gate.is_set()
    finally:
        gate.set()
    s = store.load(s.id)
    assert s.state == "failed" and s.message
    ds = [e["decision"] for e in s.log]
    outcomes = {e["decision"]: e["outcome"] for e in s.log}
    assert outcomes["formalise"] == "timeout" and ds[-1] == "stop_budget"


def test_golden_fallback_when_formalise_fails(parts):
    parts.not_implemented.add("formalise")
    parts.golden_spec = FakeParts().formalise([store.Line(n=i, text=t) for i, t in enumerate(LINES, 1)])
    sup = make_supervisor(parts)
    s = sup.create_session(lines=LINES)
    sup.confirm_lines(s.id, [{"text": t} for t in LINES])
    sup.wait(s.id, timeout=5)
    s = store.load(s.id)
    assert s.state == "done" and s.spec.source == "golden"
    ds = [(e["decision"], e["outcome"]) for e in s.log]
    assert ("formalise", "error") in ds and ("golden", "fallback") in ds


def test_golden_lookup_reads_fixture_files(parts, fixtures_dir):
    from margin import config
    from margin.supervisor import golden_lookup

    folder = config.FIXTURES_DIR / "proofs"
    folder.mkdir(parents=True)
    spec = ProofSpec(binders="(n : ℕ)", steps=[StepSpec(step=1, student_line="a", readback="a", kind="claim",
                                                         lean="1 = 1")])
    (folder / "x.json").write_text(json.dumps({"id": "x", "lines": ["a   "], "spec": spec.model_dump()}))
    assert golden_lookup([store.Line(n=1, text=" a")]).source == "golden"
    assert golden_lookup([store.Line(n=1, text="b")]) is None
    # spaces inside a line are ignored too, and the result carries the student's own text
    (folder / "y.json").write_text(json.dumps({"id": "y", "lines": ["r(k) = 3ᵏ − 1"], "spec": spec.model_dump()}))
    hit = golden_lookup([store.Line(n=1, text="r(k)=3ᵏ−1")])
    assert hit.source == "golden" and hit.steps[0].student_line == "r(k)=3ᵏ−1"
    assert golden_lookup([store.Line(n=1, text="r(k)=3ᵏ+1")]) is None


def test_model_fallback_spec_tries_golden_first(parts):
    parts.formalise_source = "fallback"
    parts.golden_spec = FakeParts().formalise([store.Line(n=i, text=t) for i, t in enumerate(LINES, 1)])
    sup = make_supervisor(parts)
    s = sup.create_session(lines=LINES)
    sup.confirm_lines(s.id, [{"text": t} for t in LINES])
    sup.wait(s.id, timeout=5)
    s = store.load(s.id)
    ds = [e["decision"] for e in s.log]
    assert ds.index("golden") == ds.index("formalise") + 1  # adapted: golden before anything else
    assert s.state == "done" and s.spec.source == "golden"  # (no golden match: see test_integration, item 1)


def test_checker_retried_once_then_fails_clearly(parts):
    parts.check_failures_left = 1
    sup = make_supervisor(parts)
    s = sup.create_session(lines=LINES)
    sup.confirm_lines(s.id, [{"text": t} for t in LINES])
    sup.wait(s.id, timeout=5)
    assert store.load(s.id).state == "done"

    parts.check_failures_left = 5
    s = sup.create_session(lines=LINES)
    sup.confirm_lines(s.id, [{"text": t} for t in LINES])
    sup.wait(s.id, timeout=5)
    s = store.load(s.id)
    assert s.state == "failed" and s.message == "We could not check this proof right now. Your lines are saved: " \
                                                 "press Check to try again."
    assert [e["decision"] for e in s.log][-3:] == ["check", "check", "fail"]


# ---------------------------------------------------------------- resilience


def test_real_stubs_fail_cleanly(client):
    """Agent modules that are not built (they raise NotImplementedError): the session must end clean, not crash.

    The real modules are built now, so the unbuilt state is simulated on top of the real registry."""
    import dataclasses

    import main

    from fastapi.testclient import TestClient

    def unbuilt(*args, **kwargs):
        raise NotImplementedError("not built yet")

    agents = dataclasses.replace(Agents.real(), read_images=unbuilt, formalise=unbuilt, validate_spec=unbuilt,
                                 check_proof=unbuilt, golden=lambda *a, **k: None)
    sup = Supervisor(agents, heartbeat=0.05)
    c = TestClient(main.create_app(supervisor=sup))
    sid = c.post("/sessions", json={"lines": LINES}).json()["session_id"]
    c.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in LINES]})
    sup.wait(sid, timeout=10)
    s = c.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed"
    assert "NotImplemented" not in s["message"] and "try again" in s["message"]
    log = c.get(f"/sessions/{sid}/log").json()["entries"]
    assert any("NotImplementedError" in e["message"] for e in log)  # the log keeps the real cause

    r = c.post("/sessions", files=[("images", ("p.png", png(), "image/png"))])
    sid = r.json()["session_id"]
    sup.wait(sid, timeout=10)
    s = c.get(f"/sessions/{sid}").json()
    assert s["state"] == "awaiting_confirmation" and s["message"].startswith("We could not read the photo")


def test_small_agents_fall_back_when_missing(client, sup, parts):
    parts.not_implemented |= {"make_hints", "should_escalate", "draft_email", "handoff", "ta_view",
                              "apply_override", "classify_mistake", "practice_questions"}
    s = checked(client, sup)
    sid = s["session_id"]
    assert s["state"] == "done"
    for _ in range(3):
        r = client.post(f"/sessions/{sid}/steps/5/hint")
        assert r.status_code == 200
    hints = r.json()["result"]["steps"][4]["hints"]
    assert len(hints) == 3 and "n = 2" in hints[2]
    eid = client.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"][0]["id"]
    assert client.post(f"/sessions/{sid}/escalations/{eid}/open").json()["draft"]["body"]
    assert client.post(f"/sessions/{sid}/escalations/{eid}/send").json()["mailto"].startswith("mailto:")
    assert client.get(f"/ta/escalations/{eid}").json()["view"]["step"] == 5
    d = client.post(f"/ta/escalations/{eid}/override", json={"note": "ok"}).json()
    assert d["steps"][4]["status"] == "verified" and d["steps"][5]["depends_on"] == []
    log = client.get(f"/sessions/{sid}/log").json()
    assert log["totals"]["escalation"]["fallbacks"] >= 3 and log["totals"]["tutor"]["fallbacks"] == 1


def test_uploads_are_checked(client):
    assert client.post("/sessions", files=[("images", ("a.txt", b"hello", "text/plain"))]).status_code == 415
    fake_png = b"\x89PNG\r\n\x1a\n" + b"junk" * 10
    assert client.post("/sessions", files=[("images", ("a.png", fake_png, "image/png"))]).status_code == 415
    many = [("images", (f"p{i}.png", png(), "image/png")) for i in range(7)]
    assert client.post("/sessions", files=many).status_code == 413
    big = b"\x89PNG\r\n\x1a\n" + b"0" * (10 * 1024 * 1024 + 10)
    assert client.post("/sessions", files=[("images", ("b.png", big, "image/png"))]).status_code == 413
    assert client.post("/sessions", json={"lines": []}).status_code == 400
    assert client.post("/sessions", content=b"nope", headers={"content-type": "text/plain"}).status_code == 400
    assert client.get("/sessions/s-nothere").status_code == 404
    assert client.get("/sessions/..%2Fetc").status_code == 404


# ---------------------------------------------------------------- storage and restart


def test_restart_keeps_sessions_and_ladders(parts):
    sup1 = make_supervisor(parts)
    c1 = make_client(sup1)
    sid = checked(c1, sup1)["session_id"]
    c1.post(f"/sessions/{sid}/steps/5/hint")
    # a new process: new supervisor and app on the same data folder
    sup2 = make_supervisor(parts)
    c2 = make_client(sup2)
    s = c2.get(f"/sessions/{sid}").json()
    assert s["state"] == "done" and len(s["result"]["steps"][4]["hints"]) == 1
    c2.post(f"/sessions/{sid}/steps/5/hint")
    assert parts.names().count("make_hints") == 1  # the stored ladder was reused
    raw = json.loads((store._dir() / f"{sid}.json").read_text())
    assert len(raw["ladders"]["5"]["hints"]) == 3  # the full ladder is in the store...
    assert len(s["result"]["steps"][4]["hints"]) == 1  # ...but only revealed hints went out


def test_interrupted_run_is_resumed_after_restart(parts):
    sup1 = make_supervisor(parts)
    s = sup1.create_session(lines=LINES)

    def interrupted(x):  # as if the process died during formalising
        x.confirmed, x.state, x.run = True, "formalising", 1
    store.mutate(s.id, interrupted)
    sup2 = make_supervisor(parts)
    assert sup2.recover() == [s.id]
    sup2.wait(s.id, timeout=5)
    assert store.load(s.id).state == "done"


# ---------------------------------------------------------------- memory and the run log


def test_pattern_spotted_after_two_sessions_and_recheck_does_not_double_count(client, sup):
    a = checked(client, sup)["session_id"]
    confirm(client, sup, a)  # re-check the same session
    p = client.get("/students/local/patterns").json()
    assert p["mistake_counts"] == {"hypothesis_out_of_range": 1}
    checked(client, sup)
    p = client.get("/students/local/patterns").json()
    pat = p["patterns"][0]
    assert pat["count"] == 2 and pat["spotted"] and pat["message"].startswith("Pattern spotted")
    assert pat["practice_questions"] == ["Practice 1 for hypothesis_out_of_range",
                                         "Practice 2 for hypothesis_out_of_range"]
    assert client.get("/students/nobody/patterns").json()["patterns"] == []


def test_run_log_counts_model_calls_and_writes_jsonl(client, sup, parts, data_dir):
    parts.fake_model_calls = 2
    sid = checked(client, sup)["session_id"]
    log = client.get(f"/sessions/{sid}/log").json()
    f = next(e for e in log["entries"] if e["decision"] == "formalise")
    assert f["model_calls"] == 2 and f["tokens"] == 300 and f["agent"] == "lean" and f["seconds"] >= 0
    lines = (data_dir / "runlog.jsonl").read_text().splitlines()
    assert all(json.loads(x)["session_id"] for x in lines) and len(lines) == len(log["entries"])


# ---------------------------------------------------------------- streaming


def test_sse_streams_progress_and_finishes(client, sup, parts):
    parts.hang["formalise"] = 0.3
    sid = typed(client)["session_id"]
    client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in LINES]})
    events = []
    with client.stream("GET", f"/sessions/{sid}/events") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    phases = [(e["agent"], e["phase"]) for e in events]
    assert ("lean", "start") in phases and ("lean", "heartbeat") in phases and ("lean", "end") in phases
    assert ("checker", "end") in phases and ("supervisor", "decision") in phases
    assert phases[-1] == ("supervisor", "finished")
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    assert all(set(e) == {"seq", "state", "agent", "phase", "message", "seconds"} for e in events)
    # reconnecting after the last event gives just "finished"
    last = events[-1]["seq"]
    with client.stream("GET", f"/sessions/{sid}/events", headers={"Last-Event-ID": str(last)}) as r:
        rest = [json.loads(x[6:]) for x in r.iter_lines() if x.startswith("data: ")]
    assert [e["phase"] for e in rest] == ["finished"]


def test_progress_is_in_the_session_while_running(client, sup, parts):
    gate = parts.gate("formalise")  # hold formalise open until we have looked
    try:
        sid = typed(client)["session_id"]
        client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in LINES]})
        assert parts.entered["formalise"].wait(10)
        s = None
        for _ in range(500):  # the "start" event follows the call within milliseconds; allow a loaded laptop
            s = client.get(f"/sessions/{sid}").json()
            if s["progress"] and s["progress"]["agent"] == "lean":
                break
            time.sleep(0.02)
        assert s["state"] == "formalising" and s["progress"]["agent"] == "lean"
    finally:
        gate.set()
    sup.wait(sid, timeout=20)
    assert client.get(f"/sessions/{sid}").json()["progress"] is None


def test_the_budget_clock_stops_when_the_run_stops(client, sup):
    """Found in rehearsal: a finished proof showed "9 min 25 s of 10 min" because the clock kept running."""
    sid = checked(client, sup)["session_id"]
    first = client.get(f"/sessions/{sid}").json()["budget"]["seconds_used"]
    time.sleep(0.4)
    assert client.get(f"/sessions/{sid}").json()["budget"]["seconds_used"] == first
    assert store.load(sid).budget.ended_at is not None
