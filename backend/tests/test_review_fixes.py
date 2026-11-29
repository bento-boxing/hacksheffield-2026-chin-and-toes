"""Part 6 review fixes: invalid agent output, event stream per run, races, escalation hand-over, budget, contract.

Each test names the review item it covers.
"""

import io
import json
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from margin import config, escalation, store
from margin.schemas import CheckResult, EmailDraft, HintLadder, Line, Transcription
from margin.supervisor import Supervisor
from tests.conftest import make_client, make_supervisor
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

CONFIRM = {"lines": [{"text": t} for t in LINES]}


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    return buf.getvalue()


def typed(c, lines=LINES):
    r = c.post("/sessions", json={"lines": lines, "context": CONTEXT, "claim": CLAIM})
    assert r.status_code == 201, r.text
    return r.json()["session_id"]


def checked(c, sup, lines=LINES):
    sid = typed(c, lines)
    assert c.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in lines]}).status_code == 202
    sup.wait(sid, timeout=20)
    return sid


def until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def to_sent(c, sid, step=5):
    for _ in range(3):
        assert c.post(f"/sessions/{sid}/steps/{step}/hint").status_code == 200
    eid = c.post(f"/sessions/{sid}/steps/{step}/stuck").json()["escalations"][-1]["id"]
    assert c.post(f"/sessions/{sid}/escalations/{eid}/open").status_code == 200
    r = c.post(f"/sessions/{sid}/escalations/{eid}/send")
    assert r.status_code == 200, r.text
    return eid


def in_thread(fn):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", fn()))
    t.start()
    return t, box


# ================================================================ 1, 10, 18: invalid agent output


def test_1_checker_invalid_status_is_an_agent_failure_not_a_broken_session(client, sup, parts):
    orig = parts.check_proof

    def bad(spec):
        res = orig(spec)
        res.steps[0].status = "verifed"  # pydantic does not validate assignment
        return res

    sup.agents.check_proof = bad
    sid = checked(client, sup)
    r = client.get(f"/sessions/{sid}")
    assert r.status_code == 200
    s = r.json()
    assert s["state"] == "failed" and s["message"].startswith("We could not check this proof")
    assert [(e["decision"], e["outcome"]) for e in client.get(f"/sessions/{sid}/log").json()["entries"]
            if e["decision"] == "check"] == [("check", "error"), ("check", "error")]
    store.load(sid)  # the file on disk is valid
    sup.agents.check_proof = orig
    assert client.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202  # the student can retry
    sup.wait(sid, 10)
    assert client.get(f"/sessions/{sid}").json()["state"] == "done"


def test_1_formalise_wrong_number_of_steps(client, sup, parts):
    orig = parts.formalise
    sup.agents.formalise = lambda lines, context="", claim="", **kw: orig(lines[:-1], context, claim, **kw)
    sid = checked(client, sup)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed" and s["message"].startswith("We could not turn your lines")
    assert ("formalise", "error") in [(e["decision"], e["outcome"])
                                      for e in client.get(f"/sessions/{sid}/log").json()["entries"]]


def test_1_unknown_mistake_type_is_dropped(client, sup):
    sup.agents.classify_mistake = lambda step: "banana"
    sid = checked(client, sup)
    assert client.get(f"/sessions/{sid}").status_code == 200
    s = store.load(sid)
    assert s.state == "done" and all(st.detail.mistake_type is None for st in s.result.steps)
    assert client.get("/students/local/patterns").json()["mistake_counts"] == {}
    assert client.get("/ta/escalations").status_code == 200 and len(store.all_sessions()) == 1
    rem = next(e for e in s.log if e["decision"] == "remember")
    assert rem["outcome"] == "fallback"


def test_1_unknown_trigger_uses_the_rule_in_code(client, sup, parts):
    parts.untranslated_always = [7]
    sup.agents.should_escalate = lambda step, **kw: "banana"
    sid = checked(client, sup)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "done" and [(e["step"], e["trigger"]) for e in s["escalations"]] == \
        [(7, "not_justified_after_retries")]


