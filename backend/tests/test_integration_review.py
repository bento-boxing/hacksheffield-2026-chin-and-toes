"""Integration review fixes: no model / not golden, hint races, stuck on a resting line, honest /health, clean start."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from margin import config, lean_agent, runlog, store, supervisor
from margin.schemas import ProofSpec
from margin.supervisor import MSG, Supervisor
from tests.conftest import make_client, make_supervisor
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

REAL_FIXTURES = config.FIXTURES_DIR
CONFIRM = {"lines": [{"text": t} for t in LINES]}
TYPO = list(LINES)
TYPO[4] = "By the induction hypothesis, T(k) ≤ 2 log₂ k"  # one character off the golden demo: no golden match
sys.path.insert(0, str(config.BACKEND_DIR / "tools"))


def typed(c, lines=LINES):
    return c.post("/sessions", json={"lines": lines, "context": CONTEXT, "claim": CLAIM}).json()["session_id"]


def checked(c, sup, lines=LINES):
    sid = typed(c, lines)
    assert c.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in lines]}).status_code == 202
    sup.wait(sid, 60)
    return sid


def decisions(s):
    return [e["decision"] for e in s.log]


def in_thread(fn):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", fn()))
    t.start()
    return t, box


# ================================================================ 1: no model, or nothing translated


def fallback_formalise(parts, event):
    def formalise(lines, context="", claim="", *, only_steps=None, previous=None, trace=None):
        trace.append({"event": event, "role": "lean"})
        parts.calls.append(("formalise", (), {}))
        spec = parts.formalise(lines, context, claim)
        steps = [st.model_copy(update={"lean": None}) for st in spec.steps]
        return spec.model_copy(update={"source": "fallback", "steps": steps})
    return formalise


@pytest.mark.parametrize("event,message", [("model_error", "model_unavailable"), ("model_call", "untranslatable")])
def test_1_a_fallback_spec_with_no_golden_match_ends_clearly(client, sup, parts, event, message):
    sup.agents.formalise = fallback_formalise(parts, event)
    t0 = time.monotonic()
    sid = checked(client, sup, TYPO)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed" and s["message"] == MSG[message] and s["result"] is None
    assert s["escalations"] == [] and [ln["text"] for ln in s["lines"]] == TYPO  # lines kept for a retry
    ds = decisions(store.load(sid))
    assert ds == ["confirm", "formalise", "golden", "fail"]  # no reformalise, no check
    assert "check_proof" not in parts.names() and time.monotonic() - t0 < 10
    assert client.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in TYPO]}).status_code == 202


def test_1_model_not_reachable_is_known_in_seconds_and_skips_the_long_call(client, sup, parts):
    sup.agents.model_up = lambda: False
    t0 = time.monotonic()
    sid = checked(client, sup, TYPO)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed" and s["message"] == MSG["model_unavailable"] and s["escalations"] == []
    assert "formalise" not in parts.names() and time.monotonic() - t0 < 10
    e = next(x for x in store.load(sid).log if x["decision"] == "formalise")
    assert e["outcome"] == "error" and e["message"] == "unavailable: ConnectionError"


def test_1_model_not_reachable_but_the_proof_is_golden(client, sup, parts, monkeypatch):
    monkeypatch.setattr(config, "GOLDEN", True)
    parts.golden_spec = parts.formalise([store.Line(n=i, text=t) for i, t in enumerate(LINES, 1)])
    sup.agents.model_up = lambda: False
    sid = checked(client, sup)
    assert store.load(sid).state == "done"  # the golden store needs no model


def test_1_a_non_golden_proof_with_no_model_through_the_real_lean_agent(client, sup, monkeypatch, tmp_path):
    """The reviewer's case: the real Lean agent, the model address refusing connections, one typo off golden."""
    monkeypatch.setattr(config, "MODEL_URL", "http://127.0.0.1:9")
    # own lock folder: llm.chat takes the machine-wide model slot before calling, and another process on this
    # laptop (a live formalise) may hold it for minutes
    monkeypatch.setattr(config, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(config, "GOLDEN", True)
    monkeypatch.setattr(config, "LLM_CACHE", False)
    monkeypatch.setattr(config, "FIXTURES_DIR", REAL_FIXTURES)
    monkeypatch.setitem(supervisor._probe, "at", 0.0)
    sup.agents.formalise = lean_agent.formalise
    sup.agents.golden = supervisor.golden_lookup
    sup.agents.model_up = supervisor.model_reachable
    t0 = time.monotonic()
    sid = checked(client, sup, TYPO)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed" and s["message"] == MSG["model_unavailable"] and s["escalations"] == []
    assert time.monotonic() - t0 < 15
    # and with the quick check bypassed, the Lean agent's own trace tells us the model was unreachable
    sup.agents.model_up = lambda: True
    sid = checked(client, sup, TYPO)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "failed" and s["message"] == MSG["model_unavailable"] and s["escalations"] == []


def test_1_many_untranslated_lines_get_one_message_not_one_offer_each(client, sup, parts):
    parts.untranslated_always = [3, 4, 7]
    sid = checked(client, sup)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "done" and s["escalations"] == []
    assert s["message"].startswith("We could not check lines 3, 4 and 7.")
    parts.untranslated_always = [7, 8]
    s = client.get(f"/sessions/{checked(client, sup)}").json()
    assert [e["step"] for e in s["escalations"]] == [7, 8] and s["message"] == ""


# ================================================================ 2: a hint in progress and a re-check


def test_2_no_recheck_while_a_hint_is_being_written(client, sup, parts):
    sid = checked(client, sup)
    gate = parts.gate("make_hints")
    t, box = in_thread(lambda: client.post(f"/sessions/{sid}/steps/5/hint"))
    try:
        assert parts.entered["make_hints"].wait(10)
        r = client.post(f"/sessions/{sid}/lines", json=CONFIRM)
        assert r.status_code == 409
    finally:
        gate.set()
    t.join(10)
    assert box["r"].status_code == 200


def test_2_an_action_finished_never_lands_in_another_runs_stream():
    bus = runlog.EventBus()
    bus.new_run("s-1")
    window = bus.window("s-1")
    bus.new_run("s-1")  # a run started meanwhile
    run_start = bus.emit("s-1", "formalising", "supervisor", "decision", "go")
    assert bus.emit_in_window("s-1", window, "done", "supervisor", "finished", "Done.") is None
    assert [e["phase"] for e in bus.since("s-1", 0)] == ["decision"] and run_start["seq"] >= bus.window("s-1")


# ================================================================ 3: a hint in progress and a TA override


def test_3_a_hint_written_while_the_ta_accepts_the_line_is_refused(parts):
    sup = Supervisor(parts.agents(real_escalation=True), heartbeat=0.05)
    c = make_client(sup)
    sid = checked(c, sup)
    eid = c.post(f"/sessions/{sid}/steps/5/dispute", json={"message": "I think it is fine"}).json()["escalations"][-1]["id"]
    c.post(f"/sessions/{sid}/escalations/{eid}/open")
    c.post(f"/sessions/{sid}/escalations/{eid}/send")
    gate = parts.gate("make_hints")
    t, box = in_thread(lambda: c.post(f"/sessions/{sid}/steps/5/hint"))
    try:
        assert parts.entered["make_hints"].wait(10)
        assert c.post(f"/ta/escalations/{eid}/override", json={"note": "Fine."}).status_code == 200
    finally:
        gate.set()
    t.join(10)
    assert box["r"].status_code == 409 and "changed" in box["r"].json()["detail"]
    st5 = c.get(f"/sessions/{sid}").json()["result"]["steps"][4]
    assert st5["status"] == "verified" and st5["reason"] == "Accepted by your TA: Fine." and st5["hints"] == []
    assert 5 not in store.load(sid).ladders
    assert c.post(f"/sessions/{sid}/steps/5/hint").status_code == 409


# ================================================================ 4: stuck on a line that rests on another


def test_4_stuck_on_a_resting_line_points_to_the_line_it_rests_on(client, sup):
    sid = checked(client, sup)
    for _ in range(3):
        assert client.post(f"/sessions/{sid}/steps/6/hint").status_code == 200
    s = client.post(f"/sessions/{sid}/steps/6/stuck").json()
    assert s["escalations"] == []
    assert s["notice"] == ("Line 6 is a valid step, but it rests on line 5, which has a problem. Work on line 5 "
                           "first: its hints, and asking your TA, are there.")
    assert client.get(f"/sessions/{sid}").json()["notice"] is None  # one-off, not stored
    assert "notice" not in json.loads((store._dir() / f"{sid}.json").read_text())
    e = store.load(sid).log[-1]
    assert e["decision"] == "stuck" and e["message"] == "pointed to line 5"
    # a dispute on that line still creates an offer
    s = client.post(f"/sessions/{sid}/steps/6/dispute", json={"message": "fine"}).json()
    assert [(x["step"], x["trigger"]) for x in s["escalations"]] == [(6, "student_dispute")]


# ================================================================ 5: /health tells the truth about Lean


def test_5_a_failed_warm_up_is_reported_and_logged(parts, data_dir):
    import main

    def broken():
        raise RuntimeError("Lean is not working: unknown package 'Mathlib'")

    agents = parts.agents()
    agents.warm_up = broken
    sup = Supervisor(agents, heartbeat=0.05)
    with TestClient(main.create_app(supervisor=sup, recover=False)) as c:
        for _ in range(250):
            h = c.get("/health").json()
            if h["lean"] != "warming":
                break
            time.sleep(0.02)
    assert h["lean"] == "failed" and h["lean_warm"] is False and h["lean_error"] == "RuntimeError"
    assert h["warm_up_seconds"] is not None
    logged = [json.loads(x) for x in (data_dir / "runlog.jsonl").read_text().splitlines()]
    assert any(x.get("event") == "lean_warm_up_failed" and "Mathlib" in x["error"] for x in logged)


def test_5_warm_lean_fails_for_a_missing_lean_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "LEAN_DIR", tmp_path / "no-such-lean")
    t0 = time.monotonic()
    with pytest.raises(Exception):
        supervisor.warm_lean()
    assert time.monotonic() - t0 < 5


