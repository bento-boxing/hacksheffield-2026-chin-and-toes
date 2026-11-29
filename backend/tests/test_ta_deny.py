"""TA deny (the TA keeps margin's verdict), the optional override note, and offers after an override."""

import threading

import pytest

from margin import store
from margin.supervisor import Supervisor
from tests.conftest import make_client
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

NOTE = "Line 5 uses the hypothesis at k = 1 when n = 2, where it does not hold."
HINT = "What is k when n = 2?"
CONFIRM = {"lines": [{"text": t} for t in LINES]}


@pytest.fixture
def real5(parts):
    """Fake parts 1 to 4, the real escalation module (as in the app)."""
    sup = Supervisor(parts.agents(real_escalation=True), heartbeat=0.05)
    return sup, make_client(sup)


def checked(c, sup) -> str:
    sid = c.post("/sessions", json={"lines": LINES, "context": CONTEXT, "claim": CLAIM}).json()["session_id"]
    assert c.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202
    sup.wait(sid, 20)
    return sid


def sent(c, sid, step=5, message="I think it is fine") -> str:
    eid = c.post(f"/sessions/{sid}/steps/{step}/dispute", json={"message": message}).json()["escalations"][-1]["id"]
    assert c.post(f"/sessions/{sid}/escalations/{eid}/open").status_code == 200
    assert c.post(f"/sessions/{sid}/escalations/{eid}/send").status_code == 200
    return eid


def esc(c, sid, eid) -> dict:
    return next(e for e in c.get(f"/sessions/{sid}").json()["escalations"] if e["id"] == eid)


# ---------------------------------------------------------------- deny


def test_deny_keeps_the_line_and_records_the_note_and_hint(real5, parts):
    sup, c = real5
    sid = checked(c, sup)
    for _ in range(2):
        c.post(f"/sessions/{sid}/steps/5/hint")
    before = c.get(f"/sessions/{sid}").json()["result"]
    eid = sent(c, sid)
    r = c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE, "hint": HINT})
    assert r.status_code == 200
    d = r.json()
    assert set(d) == set(c.get(f"/ta/escalations/{eid}").json())  # the same shape as GET /ta/escalations/{eid}
    assert d["escalation"]["status"] == "denied" and d["escalation"]["ta_note"] == NOTE
    assert d["escalation"]["ta_hint"] == HINT
    after = c.get(f"/sessions/{sid}").json()["result"]
    assert after == before  # status, reason, counterexample, passes_with, depends_on, revealed hints: untouched
    assert "apply_override" not in parts.names()
    e = esc(c, sid, eid)
    assert e["status"] == "denied" and e["ta_note"] == NOTE and e["ta_hint"] == HINT
    log = store.load(sid).log[-1]
    assert log["by"] == "ta" and log["decision"] == "deny" and log["outcome"] == "ok"


@pytest.mark.parametrize("body", [{"note": NOTE}, {"note": NOTE, "hint": None}, {"note": NOTE, "hint": "   "}])
def test_deny_without_a_hint_gives_null(real5, body):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    d = c.post(f"/ta/escalations/{eid}/deny", json=body).json()
    assert d["escalation"]["status"] == "denied" and d["escalation"]["ta_hint"] is None


@pytest.mark.parametrize("body", [None, {}, {"note": ""}, {"note": "   "}, {"note": None, "hint": HINT}])
def test_deny_needs_a_note(real5, body):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    r = c.post(f"/ta/escalations/{eid}/deny", json=body) if body is not None else c.post(f"/ta/escalations/{eid}/deny")
    assert r.status_code == 400 and r.json()["detail"].startswith("Please write a note")
    assert esc(c, sid, eid)["status"] == "sent"


def test_deny_unknown_escalation_is_404(real5):
    sup, c = real5
    assert c.post("/ta/escalations/e-00000000/deny", json={"note": NOTE}).status_code == 404


def test_deny_before_the_student_sent_it_is_409(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = c.post(f"/sessions/{sid}/steps/5/dispute", json={"message": "x"}).json()["escalations"][-1]["id"]
    r = c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE})
    assert r.status_code == 409 and r.json()["detail"] == "The student has not sent this escalation yet."  # offered
    c.post(f"/sessions/{sid}/escalations/{eid}/open")
    assert c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE}).status_code == 409  # opened


