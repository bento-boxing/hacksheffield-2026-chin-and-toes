"""Several runs at once (the demo: a live formalise going while stored proofs are checked), and a golden run that
never waits on the model."""

import json
import threading
import time

import pytest

from margin import config, escalation, lean_agent, llm, locks, store, tutor
from margin.supervisor import MAX_RUNS, Supervisor, golden_lookup
from tests.conftest import make_client
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

REAL_FIXTURES = config.FIXTURES_DIR
SLOW = "Slow proof: this line makes the fake formalise wait."
QUEUED = "Another proof is being checked: yours is next."


def lines_with(first: str) -> list[str]:
    return [first] + LINES[1:]


def typed(c, lines=LINES) -> str:
    r = c.post("/sessions", json={"lines": lines, "context": CONTEXT, "claim": CLAIM})
    assert r.status_code == 201
    return r.json()["session_id"]


def confirm(c, sid, lines=LINES) -> None:
    assert c.post(f"/sessions/{sid}/lines", json={"lines": [{"text": t} for t in lines]}).status_code == 202


class Held:
    """A fake formalise that holds the sessions whose first line is SLOW until released, notifying one model call
    before and one after the wait (so per-run counting can be checked across overlapping runs)."""

    def __init__(self, parts: FakeParts):
        self.parts = parts
        self.release = threading.Event()
        self.entered = threading.Semaphore(0)

    def __call__(self, lines, context="", claim="", *, only_steps=None, previous=None):
        slow = lines[0].text == SLOW
        llm._notify("lean", "fake", llm.LLMReply(text="{}", seconds=0.0, prompt_tokens=10, output_tokens=5))
        if slow:
            self.entered.release()
            assert self.release.wait(30)
            llm._notify("lean", "fake", llm.LLMReply(text="{}", seconds=0.0, prompt_tokens=10, output_tokens=5))
        return self.parts.formalise(lines, context, claim, only_steps=only_steps, previous=previous)


def entry(sid, decision):
    return next(e for e in store.load(sid).log if e["decision"] == decision)


def test_the_default_is_two_runs_at_once():
    assert MAX_RUNS == 2 and Supervisor(FakeParts().agents()).max_runs == 2


def test_a_stored_proof_finishes_while_a_live_one_is_formalising(parts):
    held = Held(parts)
    agents = parts.agents()
    agents.formalise = held
    sup = Supervisor(agents, heartbeat=0.05, max_runs=2)
    c = make_client(sup)
    live, stored = typed(c, lines_with(SLOW)), typed(c)
    confirm(c, live, lines_with(SLOW))
    assert held.entered.acquire(timeout=10)  # the live session is inside its formalise
    t0 = time.monotonic()
    confirm(c, stored)
    sup.wait(stored, 10)
    assert store.load(stored).state == "done" and time.monotonic() - t0 < 5
    assert store.load(live).state == "formalising"  # still going
    s = c.get(f"/sessions/{live}").json()
    assert s["progress"]["agent"] == "lean"
    # the stored session never said it was queued
    assert QUEUED not in [e["message"] for e in sup.events.since(stored, 0)]
    held.release.set()
    sup.wait(live, 10)
    assert store.load(live).state == "done"
    # each run counted only its own model calls
    assert entry(live, "formalise")["model_calls"] == 2 and entry(stored, "formalise")["model_calls"] == 1
    # each run's budget clock is its own
    assert entry(live, "formalise")["seconds"] > entry(stored, "formalise")["seconds"]


def test_two_runs_really_overlap():
    parts = FakeParts()
    barrier = threading.Barrier(2, timeout=10)  # passes only if two formalise calls are inside at the same time

    def formalise(lines, context="", claim="", **kw):
        barrier.wait()
        kw.pop("trace", None)  # the fake takes no trace
        return parts.formalise(lines, context, claim, **kw)

    agents = parts.agents()
    agents.formalise = formalise
    sup = Supervisor(agents, heartbeat=0.05, max_runs=2)
    c = make_client(sup)
    a, b = typed(c), typed(c)
    confirm(c, a)
    confirm(c, b)
    sup.wait(a, 20)
    sup.wait(b, 20)
    assert store.load(a).state == store.load(b).state == "done"


def test_a_third_run_queues_with_the_message_and_then_runs(parts):
    held = Held(parts)
    agents = parts.agents()
    agents.formalise = held
    sup = Supervisor(agents, heartbeat=0.05, max_runs=2)
    c = make_client(sup)
    a, b, third = typed(c, lines_with(SLOW)), typed(c, lines_with(SLOW)), typed(c)
    confirm(c, a, lines_with(SLOW))
    confirm(c, b, lines_with(SLOW))
    assert held.entered.acquire(timeout=10) and held.entered.acquire(timeout=10)  # both workers busy
    confirm(c, third)
    s = c.get(f"/sessions/{third}").json()
    assert s["state"] == "formalising" and s["progress"]["message"] == QUEUED
    assert s["budget"]["seconds_used"] == 0  # its clock starts when its run starts
    time.sleep(0.3)
    assert store.load(third).state == "formalising" and "formalise" not in [e["decision"] for e in
                                                                             store.load(third).log]
    held.release.set()
    for sid in (a, b, third):
        sup.wait(sid, 20)
        assert store.load(sid).state == "done"


