"""The frontend builds only from frontend/mocks/. Every mock must have the shape of the real response.

The mocks themselves are written by `backend/tools/make_mocks.py` from a real run (real agents, golden demo proof,
template hints). Here the demo story is driven through the app again with the real parts wherever they are fast:
the Lean agent from the golden store, the tutor's templates, the real escalation module. The photo reader stays a
fake (the real one takes about 45 s per page). The checker is a fake in the fast test and the real one (Lean, about
20 s per check) in the `lean` test. Each response is compared with its mock recursively: the same keys at every
level, and the same JSON types (int and float are both "number"; null is allowed on either side, since nullable
fields are null in one state and set in another).
"""

import io
import json
import threading
from pathlib import Path

import pytest
from PIL import Image

from margin import checker, config, lean_agent, tutor
from margin.supervisor import Supervisor
from tests.conftest import make_client
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

MOCKS = Path(__file__).resolve().parents[2] / "frontend" / "mocks"
FIXED_PROOF = config.FIXTURES_DIR / "transcriptions" / "demo_q1iii_fixed.json"
FIXED_GOLDEN = config.FIXTURES_DIR / "proofs" / "demo_q1iii_fixed.json"
REAL_FIXTURES = config.FIXTURES_DIR  # captured at import, before the autouse fixture points it at a temp dir

# Objects whose keys are data (mistake types, agent names), not field names: compare the values only.
MAPS = (".mistake_counts", ".totals")


def jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    return type(v).__name__


def diff(mock, real, path="$") -> list[str]:
    out: list[str] = []
    tm, tr = jtype(mock), jtype(real)
    if "null" in (tm, tr):
        return out
    if tm != tr:
        return [f"{path}: mock {tm}, real {tr}"]
    if isinstance(mock, dict) and path.endswith(MAPS):
        if mock and real:
            first = next(iter(real.values()))
            for k, v in mock.items():
                out += diff(v, real.get(k, first), f"{path}.{k}")
    elif isinstance(mock, dict):
        for k in sorted(set(mock) - set(real)):
            out.append(f"{path}.{k}: in the mock, not in the real response")
        for k in sorted(set(real) - set(mock)):
            out.append(f"{path}.{k}: in the real response, not in the mock")
        for k in sorted(set(mock) & set(real)):
            out += diff(mock[k], real[k], f"{path}.{k}")
    elif isinstance(mock, list) and mock and real:
        for i, m in enumerate(mock):
            out += diff(m, real[min(i, len(real) - 1)], f"{path}[{i}]")
    return out


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    return buf.getvalue()


def until(cond, n=1500):
    import time

    for _ in range(n):
        if cond():
            return True
        time.sleep(0.02)
    return False


def held(fn):
    """`fn`, held at its start until the returned `go` is set; `entered` is set when it is called."""
    entered, go = threading.Event(), threading.Event()

    def wrapper(*a, **k):
        entered.set()
        go.wait(60)
        return fn(*a, **k)

    return wrapper, entered, go


