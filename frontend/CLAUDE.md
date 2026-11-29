# Frontend handoff

For whoever builds the frontend (and their coding agent). Written 29 Nov, after the backend was built.
Read the root `CLAUDE.md` first for what margin is and what the judges want.

**The contract is `docs/api.md`. This file is the guide to it.** If the two ever disagree, `docs/api.md` wins,
and so do the mock files, which are real backend output.

## Where things stand

- The backend is built and tested: 17 endpoints, all described in `docs/api.md`.
- `frontend/mocks/api/` holds one real response per step of the demo, generated from the running backend. A
  backend test compares every mock with the live response, so the mocks cannot drift.
- `frontend/src/` is still the placeholder page from the first day. `src/api.ts` has the old types and the old
  single call: replace it (types to paste are below).
- You need no backend, no Lean and no models. Everything can be built against the mocks on Windows:
  `cd frontend && pnpm install && pnpm dev` (`VITE_USE_MOCKS=true` is the default, in `frontend/.env`).
- The contract is stable. The backend experiments are finished; none of them changed a request or a response.
  The mocks were regenerated on 29 Nov: ids and timings changed, no field did.
- Two sessions can run at once: in the demo a live proof is translated in the background (1 to 2 minutes) while
  other proofs are checked. So the UI must let the presenter leave a running session, start or open another, and
  come back (a session list, or at least the session id in the URL). A third session waits; its
  `progress.message` says so.

## The flow: screen → call → mock

