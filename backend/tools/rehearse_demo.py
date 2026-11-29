"""Rehearse the demo against a running server and print what happened, with timings.

Start the server first (see docs/api.md, "Running the demo from a clean start"), then:

    cd backend
    .venv/bin/python tools/rehearse_demo.py                  # the stored proofs, plus the live proof in the background
    .venv/bin/python tools/rehearse_demo.py --no-live        # stored proofs only (no model call)
    .venv/bin/python tools/rehearse_demo.py --url http://localhost:8000

It does what the presenter does: submits the live proof (typed, not a photo), and while the model is translating
it, checks each stored proof, asks for three hints on the demo line, presses "still stuck", opens and sends the
email draft. Every result is compared with the `expected` table in the proof's fixture. Exit code 1 if anything
differs. It leaves its sessions in the server's data folder: run tools/reset_demo.py before the real demo.
"""

import argparse
import json
import sys
import threading
import time
from pathlib import Path

import httpx

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
STORED = ["demo_q1iii_tidy", "demo_q1iii_fixed", "demo_consecutive_slip", "demo_consecutive_fixed", "x_squared",
          "demo_x_squared_fixed"]
LIVE = "demo_live_odd_sum"


def load(name: str) -> dict:
    for folder in ("proofs", "transcriptions"):
        p = FIXTURES / folder / f"{name}.json"
        if p.exists():
            return json.loads(p.read_text())
    raise SystemExit(f"no fixture called {name}")


def available_gb() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1e6
    return float("nan")


class Memory(threading.Thread):
    """Lowest 'available' memory seen while the rehearsal runs."""

    def __init__(self):
        super().__init__(daemon=True)
        self.low = available_gb()
        self.stop = threading.Event()

    def run(self):
        while not self.stop.wait(0.5):
            self.low = min(self.low, available_gb())


def run_proof(c: httpx.Client, name: str, limit: float) -> dict:
    """Create a typed session, confirm it, wait for the result. Returns the session and the seconds it took."""
    fx = load(name)
    s = c.post("/sessions", json={"lines": fx["lines"], "context": fx["context"], "claim": fx["claim"],
                                  "title": name, "student_id": "rehearsal"}).raise_for_status().json()
    sid = s["session_id"]
    start = time.monotonic()
    c.post(f"/sessions/{sid}/lines",
           json={"lines": [{"text": t, "unreadable": False} for t in fx["lines"]]}).raise_for_status()
    while True:
        s = c.get(f"/sessions/{sid}").json()
        if s["state"] in ("done", "failed") or time.monotonic() - start > limit:
            break
        time.sleep(0.5)
    return {"name": name, "session": s, "seconds": time.monotonic() - start, "fixture": fx}


def differences(run: dict) -> list[str]:
    s, fx = run["session"], run["fixture"]
    if s["state"] != "done":
        return [f"state is {s['state']}: {s['message'] or 'no message'}"]
    out = []
    steps = s["result"]["steps"]
    if len(steps) != len(fx["expected"]):
        return [f"{len(steps)} steps, expected {len(fx['expected'])}"]
    for got, want in zip(steps, fx["expected"]):
        n = want["step"]
        if got["status"] != want["status"]:
            out.append(f"line {n}: {got['status']}, expected {want['status']} ({got['reason']})")
        if want.get("passes_with") and got["passes_with"] != want["passes_with"]:
            out.append(f"line {n}: passes with {got['passes_with']}, expected {want['passes_with']}")
        if got["depends_on"] != want.get("depends_on", []):
            out.append(f"line {n}: rests on {got['depends_on']}, expected {want.get('depends_on', [])}")
    for key in ("reaches_claim", "proved_under"):
        if s["result"][key] != fx["expected_summary"][key]:
            out.append(f"{key}: {s['result'][key]}, expected {fx['expected_summary'][key]}")
    return out


def describe(run: dict) -> str:
    s = run["session"]
    if s["state"] != "done":
        return s["state"]
    marks = []
    for st in s["result"]["steps"]:
        mark = {"verified": "ok", "assumption": "assume", "note": "note"}.get(st["status"], st["status"])
        if st["status"] == "missing_condition":
            mark = f"needs {st['passes_with']}"
        if st["status"] == "verified" and st["depends_on"]:
            mark = f"rests on {st['depends_on']}"
        marks.append(f"{st['step']}:{mark}")
    r = s["result"]
    return "  ".join(marks) + f"  | reaches claim: {r['reaches_claim']}, only for: {r['proved_under'] or 'no extra condition'}"