@pytest.mark.lean
def test_5_warm_lean_fails_for_a_broken_lean_folder(monkeypatch, tmp_path):
    (tmp_path / "lean").mkdir()
    monkeypatch.setattr(config, "LEAN_DIR", tmp_path / "lean")
    with pytest.raises(Exception):
        supervisor.warm_lean()


@pytest.mark.lean
def test_5_warm_lean_succeeds_on_the_real_lean():
    assert supervisor.warm_lean() > 0


# ================================================================ 6: a clean start for the demo


def test_6_reset_demo_empties_only_margins_files(tmp_path):
    import reset_demo

    d = tmp_path / "data"
    (d / "sessions").mkdir(parents=True)
    (d / "sessions" / "s-0123abcd.json").write_text("{}")
    (d / "sessions" / "s-0123abcd").mkdir()  # uploaded pages
    (d / "profiles.json").write_text("{}")
    (d / "runlog.jsonl").write_text("")
    (d / "keep.txt").write_text("not ours")
    removed = reset_demo.reset(d)
    assert sorted(p.name for p in removed) == ["profiles.json", "runlog.jsonl", "sessions"]
    assert [p.name for p in d.iterdir()] == ["keep.txt"]
    assert reset_demo.reset(d) == []  # already clean


@pytest.mark.parametrize("where", ["root", "home", "repo", "parent_of_repo", "foreign"])
def test_6_reset_demo_refuses_folders_that_are_not_margins(tmp_path, where):
    import reset_demo

    target = {"root": Path("/"), "home": Path.home(), "repo": config.REPO_DIR,
              "parent_of_repo": config.REPO_DIR.parent, "foreign": tmp_path}[where]
    if where == "foreign":  # someone else's folder that happens to have a sessions/ of its own
        (tmp_path / "thesis.tex").write_text("precious")
        (tmp_path / "sessions").mkdir()
        (tmp_path / "sessions" / "notes.txt").write_text("precious")
    with pytest.raises(reset_demo.Refused):
        reset_demo.reset(target)
    if where == "foreign":
        assert (tmp_path / "thesis.tex").exists() and (tmp_path / "sessions" / "notes.txt").exists()