def run_story(tmp: Path, real_checker: bool) -> dict:
    """The demo story, as tools/make_mocks.py runs it. Returns {mock file name: real response}."""
    saved = (config.DATA_DIR, config.FIXTURES_DIR, config.GOLDEN, config.HINTS_MODE)
    config.DATA_DIR, config.FIXTURES_DIR, config.GOLDEN, config.HINTS_MODE = tmp, REAL_FIXTURES, True, "template"
    try:
        parts = FakeParts()
        agents = parts.agents(real_escalation=True)
        agents.make_hints, agents.classify_mistake = tutor.make_hints, tutor.classify_mistake
        agents.practice_questions = tutor.practice_questions
        if real_checker:
            agents.check_proof, agents.validate_spec = checker.check_proof, checker.validate_spec
            agents.reason_for = checker.reason_for
        agents.formalise, f_in, f_go = held(lean_agent.formalise)
        agents.check_proof, c_in, c_go = held(agents.check_proof)
        sup = Supervisor(agents, heartbeat=0.05)
        c = make_client(sup)
        got: dict[str, object] = {}

        gate = parts.gate("read_images")
        r = c.post("/sessions", files=[("images", ("p1.png", png(), "image/png"))],
                   data={"context": CONTEXT, "claim": CLAIM})
        got["post_sessions_photo.json"] = r.json()
        sid = r.json()["session_id"]
        assert parts.entered["read_images"].wait(10)
        assert until(lambda: (c.get(f"/sessions/{sid}").json()["progress"] or {}).get("agent") == "vision")
        got["get_session_reading.json"] = c.get(f"/sessions/{sid}").json()
        gate.set()
        sup.wait(sid, 20)
        got["get_session_awaiting_confirmation.json"] = c.get(f"/sessions/{sid}").json()

        got["post_lines.json"] = c.post(f"/sessions/{sid}/lines",
                                        json={"lines": [{"text": t} for t in LINES]}).json()
        assert f_in.wait(10)
        f_go.set()
        assert c_in.wait(30)
        assert until(lambda: (c.get(f"/sessions/{sid}").json()["progress"] or {}).get("agent") == "checker")
        got["get_session_checking.json"] = c.get(f"/sessions/{sid}").json()
        c_go.set()
        sup.wait(sid, 300)
        got["get_session_done.json"] = c.get(f"/sessions/{sid}").json()
        got["events"] = sup.events.since(sid, 0)  # the check run, before any student action adds events

        for k in (1, 2, 3):
            got[f"post_hint_{k}.json"] = c.post(f"/sessions/{sid}/steps/5/hint").json()
        got["post_stuck.json"] = s = c.post(f"/sessions/{sid}/steps/5/stuck").json()
        eid = s["escalations"][0]["id"]
        got["post_escalation_open.json"] = e = c.post(f"/sessions/{sid}/escalations/{eid}/open").json()
        got["put_escalation.json"] = c.put(f"/sessions/{sid}/escalations/{eid}",
                                           json={"body": e["draft"]["body"] + "\nSam", "to": "ta@uni.ac.uk"}).json()
        got["post_escalation_send.json"] = c.post(f"/sessions/{sid}/escalations/{eid}/send").json()
        got["get_ta_escalations.json"] = c.get("/ta/escalations").json()
        got["get_ta_escalation.json"] = c.get(f"/ta/escalations/{eid}").json()
        got["post_ta_override.json"] = c.post(f"/ta/escalations/{eid}/override", json={"note": "Fine."}).json()
        got["get_session_resumed.json"] = c.get(f"/sessions/{sid}").json()
        got["get_session_log.json"] = c.get(f"/sessions/{sid}/log").json()

        agents.check_proof = parts.check_proof if not real_checker else checker.check_proof  # no more holding
        got["../week3_proof.json"] = chk = c.post("/check", json={"lines": LINES, "context": CONTEXT,
                                                                 "claim": CLAIM}).json()
        got["post_dispute.json"] = c.post(f"/sessions/{chk['session_id']}/steps/5/dispute",
                                          json={"message": "I checked T(3)."}).json()
        for _ in range(3):
            c.post(f"/sessions/{chk['session_id']}/steps/6/hint")
        got["post_stuck_resting.json"] = c.post(f"/sessions/{chk['session_id']}/steps/6/stuck").json()
        deid = got["post_dispute.json"]["escalations"][-1]["id"]
        c.post(f"/sessions/{chk['session_id']}/escalations/{deid}/open")
        c.post(f"/sessions/{chk['session_id']}/escalations/{deid}/send")
        got["post_ta_deny.json"] = c.post(f"/ta/escalations/{deid}/deny",
                                          json={"note": "Line 5 uses the hypothesis at k = 1 when n = 2.",
                                                "hint": "What is k when n = 2?"}).json()
        got["get_session_denied.json"] = c.get(f"/sessions/{chk['session_id']}").json()
        if FIXED_GOLDEN.exists() and real_checker:
            fx = json.loads(FIXED_PROOF.read_text(encoding="utf-8"))
            agents.check_proof = checker.check_proof
            fsid = c.post("/sessions", json={"lines": fx["lines"], "context": fx["context"],
                                             "claim": fx["claim"]}).json()["session_id"]
            c.post(f"/sessions/{fsid}/lines", json={"lines": [{"text": x} for x in fx["lines"]]})
            sup.wait(fsid, 600)
            got["get_session_fixed.json"] = c.get(f"/sessions/{fsid}").json()
        got["get_student_patterns.json"] = c.get("/students/local/patterns").json()

        # no model, and a line one character off the golden store
        agents.model_up = lambda: False
        typo = list(LINES)
        typo[4] = typo[4].rstrip(".")
        nm = c.post("/sessions", json={"lines": typo, "context": CONTEXT, "claim": CLAIM}).json()["session_id"]
        c.post(f"/sessions/{nm}/lines", json={"lines": [{"text": x} for x in typo]})
        sup.wait(nm, 60)
        got["get_session_no_model.json"] = c.get(f"/sessions/{nm}").json()
        agents.model_up = lambda: True

        parts.check_failures_left = 2
        agents.check_proof = parts.check_proof
        bad = c.post("/sessions", json={"lines": LINES}).json()["session_id"]
        c.post(f"/sessions/{bad}/lines", json={"lines": [{"text": t} for t in LINES]})
        sup.wait(bad, 60)
        got["get_session_failed.json"] = c.get(f"/sessions/{bad}").json()
        return got
    finally:
        config.DATA_DIR, config.FIXTURES_DIR, config.GOLDEN, config.HINTS_MODE = saved