def test_1_two_hint_ladder_falls_back_to_three(client, sup):
    sup.agents.make_hints = lambda *a: HintLadder(hints=["a", "b"])
    sid = checked(client, sup)
    r = client.post(f"/sessions/{sid}/steps/5/hint")
    assert r.status_code == 200
    for _ in range(2):
        r = client.post(f"/sessions/{sid}/steps/5/hint")
    hints = r.json()["result"]["steps"][4]["hints"]
    assert len(hints) == 3 and hints[0].startswith("Look again at line 5")
    hint_entry = next(e for e in client.get(f"/sessions/{sid}/log").json()["entries"] if e["decision"] == "hint")
    assert hint_entry["outcome"] == "fallback" and hint_entry["source"] == "fallback"


def test_1_invalid_ladder_value_is_caught(client, sup):
    def bad(*a):
        ladder = HintLadder(hints=["a", "b", "c"])
        ladder.source = "banana"
        return ladder

    sup.agents.make_hints = bad
    sid = checked(client, sup)
    assert client.post(f"/sessions/{sid}/steps/5/hint").status_code == 200
    assert store.load(sid).ladders[5].source == "template"


def test_1_tutor_timeout_uses_fallback(parts):
    sup = make_supervisor(parts, agent_timeout=0.3)
    c = make_client(sup)
    sid = checked(c, sup)
    gate = parts.gate("make_hints")
    try:
        t0 = time.monotonic()
        r = c.post(f"/sessions/{sid}/steps/5/hint")
        assert r.status_code == 200 and time.monotonic() - t0 < 10
        assert len(r.json()["result"]["steps"][4]["hints"]) == 1
        e = next(e for e in c.get(f"/sessions/{sid}/log").json()["entries"] if e["decision"] == "hint")
        assert e["outcome"] == "fallback" and e["message"].startswith("tutor timeout")
    finally:
        gate.set()


def test_1_invalid_draft_view_and_override_use_fallbacks(client, sup):
    def bad_draft(*a, **k):
        d = EmailDraft(subject="s", body="b")
        d.source = "banana"
        return d

    def bad_override(proof, step, note):
        out = proof.model_copy(deep=True)
        out.steps[step - 1].status = "accepted"
        return out

    sup.agents.draft_email = bad_draft
    sup.agents.ta_view = lambda proof, step: {"step": step}
    sup.agents.apply_override = bad_override
    sid = checked(client, sup)
    eid = to_sent(client, sid)
    s = store.load(sid)
    assert s.escalation(eid).draft.source == "template"
    assert client.get(f"/ta/escalations/{eid}").json()["view"]["step"] == 5
    d = client.post(f"/ta/escalations/{eid}/override", json={"note": "ok"})
    assert d.status_code == 200 and d.json()["steps"][4]["status"] == "verified"


@pytest.mark.parametrize("bad", [
    Transcription.model_construct(lines=[3, "x"], source="model"),  # not lines at all
    [Line(n=1, text="a")],  # a list, not a Transcription
    Transcription.model_construct(lines=[], source="model"),
])
def test_10_malformed_vision_output_lets_the_student_type(client, sup, bad):
    sup.agents.read_images = lambda images, **kw: bad
    sid = client.post("/sessions", files=[("images", ("p.png", png(), "image/png"))]).json()["session_id"]
    sup.wait(sid, 10)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "awaiting_confirmation" and s["message"].startswith("We could not read the photo")
    assert s["lines"] == [{"n": 1, "text": "", "flag": "We could not read this image. Please type your lines.",
                           "page": None, "unreadable": False}]


def test_10_vision_dict_lines_are_validated(client, sup):
    sup.agents.read_images = lambda images, **kw: Transcription.model_construct(lines=[{"n": 7, "text": "x"}],
                                                                          source="model")
    sid = client.post("/sessions", files=[("images", ("p.png", png(), "image/png"))]).json()["session_id"]
    sup.wait(sid, 10)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "awaiting_confirmation" and [(ln["n"], ln["text"]) for ln in s["lines"]] == [(1, "x")]


