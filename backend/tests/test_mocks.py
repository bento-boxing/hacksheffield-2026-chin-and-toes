"""The frontend builds only from frontend/mocks/. Every mock must have the shape of the real response.

The demo story is driven through the real app (fake parts 1 to 4, the real part 5), and each response is compared
with its mock recursively: the same keys at every level, and the same JSON types (int and float are both
"number"; null is allowed on either side, since nullable fields are null in one state and set in another).
"""

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from margin.supervisor import Supervisor
from tests.conftest import make_client
from tests.fakes import CLAIM, CONTEXT, LINES, FakeParts

MOCKS = Path(__file__).resolve().parents[2] / "frontend" / "mocks"


def jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    return type(v).__name__


# Objects whose keys are data (mistake types, agent names), not field names: compare the values only.
MAPS = (".mistake_counts", ".totals")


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


def until(cond, n=500):
    import time

    for _ in range(n):
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture(scope="module")
def story(tmp_path_factory):
    """Run the demo story once and collect {mock file name: real response}."""
    from margin import config

    old = config.DATA_DIR
    config.DATA_DIR = tmp_path_factory.mktemp("mockstory")
    try:
        parts = FakeParts()
        sup = Supervisor(parts.agents(real_escalation=True), heartbeat=0.05)
        c = make_client(sup)
        got: dict[str, object] = {}

        # as in the mocks: an earlier proof with the same mistake (so the pattern is spotted), and line 7 needing
        # the Lean agent's one retry
        first = c.post("/sessions", json={"lines": LINES}).json()["session_id"]
        c.post(f"/sessions/{first}/lines", json={"lines": [{"text": t} for t in LINES]})
        sup.wait(first, 20)
        parts.untranslated_first = [7]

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

        g_form, g_check = parts.gate("formalise"), parts.gate("check_proof")
        got["post_lines.json"] = c.post(f"/sessions/{sid}/lines",
                                        json={"lines": [{"text": t} for t in LINES]}).json()
        g_form.set()
        assert parts.entered["check_proof"].wait(10)
        assert until(lambda: (c.get(f"/sessions/{sid}").json()["progress"] or {}).get("agent") == "checker")
        got["get_session_checking.json"] = c.get(f"/sessions/{sid}").json()
        g_check.set()
        sup.wait(sid, 20)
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

        other = c.post("/sessions", json={"lines": LINES}).json()["session_id"]
        c.post(f"/sessions/{other}/lines", json={"lines": [{"text": t} for t in LINES]})
        sup.wait(other, 20)
        got["post_dispute.json"] = c.post(f"/sessions/{other}/steps/5/dispute", json={"message": "I checked T(3)."}).json()
        got["get_student_patterns.json"] = c.get("/students/local/patterns").json()
        got["../week3_proof.json"] = c.post("/check", json={"lines": LINES, "context": CONTEXT, "claim": CLAIM}).json()

        parts.check_failures_left = 2
        bad = c.post("/sessions", json={"lines": LINES}).json()["session_id"]
        c.post(f"/sessions/{bad}/lines", json={"lines": [{"text": t} for t in LINES]})
        sup.wait(bad, 20)
        got["get_session_failed.json"] = c.get(f"/sessions/{bad}").json()
        return got
    finally:
        config.DATA_DIR = old


def mock_files():
    return sorted(p.name for p in (MOCKS / "api").glob("*.json")) + ["../week3_proof.json"]


@pytest.mark.parametrize("name", mock_files())
def test_mock_has_the_shape_of_the_real_response(story, name):
    assert name in story, f"{name} is not produced by the story: add it to the story fixture"
    mock = json.loads((MOCKS / "api" / name).read_text(encoding="utf-8"))
    problems = diff(mock, story[name])
    assert not problems, "\n".join(problems)


def test_every_mock_is_covered():
    produced = set(mock_files())
    assert len(produced) == 22  # 21 responses in mocks/api plus week3_proof.json


def test_story_states_match_the_mock_states(story):
    for name in ("get_session_reading.json", "get_session_awaiting_confirmation.json", "post_lines.json",
                 "get_session_checking.json", "get_session_done.json", "get_session_failed.json"):
        mock = json.loads((MOCKS / "api" / name).read_text(encoding="utf-8"))
        assert mock["state"] == story[name]["state"], name
    mock = json.loads((MOCKS / "api" / "post_sessions_photo.json").read_text(encoding="utf-8"))
    assert mock["state"] == story["post_sessions_photo.json"]["state"] == "reading"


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
    for name in ("post_ta_override.json",):
        st5 = json.loads((MOCKS / "api" / name).read_text(encoding="utf-8"))["steps"][4]
        assert st5["status"] == "verified" and st5["counterexample"] is None and st5["passes_with"] is None
    st5 = json.loads((MOCKS / "api" / "get_session_resumed.json").read_text(encoding="utf-8"))["result"]["steps"][4]
    assert st5["counterexample"] is None and st5["passes_with"] is None and st5["depends_on"] == []