def test_event_streams_of_overlapping_runs_do_not_mix(parts):
    held = Held(parts)
    agents = parts.agents()
    agents.formalise = held
    sup = Supervisor(agents, heartbeat=0.05, max_runs=2)
    c = make_client(sup)
    live, stored = typed(c, lines_with(SLOW)), typed(c)
    confirm(c, live, lines_with(SLOW))
    assert held.entered.acquire(timeout=10)
    frames = {live: [], stored: []}

    def read(sid):
        with c.stream("GET", f"/sessions/{sid}/events") as r:
            for line in r.iter_lines():
                if line.startswith("data: "):
                    frames[sid].append(json.loads(line[6:]))

    t_live = threading.Thread(target=read, args=(live,))
    t_live.start()
    confirm(c, stored)
    read(stored)  # runs to its own finished while the live one is still formalising
    assert frames[stored][-1]["phase"] == "finished" and frames[stored][-1]["state"] == "done"
    assert t_live.is_alive()  # the live stream did not end with the stored run's finished
    held.release.set()
    t_live.join(10)
    for sid, fs in frames.items():
        assert [f["phase"] for f in fs].count("finished") == 1 and fs[-1]["phase"] == "finished"
        assert {f["seq"] for f in fs} == {e["seq"] for e in fs}  # (sanity)
    # each stream has only its own run's events: one formalise and one check each
    for fs in frames.values():
        starts = [f["agent"] for f in fs if f["phase"] == "start"]
        assert starts.count("lean") == 1 and starts.count("checker") == 1
    assert frames[live][0]["state"] == "formalising"


def test_restart_recovery_runs_two_interrupted_sessions_at_once():
    parts = FakeParts()
    barrier = threading.Barrier(2, timeout=10)

    def formalise(lines, context="", claim="", **kw):
        barrier.wait()  # both recovered runs must be in formalise together
        kw.pop("trace", None)  # the fake takes no trace
        return parts.formalise(lines, context, claim, **kw)

    first = Supervisor(parts.agents(), heartbeat=0.05)
    sids = [first.create_session(lines=LINES).id for _ in range(2)]
    for sid in sids:
        def interrupted(x):
            x.confirmed, x.state, x.run = True, "formalising", 1
        store.mutate(sid, interrupted)
    agents = parts.agents()
    agents.formalise = formalise
    second = Supervisor(agents, heartbeat=0.05, max_runs=2)
    assert sorted(second.recover()) == sorted(sids)
    for sid in sids:
        second.wait(sid, 20)
        assert store.load(sid).state == "done"


# ---------------------------------------------------------------- a golden run never waits on the model


@pytest.fixture
def no_model(monkeypatch, tmp_path):
    """Any model call or reachability check fails the test, and the model lock is held by "the live session"."""

    def boom(*a, **k):
        raise AssertionError("a golden run called the model")

    monkeypatch.setattr(llm, "chat", boom)
    monkeypatch.setattr(config, "LOCK_DIR", tmp_path / "locks")
    held = threading.Event()
    done = threading.Event()

    def hold():
        with locks.slot("model"):
            held.set()
            done.wait(60)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert held.wait(5)
    yield boom
    done.set()
    t.join(5)


def test_a_golden_run_never_touches_the_model(parts, monkeypatch, no_model):
    monkeypatch.setattr(config, "GOLDEN", True)
    monkeypatch.setattr(config, "HINTS_MODE", "template")
    monkeypatch.setattr(config, "FIXTURES_DIR", REAL_FIXTURES)
    agents = parts.agents()
    agents.formalise = lean_agent.formalise  # the real Lean agent: answers from the golden store
    agents.golden = golden_lookup  # the supervisor's own lookup, as in Agents.real()
    agents.make_hints, agents.classify_mistake = tutor.make_hints, tutor.classify_mistake
    for name in ("should_escalate", "draft_email", "handoff", "ta_view", "apply_override"):
        setattr(agents, name, getattr(escalation, name))
    agents.model_up = no_model  # not even the reachability check
    sup = Supervisor(agents, heartbeat=0.05)
    c = make_client(sup)
    t0 = time.monotonic()
    sid = typed(c)
    confirm(c, sid)
    sup.wait(sid, 20)
    s = store.load(sid)
    assert s.state == "done" and s.spec.source == "golden"
    for _ in range(3):
        assert c.post(f"/sessions/{sid}/steps/5/hint").status_code == 200
    eid = c.post(f"/sessions/{sid}/steps/5/stuck").json()["escalations"][-1]["id"]
    assert c.post(f"/sessions/{sid}/escalations/{eid}/open").status_code == 200
    assert c.post(f"/sessions/{sid}/escalations/{eid}/send").status_code == 200
    assert time.monotonic() - t0 < 15  # nothing waited for the model lock held by "the live session"
    assert all(e["model_calls"] == 0 for e in store.load(sid).log)


# ---------------------------------------------------------------- found by the demo measurement


def test_a_clean_proof_offers_nothing_without_an_error(client, sup):
    sid = typed(client)
    confirm(client, sid)
    sup.wait(sid, 10)
    e = entry(sid, "offer_escalation")
    assert e["outcome"] == "ok" and e["message"] == "no offers needed"


def test_lines_phrase():
    from margin.supervisor import _lines_phrase

    assert _lines_phrase([]) == "" and _lines_phrase([5]) == "line 5"
    assert _lines_phrase([3, 4, 7]) == "lines 3, 4 and 7"