def test_1_store_never_writes_an_invalid_session(sup):
    s = sup.create_session(lines=LINES)
    before = (store._dir() / f"{s.id}.json").read_text()
    s.state = "bogus"
    with pytest.raises(ValueError):
        store.save(s)
    assert (store._dir() / f"{s.id}.json").read_text() == before


def test_1_corrupt_session_file_becomes_a_clean_failed_state(client, sup):
    sid = checked(client, sup)
    path = store._dir() / f"{sid}.json"
    raw = json.loads(path.read_text())
    raw["result"]["steps"][0]["status"] = "verifed"
    path.write_text(json.dumps(raw))
    r = client.get(f"/sessions/{sid}")
    assert r.status_code == 200
    s = r.json()
    assert s["state"] == "failed" and s["message"].startswith("Something went wrong on our side")
    assert [ln["text"] for ln in s["lines"]] == LINES and s["claim"] == CLAIM
    assert (store._dir() / f"{sid}.corrupt").exists()
    assert client.get("/ta/escalations").status_code == 200
    assert client.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202
    sup.wait(sid, 10)
    assert client.get(f"/sessions/{sid}").json()["state"] == "done"
    path.write_text("{not json")
    assert client.get(f"/sessions/{sid}").json()["state"] == "failed"


# ================================================================ 2: the event stream, one run at a time


def read_stream(c, sid, headers=None):
    frames, cur = [], {}
    with c.stream("GET", f"/sessions/{sid}/events", headers=headers or {}) as r:
        for line in r.iter_lines():
            if line.startswith("id: "):
                cur["id"] = int(line[4:])
            elif line.startswith("data: "):
                cur["data"] = json.loads(line[6:])
            elif line == "" and cur:
                frames.append(cur)
                cur = {}
    if cur:
        frames.append(cur)
    return frames


def test_2_stream_after_photo_then_confirm_shows_the_check_run(client, sup, parts):
    sid = client.post("/sessions", files=[("images", ("p.png", png(), "image/png"))]).json()["session_id"]
    sup.wait(sid, 10)
    assert client.get(f"/sessions/{sid}").json()["state"] == "awaiting_confirmation"
    gate = parts.gate("formalise")
    assert client.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202
    threading.Timer(0.3, gate.set).start()
    frames = read_stream(client, sid)
    evs = [f["data"] for f in frames]
    assert evs[0]["state"] == "formalising"  # nothing from the read run
    assert all(e["state"] != "awaiting_confirmation" for e in evs)
    assert [e["phase"] for e in evs].count("finished") == 1 and evs[-1]["phase"] == "finished"
    assert evs[-1]["state"] == "done"
    assert ("lean", "start") in [(e["agent"], e["phase"]) for e in evs]
    assert all("id" in f and f["id"] == f["data"]["seq"] for f in frames)  # every event has its own id
    assert len({f["id"] for f in frames}) == len(frames)


def test_2_stream_on_a_finished_session_is_one_fresh_finished_event(client, sup):
    sid = checked(client, sup)
    frames = read_stream(client, sid)
    assert len(frames) == 1 and frames[0]["data"]["phase"] == "finished" and frames[0]["data"]["state"] == "done"
    assert frames[0]["id"] == frames[0]["data"]["seq"] > sup.events.since(sid, 0)[0]["seq"] - 1


def test_2_event_ids_keep_increasing_after_a_restart(parts):
    sup1 = make_supervisor(parts)
    c1 = make_client(sup1)
    sid = checked(c1, sup1)
    old = sup1.events.last_seq(sid)
    time.sleep(0.01)
    sup2 = make_supervisor(parts)
    assert sup2.events.emit(sid, "done", "supervisor", "decision", "x")["seq"] > old


# ================================================================ 3: races with a re-check