@pytest.fixture(scope="module")
def story(tmp_path_factory):
    return run_story(tmp_path_factory.mktemp("mockstory"), real_checker=False)


@pytest.fixture(scope="module")
def story_lean(tmp_path_factory):
    return run_story(tmp_path_factory.mktemp("mockstory-lean"), real_checker=True)


def mock_files():
    return sorted(p.name for p in (MOCKS / "api").glob("*.json")) + ["../week3_proof.json"]


def load(name: str):
    return json.loads((MOCKS / "api" / name).read_text(encoding="utf-8"))


LEAN_ONLY = {"get_session_fixed.json"}  # needs the real checker on the corrected proof


@pytest.mark.parametrize("name", [m for m in mock_files() if m not in LEAN_ONLY])
def test_mock_has_the_shape_of_the_real_response(story, name):
    assert name in story, f"{name} is not produced by the story: add it to run_story"
    problems = diff(load(name), story[name])
    assert not problems, "\n".join(problems)


@pytest.mark.lean
@pytest.mark.parametrize("name", mock_files())
def test_mock_has_the_shape_of_the_real_response_with_the_real_checker(story_lean, name):
    assert name in story_lean, f"{name} is not produced by the story: add it to run_story"
    problems = diff(load(name), story_lean[name])
    assert not problems, "\n".join(problems)


@pytest.mark.lean
def test_the_mocks_hold_what_the_real_checker_and_tutor_return(story_lean):
    """Not only the shape: the result, reasons, counterexample and hints are the real ones."""
    for name in ("get_session_done.json", "post_hint_3.json", "get_session_resumed.json"):
        mock, real = load(name)["result"], story_lean[name]["result"]
        for m, r in zip(mock["steps"], real["steps"]):
            for k in ("step", "student_line", "readback", "status", "reason", "counterexample", "passes_with",
                      "depends_on"):
                assert m[k] == r[k] or k == "reason" and m[k].startswith("Accepted by your TA"), (name, m["step"], k)
        assert mock["proved_under"] == real["proved_under"] and mock["reaches_claim"] == real["reaches_claim"]
    assert load("post_hint_3.json")["result"]["steps"][4]["hints"] == \
        story_lean["post_hint_3.json"]["result"]["steps"][4]["hints"]


def test_every_mock_is_covered():
    expected = 26 + (1 if FIXED_GOLDEN.exists() else 0)  # 25 (or 26) in mocks/api plus week3_proof.json
    assert len(mock_files()) == expected
    assert ("get_session_fixed.json" in mock_files()) == FIXED_GOLDEN.exists()