| # | Screen / action | Call | Mock in `frontend/mocks/api/` |
| --- | --- | --- | --- |
| 1 | Upload a photo (plus the question's definitions and the claim), or type the lines | `POST /sessions` | `post_sessions_photo.json` |
| 2 | "Reading your photo…" progress | `GET /sessions/{id}/events` or poll `GET /sessions/{id}` | `get_session_reading.json`, `events_example.txt` |
| 3 | **Confirm lines**: every line editable, flagged lines highlighted, a "can't read this" toggle per line | (state `awaiting_confirmation`) | `get_session_awaiting_confirmation.json` |
| 4 | "Check my proof" | `POST /sessions/{id}/lines` | `post_lines.json`, then `get_session_checking.json` |
| 5 | **Results**: one row per line with its status, reason and readback; a summary of what the proof establishes | `GET /sessions/{id}` | `get_session_done.json` |
| 6 | "Give me a hint" / "Another hint" on a line (one at a time, three in all) | `POST /sessions/{id}/steps/{n}/hint` | `post_hint_1.json`, `_2`, `_3` |
| 7 | "I'm still stuck" (after three hints) | `POST .../steps/{n}/stuck` | `post_stuck.json`, `post_stuck_resting.json` |
| 8 | "I think this line is right" (with the student's reason) | `POST .../steps/{n}/dispute` | `post_dispute.json` |
| 9 | The "ask your TA" card shows what the TA will get: the line, margin's verdict in words, the student's reason | (an `offered` escalation in the session) | `post_stuck.json`, `post_dispute.json` |
| 10 | **Confirm send**: `open` then `send` in sequence (only `send` if already `opened`) | `POST .../escalations/{eid}/open`, then `.../send` (no body) | `post_escalation_open.json`, `post_escalation_send.json` |
| 11 | "Sent to your TA. You'll see their answer here." Then approved / denied / stale | `GET /sessions/{id}` | `get_session_resumed.json` |
| 12 | **TA inbox** | `GET /ta/escalations` | `get_ta_escalations.json` |
| 13 | **TA view of one line**: student line, readback, verdict, plus the internal Lean detail | `GET /ta/escalations/{eid}` | `get_ta_escalation.json` |
| 14 | TA: "Approve: this step is fine" (optional note) or "Deny: the verdict stands" (reason + optional hint) | `POST /ta/escalations/{eid}/override`, `.../deny` (**proposed**, see `docs/api.md`) | `post_ta_override.json` (no deny mock yet) |
| 15 | Student's session after the TA accepted the line | `GET /sessions/{id}` | `get_session_resumed.json` |
| 16 | Edit the proof and re-check (the "fix it" moment) | `POST /sessions/{id}/lines` again | `get_session_fixed.json` |
| 17 | Observability panel: what each agent did, how long, why | `GET /sessions/{id}/log` | `get_session_log.json` |
| 18 | "Pattern spotted" and practice questions | `GET /students/{student_id}/patterns` | `get_student_patterns.json` |

Other states to design for: `get_session_failed.json` and `get_session_no_model.json` (a session that could not
be checked: show its `message`, keep the lines, offer "Check" again).

All the mocks tell one story, the demo proof: 8 lines; line 5 uses the induction hypothesis outside its range.
"The demo story" at the end of `docs/api.md` walks through it file by file.

## Types (paste into `src/api.ts` and adapt)

```ts
export type StepStatus =
  | 'verified' | 'false' | 'missing_condition' | 'not_justified'
  | 'unreadable' | 'translation_failed' | 'assumption' | 'note'

export interface Step {
  step: number                 // line number, from 1
  student_line: string         // exactly what the student wrote
  readback: string             // how margin read the line: what was actually checked
  status: StepStatus
  reason: string               // always present, in words for the student. Display it; never match on its text.
  counterexample: string | null   // e.g. "n = 2: left side is 1, right side is 0"
  passes_with: string | null      // e.g. "n >= 3" (show as n ≥ 3)
  hints: string[]              // hints REVEALED so far (0 to 3), not the whole ladder
  depends_on: number[]         // earlier problem lines this line rests on
}

export interface CheckResult {
  steps: Step[]
  reaches_claim: boolean | null   // does the proof arrive at what it set out to show? null = not known
  proved_under: string[]          // extra conditions the whole proof needs, e.g. ["n >= 3"]; [] = none
  goal_readback: string
}

export interface Line { n: number; text: string; flag: string | null; page: number | null; unreadable: boolean }

export type SessionState = 'reading' | 'awaiting_confirmation' | 'formalising' | 'checking' | 'done' | 'failed'

export interface ProgressEvent {
  seq: number                  // large and increasing; do not assume it starts at 1
  state: SessionState
  agent: 'supervisor' | 'vision' | 'lean' | 'checker' | 'tutor' | 'escalation' | 'memory'
  phase: 'start' | 'heartbeat' | 'end' | 'decision' | 'error' | 'finished'
  message: string              // one sentence for the progress display
  seconds: number
}

export interface Escalation {
  id: string; session_id: string; step: number
  trigger: 'hints_exhausted' | 'student_dispute' | 'not_justified_after_retries'
  status: 'offered' | 'opened' | 'sent' | 'resolved' | 'denied' | 'stale'   // 'denied' is proposed
  student_message: string
  // draft, to, mailto, eml: still returned by the backend, unused by the frontend (no email)
  ta_note: string | null       // the TA's note once approved (resolved) or denied
  ta_hint?: string | null      // proposed: the TA's optional hint when denying
  created_at: string; updated_at: string
}

export interface Session {
  session_id: string; student_id: string
  state: SessionState
  message: string              // "" or a sentence to show the student (something failed, or a fallback was used)
  source: 'photo' | 'typed'
  title: string; context: string; claim: string
  lines: Line[]
  result: CheckResult | null   // null until the check is done
  escalations: Escalation[]
  progress: ProgressEvent | null
  notice: string | null        // only in the response to an action (e.g. stuck); null on a plain GET
  budget: { actions_used: number; actions_max: number; seconds_used: number; seconds_max: number }
  created_at: string; updated_at: string
}
```

Every student-side `POST`/`PUT` on a session returns the whole `Session` (the escalation calls return the
`Escalation`), so the UI can replace its copy with each response. The TA, log and patterns shapes are in
`docs/api.md` and their mocks.

## Rules the UI must follow

1. **Nothing is checked until the student confirms the lines.** The confirm screen is a required step, also for
   typed lines. The backend refuses a check without it.
2. **Show `readback` next to each line.** It is how the student sees how their line was read. The handwriting
   reader makes mistakes, so this and the confirm screen are what keep the verdicts honest.
3. **A `verified` line with a non-empty `depends_on` is its own visual state**: "a valid step, but it rests on
   line K". Not green, not red. Link to line K.
4. **Hints come one at a time.** `hints` only ever holds the revealed ones. A fourth request is a 409. Show "I'm
   still stuck" once three are shown.
5. **`stuck` can answer with a `notice` instead of an offer** (on a line that rests on another): show the notice
   and link to the line it names.
6. **Nothing reaches the TA before Confirm send.** There is no email: the escalation card shows exactly what the
   TA will see, and only the student's "Confirm send" calls `open` + `send`, which put the line in the TA's inbox
   inside margin.
7. **Approve needs no comment; Deny needs a reason.** Approve takes an optional note and is one click; while the
   backend still rejects an empty override note (400), an empty note is sent as "This step is fine."
   (`DEFAULT_APPROVE_NOTE`), and the student then sees just "Your TA accepted this line.". Deny takes a required
   reason (the button stays disabled until it is written) and an optional hint ("Something to think about",
   stored as `ta_hint`, shown to the student like a hint rung). Deny (`POST /ta/escalations/{eid}/deny`), the
   optional override note and `ta_hint` are proposed in `docs/api.md` and not in the backend yet; a denied line
   keeps its verdict and hints.
8. **Never show raw Lean to a student.** Student-facing fields contain none. The TA view (`view.lean`,
   `view.lean_message`, `view.tactic`) is the only place internal detail appears.
9. **`failed` is a normal state**: show `message`, keep the lines, let the student press Check again.
10. **Errors** are an HTTP status plus `{"detail": "<a sentence safe to show>"}`. `409` means "not allowed right
    now" (the detail says why); `422` has a list in `detail`: show a generic message.

## The eight statuses

| Status | Meaning | What the student should see |
| --- | --- | --- |
| `verified` | proved from the lines above | fine (unless `depends_on` is non-empty: see rule 3) |
| `false` | wrong; `counterexample` shows where | the problem, the counterexample, hints |
| `missing_condition` | holds only under `passes_with` | "only holds when n ≥ 3", the counterexample, hints |
| `not_justified` | not shown wrong, but does not follow | "add a step explaining why", hints |
| `assumption` | the student's own hypothesis | neutral |
| `note` | a heading or comment; nothing to check | neutral, de-emphasised |
| `unreadable` | the handwriting could not be read | ask the student to retype it |
| `translation_failed` | margin could not turn the line into Lean | "our limitation, not your mistake" |

The summary above the lines comes from `reaches_claim` and `proved_under`. For the demo proof:
"Your proof reaches its goal, but only for n ≥ 3."

## Progress

Open `new EventSource(`${BACKEND}/sessions/${id}/events`)` straight after `POST /sessions` and after
`POST /lines`; show `message`; close it on `phase: 'finished'`. Or poll `GET /sessions/{id}` and show
`progress.message`. With mocks, replay `events_example.txt`. Real timings: reading a photo takes about 45 s a
page; the check about 20 s; turning lines into Lean is instant for the stored demo proof and 2 to 4 minutes
otherwise. Design the progress display for a wait of minutes.

## Offline sending (demo)

Reading, checking and hints run on the laptop and never need a network; only handing a line to the TA does.
`src/lib/connectivity.ts` holds the online state (`navigator.onLine` and not the demo switch "Simulate offline",
the header pill, persisted in localStorage) and a send queue in localStorage. **Confirm send** while offline
queues the question (the card shows "Waiting to send" with "Don't send") and calls nothing; when the state flips
back to online the queue is replayed in order with the usual `open` + `send` (409/404 drops an item with a toast;
a network error keeps it). Only the disputed line and the student's reason ever leave the device. The checking
flow is not gated. The header also shows the TA's open count (polls `GET /ta/escalations` every 10 s while the tab
is visible) and "Your proof · N new" for TA replies the student has not seen yet (`src/lib/badges.ts`). In the
mocks, the static TA inbox item only appears when there is no student session.

## Running against the real backend

Only the backend owner's laptop runs it (dev container, `cd backend && MARGIN_GOLDEN=1 .venv/bin/uvicorn main:app --port 8000`).
Then `VITE_USE_MOCKS=false pnpm dev`. The backend allows browser calls from `http://localhost:5173` only. Push
small and often; integration happens on that laptop.

## If you need a change to the API

Change `docs/api.md` and the mocks first (the mocks are regenerated by `backend/tools/make_mocks.py`, so ask the
backend owner), then the code. Do not work around a gap in the frontend.