def test_3_hint_in_flight_during_a_recheck_is_refused_cleanly(client, sup, parts):
    sid = checked(client, sup)
    gate = parts.gate("make_hints")
    t, box = in_thread(lambda: client.post(f"/sessions/{sid}/steps/5/hint"))
    assert parts.entered["make_hints"].wait(5)
    # a re-check while the ladder is being written is refused (integration review, item 2): it could otherwise
    # receive the hint's `finished` event, and the hint would be refused after a long wait
    r = client.post(f"/sessions/{sid}/lines", json=CONFIRM)
    assert r.status_code == 409 and "still working" in r.json()["detail"]
    gate.set()
    t.join(10)
    assert box["r"].status_code == 200
    assert client.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202  # once the hint is done
    sup.wait(sid, 10)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "done" and s["result"]["steps"][4]["hints"] == []


def test_3_override_in_flight_during_a_recheck_with_an_edited_line(client, sup, parts):
    sid = checked(client, sup)
    eid = to_sent(client, sid)
    edited = list(LINES)
    edited[4] = "By the induction hypothesis (EDITED), T(k) ≤ 2 log₂ k."
    gate = parts.gate("apply_override")
    t1, b1 = in_thread(lambda: client.post(f"/ta/escalations/{eid}/override", json={"note": "fine"}))
    assert parts.entered["apply_override"].wait(5)
    t2, b2 = in_thread(lambda: client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": x} for x in edited]}))
    time.sleep(0.2)
    gate.set()
    t1.join(10)
    t2.join(10)
    assert b1["r"].status_code == 200 and b2["r"].status_code == 202
    sup.wait(sid, 10)
    s = client.get(f"/sessions/{sid}").json()
    st5 = s["result"]["steps"][4]
    assert s["state"] == "done" and st5["student_line"] == edited[4] and st5["status"] == "missing_condition"
    assert not st5["reason"].startswith("Accepted by your TA")
    run2 = [e["decision"] for e in client.get(f"/sessions/{sid}/log").json()["entries"] if e["run"] == 2]
    assert "check" in run2


def test_3_concurrent_hints_reveal_in_order_and_write_one_ladder(client, sup, parts):
    sid = checked(client, sup)
    threads = [in_thread(lambda: client.post(f"/sessions/{sid}/steps/5/hint")) for _ in range(5)]
    for t, _ in threads:
        t.join(10)
    codes = sorted(b["r"].status_code for _, b in threads)
    assert codes == [200, 200, 200, 409, 409]
    assert parts.names().count("make_hints") == 1
    assert client.get(f"/sessions/{sid}").json()["result"]["steps"][4]["hints"] == store.load(sid).ladders[5].hints


def test_3_concurrent_confirms_start_one_run(client, sup):
    sid = typed(client)
    threads = [in_thread(lambda: client.post(f"/sessions/{sid}/lines", json=CONFIRM)) for _ in range(5)]
    for t, _ in threads:
        t.join(10)
    assert sorted(b["r"].status_code for _, b in threads).count(202) == 1
    sup.wait(sid, 10)
    assert [e["decision"] for e in store.load(sid).log].count("formalise") == 1


# ================================================================ 4, 5, 6: the email, with the real part 5


@pytest.fixture
def real5(parts):
    sup = Supervisor(parts.agents(real_escalation=True), heartbeat=0.05)
    return sup, make_client(sup)


def test_4_the_email_states_the_question(real5, parts):
    sup, c = real5
    sid = checked(c, sup)
    eid = to_sent(c, sid)
    e = store.load(sid).escalation(eid)
    assert e.draft.body.count(CLAIM) == 1 and CONTEXT in e.draft.body  # stated once, not as title and claim


def test_4_fake_receives_claim_and_context(client, sup, parts):
    sid = checked(client, sup)
    to_sent(client, sid)
    call = next(c for c in parts.calls if c[0] == "draft_email")
    assert call[2] == {"claim": CLAIM, "context": CONTEXT}


def test_5_bad_address_is_a_400_and_nothing_is_sent(real5):
    sup, c = real5
    sid = checked(c, sup)
    for _ in range(3):
        c.post(f"/sessions/{sid}/steps/5/hint")
    eid = c.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"][0]["id"]
    c.post(f"/sessions/{sid}/escalations/{eid}/open")
    for bad in ["not an address", "ta@uni.ac.uk\nBcc: everyone@uni.ac.uk"]:
        r = c.post(f"/sessions/{sid}/escalations/{eid}/send", json={"to": bad})
        assert r.status_code == 400 and r.json()["detail"].startswith("That does not look like an email address")
        assert store.load(sid).escalation(eid).status == "opened"
    r = c.post(f"/sessions/{sid}/escalations/{eid}/send", json={"to": "TA Name <ta@uni.ac.uk>"})
    assert r.status_code == 200 and r.json()["mailto"].startswith("mailto:ta@uni.ac.uk?")


def test_5_fallback_handoff_only_for_a_missing_module_and_it_refuses_header_injection(client, sup, parts):
    parts.not_implemented.add("handoff")
    sid = checked(client, sup)
    for _ in range(3):
        client.post(f"/sessions/{sid}/steps/5/hint")
    eid = client.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"][0]["id"]
    client.post(f"/sessions/{sid}/escalations/{eid}/open")
    r = client.post(f"/sessions/{sid}/escalations/{eid}/send", json={"to": "a@b.c\nBcc: x@y.z"})
    assert r.status_code == 400
    r = client.post(f"/sessions/{sid}/escalations/{eid}/send", json={"to": "a@b.c"})
    assert r.status_code == 200 and "\nBcc" not in r.json()["eml"]
    parts.not_implemented.discard("handoff")
    parts.fail.add("handoff")  # any other failure: 503, no fallback
    sid2 = checked(client, sup)
    for _ in range(3):
        client.post(f"/sessions/{sid2}/steps/5/hint")
    eid2 = client.post(f"/sessions/{sid2}/steps/5/stuck").json()["escalations"][0]["id"]
    client.post(f"/sessions/{sid2}/escalations/{eid2}/open")
    assert client.post(f"/sessions/{sid2}/escalations/{eid2}/send").status_code == 503


def test_6_eml_is_served_exactly_as_part_5_wrote_it(real5):
    sup, c = real5
    sid = checked(c, sup)
    for _ in range(3):
        c.post(f"/sessions/{sid}/steps/5/hint")
    eid = c.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"][0]["id"]
    body = c.post(f"/sessions/{sid}/escalations/{eid}/open").json()["draft"]["body"] + "\n" + "é" * 1200
    c.put(f"/sessions/{sid}/escalations/{eid}", json={"body": body})
    r = c.post(f"/sessions/{sid}/escalations/{eid}/send", json={"to": "ta@uni.ac.uk"})
    assert r.headers["content-type"].startswith("application/json")
    draft = store.load(sid).escalation(eid).draft
    assert r.json()["eml"] == escalation.handoff(draft, "ta@uni.ac.uk")[1]


# ================================================================ 7, 8, 9: budget and re-check


def test_7_wall_clock_starts_when_the_run_starts(parts):
    parts.hang["formalise"] = 1.5
    sup = make_supervisor(parts, max_seconds=3.0, max_runs=1)  # one worker: the second session really queues
    c = make_client(sup)
    a, b = typed(c), typed(c)
    c.post(f"/sessions/{a}/lines", json=CONFIRM)
    c.post(f"/sessions/{b}/lines", json=CONFIRM)
    queued = c.get(f"/sessions/{b}").json()
    assert queued["budget"]["seconds_used"] == 0  # queued: the clock has not started
    assert queued["progress"]["message"] == "Another proof is being checked: yours is next."
    sup.wait(a, 20)
    sup.wait(b, 20)
    assert store.load(a).state == "done" and store.load(b).state == "done"


def test_8_budget_spent_after_the_check_still_offers_escalations(parts):
    parts.untranslated_always = [7]
    sup = make_supervisor(parts, max_actions=2)
    c = make_client(sup)
    sid = checked(c, sup)
    s = c.get(f"/sessions/{sid}").json()
    assert s["state"] == "done" and [(e["step"], e["trigger"]) for e in s["escalations"]] == \
        [(7, "not_justified_after_retries")]
    assert s["budget"]["actions_used"] == 2
    p = c.get("/students/local/patterns").json()
    assert p["mistake_counts"] == {"hypothesis_out_of_range": 1}


def test_8_budget_message_does_not_send_the_student_to_a_ta_they_cannot_reach(parts):
    sup = make_supervisor(parts, max_actions=1)
    c = make_client(sup)
    sid = checked(c, sup)
    s = c.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed" and "TA" not in s["message"] and "try again" in s["message"]


def test_9_recheck_makes_a_sent_escalation_stale(client, sup):
    sid = checked(client, sup)
    eid = to_sent(client, sid)
    edited = list(LINES)
    edited.insert(0, "Proof by strong induction.")  # line 5 is now a different line
    assert client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in edited]}).status_code == 202
    sup.wait(sid, 10)
    inbox = client.get("/ta/escalations").json()["escalations"]
    assert [(i["id"], i["status"], i["status_of_step"]) for i in inbox] == [(eid, "stale", None)]
    assert client.get(f"/ta/escalations/{eid}").status_code == 409
    r = client.post(f"/ta/escalations/{eid}/override", json={"note": "fine"})
    assert r.status_code == 409 and "changed this proof" in r.json()["detail"]
    s = client.get(f"/sessions/{sid}").json()
    assert all(st["status"] != "verified" or not st["reason"].startswith("Accepted") for st in s["result"]["steps"])
    # the student can ask again about the new line 5
    eid2 = to_sent(client, sid, step=5)
    assert eid2 != eid and client.get(f"/ta/escalations/{eid2}").status_code == 200