def test_deny_twice_and_deny_after_override_and_override_after_deny_are_409(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    assert c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE}).status_code == 200
    r = c.post(f"/ta/escalations/{eid}/deny", json={"note": "again"})
    assert r.status_code == 409 and r.json()["detail"] == "This escalation has already been answered."
    assert c.post(f"/ta/escalations/{eid}/override", json={"note": "fine"}).status_code == 409
    assert esc(c, sid, eid)["ta_note"] == NOTE  # unchanged by the refused calls
    sid2 = checked(c, sup)
    eid2 = sent(c, sid2)
    assert c.post(f"/ta/escalations/{eid2}/override", json={"note": "fine"}).status_code == 200
    assert c.post(f"/ta/escalations/{eid2}/deny", json={"note": NOTE}).status_code == 409


def test_deny_of_a_stale_escalation_is_409(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    assert c.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202  # re-check: sent -> stale
    sup.wait(sid, 20)
    r = c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE})
    assert r.status_code == 409 and "changed this proof" in r.json()["detail"]


def test_deny_while_the_proof_is_being_rechecked_is_409(real5, parts):
    """The same-run guard: a sent escalation whose session is in the middle of a run."""
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)

    def mid_run(x):  # as if a run were going (the state a re-check sets) without staling the escalation
        x.state = "checking"
    store.mutate(sid, mid_run)
    r = c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE})
    assert r.status_code == 409 and r.json()["detail"].startswith("This proof is being checked again")
    assert esc(c, sid, eid)["status"] == "sent"


def test_deny_racing_a_recheck_ends_consistently(real5):
    sup, c = real5
    for _ in range(5):
        sid = checked(c, sup)
        eid = sent(c, sid)
        box = {}
        go = threading.Barrier(2)
        t1 = threading.Thread(target=lambda: (go.wait(), box.setdefault(
            "deny", c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE}))))
        t2 = threading.Thread(target=lambda: (go.wait(), box.setdefault(
            "lines", c.post(f"/sessions/{sid}/lines", json=CONFIRM))))
        t1.start(); t2.start(); t1.join(10); t2.join(10)
        sup.wait(sid, 20)
        status = esc(c, sid, eid)["status"]
        assert box["lines"].status_code == 202
        if box["deny"].status_code == 200:
            assert status == "denied"  # denied first: kept as history through the re-check
        else:
            assert box["deny"].status_code == 409 and status == "stale"  # re-check first


def test_a_denied_escalation_stays_as_history_after_a_recheck(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE, "hint": HINT})
    assert c.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202
    sup.wait(sid, 20)
    e = esc(c, sid, eid)
    assert e["status"] == "denied" and e["ta_note"] == NOTE and e["ta_hint"] == HINT
    assert [i["status"] for i in c.get("/ta/escalations").json()["escalations"] if i["id"] == eid] == ["denied"]
    assert c.get(f"/ta/escalations/{eid}").status_code == 409  # from an earlier check, like a resolved one
    # in the new check the line can be asked about again
    s = c.post(f"/sessions/{sid}/steps/5/dispute", json={"message": "again"}).json()
    assert [x["status"] for x in s["escalations"] if x["step"] == 5] == ["denied", "offered"]


def test_the_inbox_lists_denied(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE})
    inbox = c.get("/ta/escalations").json()["escalations"]
    assert [(i["id"], i["status"]) for i in inbox] == [(eid, "denied")]
    assert c.get(f"/ta/escalations/{eid}").json()["escalation"]["status"] == "denied"


def test_stuck_and_dispute_on_a_denied_line_create_nothing_new(real5):
    sup, c = real5
    sid = checked(c, sup)
    for _ in range(3):
        c.post(f"/sessions/{sid}/steps/5/hint")
    eid = sent(c, sid, message="first")
    c.post(f"/ta/escalations/{eid}/deny", json={"note": NOTE})
    for call in (lambda: c.post(f"/sessions/{sid}/steps/5/stuck"),
                 lambda: c.post(f"/sessions/{sid}/steps/5/dispute", json={"message": "second"})):
        r = call()
        assert r.status_code == 200
        es = [e for e in r.json()["escalations"] if e["step"] == 5]
        assert [(e["id"], e["status"], e["student_message"]) for e in es] == [(eid, "denied", "first")]