def test_the_deny_mocks_hold_the_ta_answer():
    d = load("post_ta_deny.json")["escalation"]
    assert d["status"] == "denied" and d["ta_note"] and d["ta_hint"] == "What is k when n = 2?"
    s = load("get_session_denied.json")
    e = next(x for x in s["escalations"] if x["id"] == d["id"])
    assert e["status"] == "denied" and e["ta_note"] == d["ta_note"] and e["ta_hint"] == d["ta_hint"]
    assert s["result"]["steps"][4]["status"] == "missing_condition"  # the verdict stands
    for name in mock_files():  # ta_hint is on every escalation, null unless denied with a hint
        data = json.loads((MOCKS / "api" / name).read_text(encoding="utf-8"))
        for x in (data.get("escalations") or []) + ([data["escalation"]] if "escalation" in data else []):
            if "draft" in x:  # a full escalation (the TA inbox items are a summary and carry no ta_hint)
                assert "ta_hint" in x and (x["ta_hint"] is None or x["status"] == "denied"), name


def test_the_no_model_mock_says_what_happened():
    s = load("get_session_no_model.json")
    assert s["state"] == "failed" and s["result"] is None and s["escalations"] == []
    assert "not available" in s["message"]


def test_the_resting_line_mock_points_to_line_5():
    s = load("post_stuck_resting.json")
    assert "rests on line 5" in s["notice"] and s["escalations"][-1]["step"] != 6


@pytest.mark.skipif(not FIXED_GOLDEN.exists(), reason="fixtures/proofs/demo_q1iii_fixed.json is not written yet")
def test_the_fixed_proof_mock_is_clean():
    s = load("get_session_fixed.json")
    assert all(x["status"] in ("verified", "assumption", "note") for x in s["result"]["steps"])
    assert s["result"]["proved_under"] == [] and len(s["result"]["steps"]) == 9


def test_story_states_match_the_mock_states(story):
    for name in ("get_session_reading.json", "get_session_awaiting_confirmation.json", "post_lines.json",
                 "get_session_checking.json", "get_session_done.json", "get_session_failed.json",
                 "post_sessions_photo.json"):
        assert load(name)["state"] == story[name]["state"], name


def test_the_mocks_hold_the_real_tutor_hints(story):
    """The template hints do not depend on the checker's wording beyond what the fake reproduces: compare them."""
    assert load("post_hint_3.json")["result"]["steps"][4]["hints"] == \
        story["post_hint_3.json"]["result"]["steps"][4]["hints"]


def test_events_example_matches_real_events(story):
    text = (MOCKS / "api" / "events_example.txt").read_text(encoding="utf-8")
    ids = [int(x[4:]) for x in text.splitlines() if x.startswith("id: ")]
    mock = [json.loads(x[6:]) for x in text.splitlines() if x.startswith("data: ")]
    assert mock and ids == [e["seq"] for e in mock] == sorted(ids)
    for e in mock:
        assert not diff(e, story["events"][0])
    assert mock[-1]["phase"] == "finished" and [e["phase"] for e in mock].count("finished") == 1
    # the same events, in the order the code emits them (heartbeats depend on timing, so they are left out)
    real_order = [(e["state"], e["agent"], e["phase"], e["message"]) for e in story["events"]
                  if e["phase"] != "heartbeat"]
    mock_order = [(e["state"], e["agent"], e["phase"], e["message"]) for e in mock if e["phase"] != "heartbeat"]
    assert mock_order == real_order


def test_ta_accepted_line_in_the_mocks_is_what_part_5_returns():
    st5 = load("post_ta_override.json")["steps"][4]
    assert st5["status"] == "verified" and st5["counterexample"] is None and st5["passes_with"] is None
    st5 = load("get_session_resumed.json")["result"]["steps"][4]
    assert st5["counterexample"] is None and st5["passes_with"] is None and st5["depends_on"] == []


def test_the_confirm_mock_has_the_one_hand_made_flag():
    lines = load("get_session_awaiting_confirmation.json")["lines"]
    assert [ln["n"] for ln in lines if ln["flag"]] == [3]
