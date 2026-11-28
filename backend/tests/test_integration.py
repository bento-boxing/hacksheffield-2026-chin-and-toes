"""Part 6 with the real agents: what the integration run found, fixed in the supervisor and the API."""

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from margin import config, lean_agent, store, tutor
from margin.schemas import HintLadder, ProofSpec
from margin.supervisor import (CHECK_RESERVE_SECONDS, REFORMALISE_MIN_SECONDS, Observation, Supervisor, hintable,
                               plan)
from tests.conftest import make_client, make_supervisor
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

REAL_FIXTURES = config.FIXTURES_DIR
CONFIRM = {"lines": [{"text": t} for t in LINES]}


def checked(c, sup):
    sid = c.post("/sessions", json={"lines": LINES, "context": CONTEXT, "claim": CLAIM}).json()["session_id"]
    assert c.post(f"/sessions/{sid}/lines", json=CONFIRM).status_code == 202
    sup.wait(sid, 30)
    return sid


# ---------------------------------------------------------------- hints: which lines, ordering, trace


def test_a_verified_line_resting_on_a_problem_line_gets_hints(client, sup):
    sid = checked(client, sup)
    s = client.get(f"/sessions/{sid}").json()
    assert s["result"]["steps"][5]["status"] == "verified" and s["result"]["steps"][5]["depends_on"] == [5]
    r = client.post(f"/sessions/{sid}/steps/6/hint")
    assert r.status_code == 200 and len(r.json()["result"]["steps"][5]["hints"]) == 1
    assert client.post(f"/sessions/{sid}/steps/7/hint").status_code == 409  # plainly verified: none


def test_the_real_tutor_writes_hints_for_a_resting_line(client, sup, monkeypatch):
    monkeypatch.setattr(config, "HINTS_MODE", "template")
    sup.agents.make_hints = tutor.make_hints
    sid = checked(client, sup)
    for n in (5, 6):
        r = client.post(f"/sessions/{sid}/steps/{n}/hint")
        assert r.status_code == 200, (n, r.text)
    assert store.load(sid).ladders[6].source == "template"


def test_the_tutors_no_hints_rule_is_a_409_not_a_fallback(client, sup):
    def refuse(step, proof, profile=None, **kw):
        raise ValueError("no hints for a step with status 'verified'")

    sup.agents.make_hints = refuse
    sid = checked(client, sup)
    r = client.post(f"/sessions/{sid}/steps/5/hint")
    assert r.status_code == 409 and r.json()["detail"] == "There are no hints for this line."
    assert store.load(sid).ladders == {} and client.get("/students/local/patterns").json()["ladders_started"] == 0


def test_hints_come_after_memory_and_before_ladders_started_with_the_trace_in_the_log(client, sup, data_dir):
    seen = {}

    def make_hints(step, proof, profile=None, *, profile_includes_this_step=True, trace=None):
        seen.update(counts=dict(profile.mistake_counts), ladders=profile.ladders_started,
                    included=profile_includes_this_step, mistake=step.detail.mistake_type)
        trace.append({"attempt": 1, "hints": ["write n ≥ 3 as the new base case", "b", "c"],
                      "problems": ["fix: hint 1 tells the student what to write (\"write n ≥ 3\")",
                                   "new_maths: hint 1 states \"n ≥ 3\", which is not in the proof"]})
        trace.append({"attempt": 2, "hints": ["x", "y", "z?"], "problems": []})
        return HintLadder(hints=["x", "y", "z?"], source="model", critic_rejections=1)

    sup.agents.make_hints = make_hints
    sid = checked(client, sup)
    assert client.post(f"/sessions/{sid}/steps/5/hint").status_code == 200
    assert seen == {"counts": {"hypothesis_out_of_range": 1}, "ladders": 0, "included": True,
                    "mistake": "hypothesis_out_of_range"}
    assert client.get("/students/local/patterns").json()["ladders_started"] == 1
    api = client.get(f"/sessions/{sid}/log").json()
    e = next(x for x in api["entries"] if x["decision"] == "hint")
    assert e["critic_rejections"] == 1 and "attempt 1: fix, new_maths" in e["message"]
    assert "write n ≥ 3" not in json.dumps(api)  # a rejected hint may hold the fix: never on screen
    assert "write n ≥ 3" in (data_dir / "runlog.jsonl").read_text()  # the full trace is kept for us


# ---------------------------------------------------------------- formalise: golden hit and trace


def test_a_golden_hit_inside_the_lean_agent_is_clear_in_the_log(client, sup, parts):
    def formalise(lines, context="", claim="", *, only_steps=None, previous=None, trace=None):
        spec = parts.formalise(lines, context, claim, only_steps=only_steps, previous=previous)
        trace.append({"event": "golden_hit"})
        return spec.model_copy(update={"source": "golden", "attempts": 0})

    sup.agents.formalise = formalise
    sid = checked(client, sup)
    e = next(x for x in client.get(f"/sessions/{sid}/log").json()["entries"] if x["decision"] == "formalise")
    assert e["source"] == "golden" and e["message"].startswith("golden hit: ") and e["retries"] == 0


def test_the_real_lean_agent_golden_store_through_the_supervisor(client, sup, monkeypatch):
    monkeypatch.setattr(config, "GOLDEN", True)
    monkeypatch.setattr(config, "FIXTURES_DIR", REAL_FIXTURES)
    sup.agents.formalise = lean_agent.formalise
    sid = checked(client, sup)
    s = store.load(sid)
    assert s.spec.source == "golden" and s.state == "done"
    e = next(x for x in s.log if x["decision"] == "formalise")
    assert e["message"].startswith("golden hit") and e["model_calls"] == 0