def test_ta_hint_is_null_everywhere_else(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = c.post(f"/sessions/{sid}/steps/5/dispute", json={"message": "x"}).json()["escalations"][-1]["id"]
    assert esc(c, sid, eid)["ta_hint"] is None  # offered
    assert c.post(f"/sessions/{sid}/escalations/{eid}/open").json()["ta_hint"] is None
    assert c.post(f"/sessions/{sid}/escalations/{eid}/send").json()["ta_hint"] is None
    assert c.get(f"/ta/escalations/{eid}").json()["escalation"]["ta_hint"] is None
    assert c.post(f"/ta/escalations/{eid}/override").json()["escalation"]["ta_hint"] is None  # resolved


# ---------------------------------------------------------------- override: the note is optional


@pytest.mark.parametrize("call", ["no body", "empty", "blank", "null"])
def test_override_without_a_note(real5, call):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    url = f"/ta/escalations/{eid}/override"
    r = {"no body": lambda: c.post(url), "empty": lambda: c.post(url, json={}),
         "blank": lambda: c.post(url, json={"note": "  "}), "null": lambda: c.post(url, json={"note": None})}[call]()
    assert r.status_code == 200
    d = r.json()
    assert d["escalation"]["status"] == "resolved" and d["escalation"]["ta_note"] is None
    st5 = c.get(f"/sessions/{sid}").json()["result"]["steps"][4]
    assert st5["status"] == "verified" and st5["reason"] == "Accepted by your TA."
    assert st5["counterexample"] is None and st5["passes_with"] is None and st5["hints"] == []


def test_override_with_a_note_is_as_before(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid = sent(c, sid)
    d = c.post(f"/ta/escalations/{eid}/override", json={"note": "T(3) checked directly."}).json()
    assert d["escalation"]["ta_note"] == "T(3) checked directly."
    assert c.get(f"/sessions/{sid}").json()["result"]["steps"][4]["reason"] == "Accepted by your TA: T(3) checked directly."


def test_override_without_a_note_with_the_fallback(parts):
    """If the escalation module is unavailable the supervisor's fallback override also gives the plain reason."""
    parts.not_implemented.add("apply_override")
    sup = Supervisor(parts.agents(), heartbeat=0.05)
    c = make_client(sup)
    sid = checked(c, sup)
    eid = sent(c, sid)
    assert c.post(f"/ta/escalations/{eid}/override").status_code == 200
    assert c.get(f"/sessions/{sid}").json()["result"]["steps"][4]["reason"] == "Accepted by your TA."


# ---------------------------------------------------------------- after an override: unsent offers on fixed lines go


def test_an_override_drops_unsent_offers_on_lines_that_no_longer_have_a_problem(real5):
    sup, c = real5
    sid = checked(c, sup)
    eid5 = sent(c, sid, step=5)
    o6 = c.post(f"/sessions/{sid}/steps/6/dispute", json={"message": "6 is fine"}).json()["escalations"][-1]["id"]
    assert esc(c, sid, o6)["status"] == "offered"
    c.post(f"/ta/escalations/{eid5}/override")
    s = c.get(f"/sessions/{sid}").json()
    assert s["result"]["steps"][5]["depends_on"] == []  # line 6 no longer rests on line 5
    assert [e["id"] for e in s["escalations"]] == [eid5]  # the unsent offer on line 6 is gone
    assert any(e["decision"] == "override" and "unsent offers on lines [6] dropped" in e["message"]
               for e in store.load(sid).log)


def test_an_override_keeps_sent_escalations_and_offers_on_lines_still_wrong(real5, parts):
    sup, c = real5
    sid = checked(c, sup)
    eid5 = sent(c, sid, step=5)
    eid6 = sent(c, sid, step=6)  # sent: left alone
    o1 = c.post(f"/sessions/{sid}/steps/1/dispute", json={"message": "x"}).json()["escalations"][-1]["id"]
    c.post(f"/ta/escalations/{eid5}/override")
    s = c.get(f"/sessions/{sid}").json()
    statuses = {e["id"]: e["status"] for e in s["escalations"]}
    assert statuses[eid5] == "resolved" and statuses[eid6] == "sent"
    # line 1 was plainly verified all along: the student's question about it is not the override's business
    assert statuses[o1] == "offered"