def test_6_a_folder_with_nothing_of_ours_is_left_alone(tmp_path):
    import reset_demo

    (tmp_path / "thesis.tex").write_text("precious")
    assert reset_demo.reset(tmp_path) == [] and (tmp_path / "thesis.tex").exists()


def test_6_reset_demo_refuses_a_symlinked_entry(tmp_path):
    import reset_demo

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").write_text("x")
    d = tmp_path / "data"
    d.mkdir()
    (d / "sessions").symlink_to(outside)
    with pytest.raises(reset_demo.Refused):
        reset_demo.reset(d)
    assert (outside / "x").exists()


# ================================================================ 7, 8, 9


def test_7_golden_hit_is_said_once(client, sup, parts):
    def formalise(lines, context="", claim="", *, only_steps=None, previous=None, trace=None):
        trace.append({"event": "golden_hit"})
        return parts.formalise(lines, context, claim).model_copy(update={"source": "golden", "attempts": 0})

    sup.agents.formalise = formalise
    sid = checked(client, sup)
    e = next(x for x in store.load(sid).log if x["decision"] == "formalise")
    assert e["message"].count("golden hit") == 1


def test_8_the_ta_view_has_no_internal_marker(parts):
    sup = Supervisor(parts.agents(real_escalation=True), heartbeat=0.05)
    c = make_client(sup)
    sid = checked(c, sup)
    for _ in range(3):
        c.post(f"/sessions/{sid}/steps/5/hint")
    eid = c.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"][-1]["id"]
    c.post(f"/sessions/{sid}/escalations/{eid}/open")
    c.post(f"/sessions/{sid}/escalations/{eid}/send")

    def with_goal(proof, step):
        v = parts.ta_view(proof, step)
        return v.model_copy(update={"lean_message": "MARGIN:none\nunsolved goals\n⊢ T 1 ≤ 0"})

    sup.agents.ta_view = with_goal
    v = c.get(f"/ta/escalations/{eid}").json()["view"]
    assert v["lean_message"] == "unsolved goals\n⊢ T 1 ≤ 0"
    assert supervisor.strip_markers("MARGIN:none") is None and supervisor.strip_markers(None) is None