def test_the_lean_agents_trace_gives_lean_runs_and_a_summary(client, sup, parts):
    def formalise(lines, context="", claim="", *, only_steps=None, previous=None, trace=None):
        trace += [{"event": "model_call", "seconds": 150.0}, {"event": "lean_run", "seconds": 4.0},
                  {"event": "compile_errors", "errors": {"3": "unknown identifier 'secret_lean_name'"}},
                  {"event": "model_call", "seconds": 40.0}, {"event": "lean_run", "seconds": 4.0}]
        return parts.formalise(lines, context, claim, only_steps=only_steps, previous=previous)

    sup.agents.formalise = formalise
    sid = checked(client, sup)
    e = next(x for x in client.get(f"/sessions/{sid}/log").json()["entries"] if x["decision"] == "formalise")
    assert e["lean_runs"] == 2 and "2 model call(s)" in e["message"] and "repair needed" in e["message"]
    assert "secret_lean_name" not in json.dumps(client.get(f"/sessions/{sid}/log").json())


# ---------------------------------------------------------------- a slow hint does not block, and shows progress


def test_a_slow_model_hint_shows_progress_and_blocks_nothing_else(client, sup, parts):
    sid = checked(client, sup)
    other = checked(client, sup)
    gate = parts.gate("make_hints")
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", client.post(f"/sessions/{sid}/steps/5/hint")))
    t.start()
    try:
        assert parts.entered["make_hints"].wait(10)
        t0 = time.monotonic()
        assert client.get(f"/sessions/{other}").status_code == 200  # another session
        assert client.get(f"/sessions/{sid}").status_code == 200  # this session
        assert client.post(f"/sessions/{sid}/steps/1/dispute", json={"message": "x"}).status_code == 200
        assert client.get(f"/sessions/{sid}/log").status_code == 200
        assert time.monotonic() - t0 < 5
        prog = None
        for _ in range(250):
            prog = client.get(f"/sessions/{sid}").json()["progress"]
            if prog and prog["agent"] == "tutor":
                break
            time.sleep(0.02)
        assert prog and prog["agent"] == "tutor" and prog["message"] == "Writing hints for this line..."
        frames = []

        def read():
            with client.stream("GET", f"/sessions/{sid}/events") as r:
                for line in r.iter_lines():
                    if line.startswith("data: "):
                        frames.append(json.loads(line[6:]))

        reader = threading.Thread(target=read)
        reader.start()
        time.sleep(0.3)
        gate.set()
        reader.join(10)
        t.join(10)
    finally:
        gate.set()
    assert box["r"].status_code == 200
    assert [(f["agent"], f["phase"]) for f in frames][0] == ("tutor", "start")
    assert frames[-1]["phase"] == "finished" and [f["phase"] for f in frames].count("finished") == 1
    assert client.get(f"/sessions/{sid}").json()["progress"] is None


# ---------------------------------------------------------------- the time budget fits a real formalise


def obs(**kw) -> Observation:
    base = dict(state="formalising", confirmed=True, lines=8, flagged=0, has_spec=True, spec_source="model",
                untranslated=[7], binders_bad=False, reformalised=False, formalise_failed=False, golden_tried=False,
                check_failures=0, has_result=False, remembered=False, offers_checked=False, actions_used=1,
                actions_max=12, seconds_used=0.0, seconds_max=600.0)
    base.update(kw)
    return Observation(**base)


def test_a_real_formalise_and_one_repair_fit_the_budget():
    s = store.Session(id="s-x", state="formalising", budget=store.Budget(seconds_max=600))
    # a live formalise is 2.5 to 3 minutes plus up to two repair calls; the check keeps its own reserve
    assert Supervisor._formalise_timeout(s, 600) == 600 - CHECK_RESERVE_SECONDS >= 180 + 120 + 60
    assert plan(obs(seconds_used=200)).name == "reformalise"  # after a 200 s formalise there is time to retry
    left = REFORMALISE_MIN_SECONDS + CHECK_RESERVE_SECONDS - 1
    assert plan(obs(seconds_used=600 - left)).name == "check"  # not enough left to retry and still check


def test_hintable_matches_the_tutors_rule():
    from margin.schemas import StepResult

    def st(status, dep=()):
        return StepResult(step=1, student_line="x", readback="x", status=status, reason="r", depends_on=list(dep))

    for status in ("false", "missing_condition", "not_justified"):
        assert hintable(st(status))
    assert hintable(st("verified", [2])) and not hintable(st("verified"))
    for status in ("assumption", "note", "unreadable", "translation_failed"):
        assert not hintable(st(status))
        with pytest.raises(ValueError):
            tutor.make_hints(st(status), tutor_proof(), mode="template")


def tutor_proof():
    from margin.schemas import CheckResult, StepResult

    return CheckResult(steps=[StepResult(step=1, student_line="x", readback="x", status="verified", reason="r")])


# ---------------------------------------------------------------- Lean warm-up at server start, in /health


def test_lean_is_warmed_up_at_server_start_and_health_says_so(parts):
    import main

    go = threading.Event()

    def warm_up():
        go.wait(10)
        return 3.4

    agents = parts.agents()
    agents.warm_up = warm_up
    sup = Supervisor(agents, heartbeat=0.05)
    with TestClient(main.create_app(supervisor=sup, recover=False)) as c:  # `with` runs the lifespan (startup)
        assert c.get("/health").json()["lean_warm"] is False  # warming, in the background: start-up is not held
        go.set()
        for _ in range(250):
            h = c.get("/health").json()
            if h["lean_warm"]:
                break
            time.sleep(0.02)
        assert h["lean_warm"] is True and h["lean"] == "ready" and h["warm_up_seconds"] >= 0


def test_no_warm_up_on_a_bare_app(client):
    assert client.get("/health").json()["lean_warm"] is None  # fakes have no warm_up and no lifespan ran