# ================================================================ 11, 12, 13, 14, 19


def test_11_log_api_has_no_raw_error_text(client, sup, parts, data_dir):
    def leaky(spec):
        raise RuntimeError("error: unsolved goals ⊢ secret_lean_goal")

    sup.agents.check_proof = leaky
    sid = checked(client, sup)
    api = json.dumps(client.get(f"/sessions/{sid}/log").json())
    assert "secret_lean_goal" not in api and "RuntimeError" in api
    jsonl = (data_dir / "runlog.jsonl").read_text()
    assert "secret_lean_goal" in jsonl
    assert "secret_lean_goal" not in (store._dir() / f"{sid}.json").read_text()


def test_12_typed_lines_must_be_text(client):
    r = client.post("/sessions", json={"lines": [None, {"text": "x"}, 3]})
    assert r.status_code == 400 and r.json()["detail"] == "Each line must be text."
    assert client.post("/sessions", json={"lines": ["a"], "claim": 3}).status_code == 400


def test_13_override_of_an_unsent_escalation_is_409(client, sup):
    sid = checked(client, sup)
    eid = client.post(f"/sessions/{sid}/steps/1/dispute", json={"message": "x"}).json()["escalations"][0]["id"]
    assert client.post(f"/ta/escalations/{eid}/override", json={"note": "x"}).status_code == 409
    client.post(f"/sessions/{sid}/escalations/{eid}/open")
    r = client.post(f"/ta/escalations/{eid}/override", json={"note": "x"})
    assert r.status_code == 409 and r.json()["detail"] == "The student has not sent this escalation yet."
    assert client.post("/ta/escalations/e-nothere/override", json={"note": "x"}).status_code == 404


def test_14_too_many_images_is_the_documented_413(client):
    for n in (7, 9, 70):
        r = client.post("/sessions", files=[("images", (f"p{i}.png", png(), "image/png")) for i in range(n)])
        assert r.status_code == 413 and r.json() == {"detail": "Please upload at most 6 photos."}, (n, r.text)


@pytest.mark.parametrize("bad", ["../profiles", "..", "s-x/../../etc", "s-x\x00", "", "s x", "s-x.json", "/etc"])
def test_19_store_refuses_crafted_ids(bad):
    with pytest.raises(KeyError):
        store._path(bad)
    with pytest.raises(KeyError):
        store.load(bad)
    assert store.exists(bad) is False
    with pytest.raises(KeyError):
        store.mutate(bad, lambda s: None)