def test_9_model_hints_with_no_model_use_the_template_at_once(client, sup, monkeypatch):
    from margin import tutor

    monkeypatch.setattr(config, "HINTS_MODE", "model")
    sup.agents.make_hints = tutor.make_hints
    sid = checked(client, sup)
    sup.agents.model_up = lambda: False  # the model goes away after the check
    t0 = time.monotonic()
    assert client.post(f"/sessions/{sid}/steps/5/hint").status_code == 200
    assert time.monotonic() - t0 < 5 and store.load(sid).ladders[5].source == "template"
    e = next(x for x in store.load(sid).log if x["decision"] == "hint")
    assert "model not reachable" in e["why"]


def test_9_a_photo_with_no_model_goes_straight_to_typing(client, sup, parts):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    sup.agents.model_up = lambda: False
    sid = client.post("/sessions", files=[("images", ("p.png", buf.getvalue(), "image/png"))]).json()["session_id"]
    sup.wait(sid, 10)
    s = client.get(f"/sessions/{sid}").json()
    assert s["state"] == "awaiting_confirmation" and s["message"] == MSG["reader_unavailable"]
    assert "read_images" not in parts.names()


def test_9_the_model_probe_is_quick_and_cached(monkeypatch):
    monkeypatch.setattr(config, "MODEL_URL", "http://127.0.0.1:9")
    monkeypatch.setitem(supervisor._probe, "at", 0.0)
    t0 = time.monotonic()
    assert supervisor.model_reachable() is False and supervisor.model_reachable() is False
    assert time.monotonic() - t0 < supervisor.MODEL_PROBE_SECONDS + 1
    monkeypatch.setattr(config, "MODEL_URL", "")
    monkeypatch.setitem(supervisor._probe, "at", 0.0)
    assert supervisor.model_reachable() is False


# ================================================================ the corrected proof, end to end (needs its golden)

FIXED = REAL_FIXTURES / "proofs" / "demo_q1iii_fixed.json"


@pytest.mark.lean
@pytest.mark.skipif(not FIXED.exists(), reason="fixtures/proofs/demo_q1iii_fixed.json is not written yet")
def test_the_corrected_proof_comes_out_clean(monkeypatch):
    from margin.supervisor import Agents

    import main

    monkeypatch.setattr(config, "GOLDEN", True)
    monkeypatch.setattr(config, "FIXTURES_DIR", REAL_FIXTURES)
    fixed = json.loads((REAL_FIXTURES / "transcriptions" / "demo_q1iii_fixed.json").read_text(encoding="utf-8"))
    agents = Agents.real()
    agents.model_up = lambda: True
    sup = Supervisor(agents, heartbeat=0.5)
    c = TestClient(main.create_app(supervisor=sup, recover=False))
    sid = c.post("/sessions", json={"lines": fixed["lines"], "context": fixed["context"],
                                    "claim": fixed["claim"]}).json()["session_id"]
    c.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in fixed["lines"]]})
    sup.wait(sid, 600)
    s = c.get(f"/sessions/{sid}").json()
    assert s["state"] == "done"
    want = {e["step"]: e["status"] for e in fixed["expected"]}
    assert {x["step"]: x["status"] for x in s["result"]["steps"]} == want
    assert s["result"]["proved_under"] == [] and s["escalations"] == []