def hints_and_email(c: httpx.Client, s: dict) -> tuple[float, list[str]]:
    """Three hints on the first problem line, 'still stuck', open the offer, send it."""
    sid = s["session_id"]
    line = next(st["step"] for st in s["result"]["steps"]
                if st["status"] in ("missing_condition", "false", "not_justified"))
    problems = []
    start = time.monotonic()
    for i in range(1, 4):
        r = c.post(f"/sessions/{sid}/steps/{line}/hint")
        if r.status_code != 200 or len(r.json()["result"]["steps"][line - 1]["hints"]) != i:
            problems.append(f"hint {i}: HTTP {r.status_code}")
    r = c.post(f"/sessions/{sid}/steps/{line}/stuck")
    offers = [e for e in r.json().get("escalations", []) if e["step"] == line] if r.status_code == 200 else []
    if not offers:
        return time.monotonic() - start, problems + [f"stuck: HTTP {r.status_code}, no offer"]
    eid = offers[0]["id"]
    r = c.post(f"/sessions/{sid}/escalations/{eid}/open")
    if r.status_code != 200 or not r.json().get("draft"):
        problems.append(f"open: HTTP {r.status_code}, no draft")
    r = c.post(f"/sessions/{sid}/escalations/{eid}/send")
    if r.status_code != 200 or not r.json().get("mailto") or not r.json().get("eml"):
        problems.append(f"send: HTTP {r.status_code}")
    return time.monotonic() - start, problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--no-live", action="store_true", help="skip the live proof (no model call)")
    ap.add_argument("--live", default=LIVE, help=f"transcription fixture for the live proof (default {LIVE})")
    args = ap.parse_args()

    c = httpx.Client(base_url=args.url, timeout=60)
    health = c.get("/health").raise_for_status().json()
    print(f"server: golden={health['golden']} hints={health['hints_mode']} lean_warm={health['lean_warm']}")
    if not health["golden"]:
        print("MARGIN_GOLDEN is off: every proof will go to the model. Start the server with MARGIN_GOLDEN=1.")
        return 1
    while not c.get("/health").json()["lean_warm"]:
        time.sleep(1)

    mem = Memory()
    mem.start()
    failed = False
    live: dict = {}
    live_thread = None
    if not args.no_live:
        live_thread = threading.Thread(target=lambda: live.update(run_proof(httpx.Client(base_url=args.url, timeout=60),
                                                                            args.live, 900)), daemon=True)
        live_thread.start()
        time.sleep(2)  # the live proof gets to the model first, as in the demo
        print(f"live proof {args.live}: submitted, translating in the background")

    for name in STORED:
        run = run_proof(c, name, 300)
        diff = differences(run)
        failed |= bool(diff)
        print(f"\n{name}: {run['seconds']:.1f} s  {'AS EXPECTED' if not diff else 'DIFFERENT'}")
        print("  " + describe(run))
        for d in diff:
            print("  ! " + d)
        if name == "demo_q1iii_tidy" and run["session"]["state"] == "done":
            seconds, problems = hints_and_email(c, run["session"])
            failed |= bool(problems)
            print(f"  three hints, still stuck, open and send the email: {seconds:.1f} s"
                  f"  {'OK' if not problems else '; '.join(problems)}")

    if live_thread:
        print("\nwaiting for the live proof...")
        live_thread.join(900)
        if not live:
            print(f"{args.live}: no answer after 15 minutes")
            failed = True
        else:
            diff = differences(live)
            failed |= bool(diff)
            print(f"{args.live} (live, model): {live['seconds']:.1f} s  {'AS EXPECTED' if not diff else 'DIFFERENT'}")
            print("  " + describe(live))
            for d in diff:
                print("  ! " + d)
    mem.stop.set()
    print(f"\nlowest available memory during the rehearsal: {mem.low:.1f} GB")
    print("ALL AS EXPECTED" if not failed else "SOMETHING DIFFERED: see the lines marked ! above")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
