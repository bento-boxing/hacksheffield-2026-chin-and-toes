# API contract

The backend runs at `http://localhost:8000` (CORS allows `http://localhost:5173`). Everything is JSON unless
stated. Any change to the format goes into this file and `frontend/mocks/` first, then the code.

Sample responses: `frontend/mocks/api/`, one file per response, all telling one story (the demo proof; see
"The demo story" at the end). `frontend/mocks/week3_proof.json` is the `POST /check` response. They are real
responses of the real backend, written by `backend/tools/make_mocks.py` (re-run it after any change to the
format: `cd backend && MARGIN_LEAN_DIR=<repo>/lean .venv/bin/python tools/make_mocks.py`, about a minute).

### Timings to expect (one CPU-only laptop, measured)

| Stage | Time |
| --- | --- |
| Reading a photo (`reading`) | about 45 s per page once the vision model is loaded, plus about 18 s to load it. |
| Formalising (`formalising`) | instant for a proof in the golden store (`MARGIN_GOLDEN=1`); live, 2 to 6 minutes (8-line proof: 48 s, then 86 s for the retry of 2 lines; 6-line live demo proof in its rehearsed wording: one model call of about 50 s, 127 s from confirm to `done` with stored proofs being checked alongside). |
| Checking (`checking`) | 15 to 70 s (2 to 3 Lean runs; 21 s for the demo proof alone, 49 s while a live formalise had the model busy; the short stored proofs 4 to 33 s), plus about 25 s if Lean is cold, and longer when other Lean work holds the two Lean slots (121 s measured once with another program's tests holding one of them). Up to six Lean runs (about 80 s) for a long proof with an untranslatable line. The server warms Lean up when it starts: see `/health`. |
| First hint on a line | instant with template hints (`MARGIN_HINTS=template`); with the model, 20 to 150 s (42 s measured). Later hints are instant. |
| Everything else | well under a second. |

**Several proofs at once.** Two sessions' runs go at the same time (`MARGIN_MAX_RUNS`, default 2), so a stored
proof can be checked while another session is in a long live formalise. They share the machine: one model call at a
time and two Lean processes at most, so a Lean check can be slower while the model is busy (see the table). A proof in the
golden store with template hints never calls or waits for the model. A third session waits for a free run: its
`progress` says "Another proof is being checked: yours is next." and its `budget` clock starts only when its run
starts. Each session still has at most one run, and its event stream carries only its own events.

## Overview

A **session** is one proof going through margin. The student uploads a photo (or types the lines), confirms the
lines, gets a verdict per line, asks for hints one at a time, and can escalate a line to their TA. The TA can
accept a line ("this step is fine") or keep margin's verdict with a reason and a hint, and the student's session
picks that up. 18 endpoints:

| Method and path | What it does |
| --- | --- |
| `POST /sessions` | Start a session from photos (multipart) or typed lines (JSON). |
| `GET /sessions/{id}` | The whole session: state, lines, result, escalations, progress. |
| `GET /sessions/{id}/events` | Server-sent events while agents run. |
| `POST /sessions/{id}/lines` | The student's confirmed lines. Starts the check. |
| `POST /sessions/{id}/steps/{n}/hint` | Reveal the next hint for line `n`. |
| `POST /sessions/{id}/steps/{n}/stuck` | "Still stuck" after the hints. May offer an escalation. |
| `POST /sessions/{id}/steps/{n}/dispute` | "I think this line is right." Offers an escalation. |
| `POST /sessions/{id}/escalations/{eid}/open` | Open an offer: writes the email draft. |
| `PUT /sessions/{id}/escalations/{eid}` | Save the student's edits to the draft. |
| `POST /sessions/{id}/escalations/{eid}/send` | Hand the reviewed draft over: mailto link and .eml text. |
| `GET /ta/escalations` | TA inbox: every sent, answered (resolved or denied) and stale escalation. |
| `GET /ta/escalations/{eid}` | Everything the TA needs to judge one line. |
| `POST /ta/escalations/{eid}/override` | TA accepts the line, with an optional note. |
| `POST /ta/escalations/{eid}/deny` | TA keeps margin's verdict, with a reason and an optional hint. |
| `GET /sessions/{id}/log` | Run log: what each agent did, how long, why. |
| `GET /students/{student_id}/patterns` | Memory: mistake types seen, "pattern spotted", practice questions. |
| `POST /check` | Typed lines in, check result out, in one synchronous call. |
| `GET /health` | Backend is up. |

There is no login: margin runs on one laptop. `student_id` defaults to `"local"`. The TA screens are for the
demo on the same machine.

### Errors

Every error is an HTTP status with `{"detail": "<a sentence safe to show the student>"}`.

| Status | When |
| --- | --- |
| `400` | The request is malformed (e.g. no lines, an empty note on deny). |
| `404` | No such session, step or escalation. |
| `409` | Not allowed in the current state (the human checkpoints below). The `detail` says why. |
| `413` | An upload is too big (more than 10 MB per image, or more than 6 images). |
| `415` | An upload is not a PNG or JPEG image. |
| `422` | FastAPI's own validation error; here `detail` is a list, not a string. Show a generic message. |
| `503` | An agent is unavailable and there is no fallback for this request. Safe to retry. |

### Human checkpoints (enforced by the backend, not only by the UI)

- No check runs before the student has confirmed the lines (`POST /sessions/{id}/lines`).
- An escalation cannot be sent before the student has opened it, which is when its draft is written.
- A TA decision (override or deny) only works on an escalation the student has sent, for the proof as it was
  checked (re-checking makes a sent escalation `stale`), and only once (a decided escalation is `resolved` or
  `denied` for good). A deny needs a non-empty note (why the verdict stands); an override's note is optional.

---

## Session

`GET /sessions/{id}`, and every student-side `POST`/`PUT` except the escalation ones, return this object.
The frontend can replace its whole copy of the session with each response.

```json
{
  "session_id": "s-3f9a2c1e",
  "student_id": "local",
  "state": "done",
  "message": "",
  "source": "photo",
  "title": "T(n) ≤ 2 log₂ n for all n ≥ 2",
  "context": "T(1) = 1, T(n) = T(⌈n/3⌉) + 1",
  "claim": "T(n) ≤ 2 log₂ n for all n ≥ 2",
  "lines": [{"n": 1, "text": "Base case n = 2: ...", "flag": null, "page": 1, "unreadable": false}],
  "result": {"steps": [...], "reaches_claim": true, "proved_under": ["n >= 3"], "goal_readback": "T(n+1) ≤ 2 log₂(n+1)"},
  "escalations": [],
  "progress": null,
  "notice": null,
  "budget": {"actions_used": 3, "actions_max": 12, "seconds_used": 41.2, "seconds_max": 600},
  "created_at": "2026-11-29T09:14:02Z",
  "updated_at": "2026-11-29T09:15:10Z"
}
```

| Field | Meaning |
| --- | --- |
| `session_id` | Use it in every other call. |
| `state` | See "Session states". |
| `message` | A sentence for the student when something went wrong or a fallback was used (e.g. "We could not read the photo. Please type your lines."). `""` when there is nothing to say. See "When the model is not available" for the messages a session can end with. |
| `source` | `"photo"` or `"typed"`. |
| `title`, `context`, `claim` | What the student entered (the title defaults to the claim). |
| `lines` | The lines to confirm (while `awaiting_confirmation`), afterwards the confirmed lines. See "Line". |
| `result` | `null` until the check is done. Then the check result (see "Check result"). |
| `escalations` | Escalation offers and their progress, oldest first. See "Escalation". |
| `notice` | A one-off sentence answering the request just made, or `null`. Today only `POST .../stuck` on a verified line that rests on another sets it (see that endpoint). Not stored: the next `GET` has `null`. Show it once, e.g. as a toast next to the line. |
| `progress` | While a run is going (or queued): the latest event (same shape as a server-sent event). `null` when idle. Lets the UI poll instead of streaming. **It can already be an object in the response to `POST /sessions` (photo) and `POST /lines`**, because the run starts at once. |
| `budget` | The supervisor's step budget for the current run: agent actions used out of the maximum, and wall-clock seconds used out of the maximum. For the progress / observability panel. The clock starts when the run actually starts (a run queued behind another proof shows `seconds_used: 0`). Only the agent actions (`read`, `formalise`, `reformalise`, `golden`, `check`) count; updating memory and making TA offers are bookkeeping and always run. The defaults are 12 actions and 600 s: a formalise may use all but the last 120 s (kept for the check), so a 3-minute formalise with a repair fits; the one retry of untranslated lines starts only with at least 240 s left. |

### Session states

```
reading ──▶ awaiting_confirmation ──▶ formalising ──▶ checking ──▶ done
   (photo)          ▲  (typed lines start here)                     │
                    └──────── POST /lines again (edit and re-check) ┘
any running state ──▶ failed   (message says why; POST /lines again to retry)
```

| State | Meaning | What the UI shows |
| --- | --- | --- |
| `reading` | The vision agent is reading the photo. | Progress (stream events). |
| `awaiting_confirmation` | Lines are ready. **Nothing is checked until the student confirms.** | The confirm screen: every line editable, flagged lines highlighted with their `flag`, a "can't read this" toggle per line. |
| `formalising` | The Lean agent is turning the lines into Lean (can take 1 to 4 minutes). | Progress. |
| `checking` | The checker is running Lean on the proof. | Progress. |
| `done` | `result` is there. Hints, stuck, dispute and escalation work in this state. | The results view. |
| `failed` | Something could not be done. `message` says what, in student words; `lines` are kept. | `message`, and the confirm screen again so the student can retry. |

A session survives a backend restart. A run that was interrupted by a restart is picked up again where it
stopped. If a session file is ever damaged, the session comes back as `failed` with the message "Something went
wrong on our side with this proof. Your lines are saved: press Check to try again." and its lines kept.

### When the model is not available, or nothing could be translated

The checker (Lean) needs no model, but reading a photo, translating lines that are not in the golden store, and
model hints do. Before each of those the backend checks in about 3 s whether the model server answers, so the
student is never left waiting minutes for a call that cannot succeed (without that check an unroutable model
address took 120 to 136 s to fail).

| Situation | What the session shows |
| --- | --- |
| Photo, no model | `awaiting_confirmation` at once, one empty flagged line, `message`: "The handwriting reader is not available right now. Please type your lines below." |
| Lines not in the golden store, no model | `failed` within seconds, `result: null`, no escalation offers, lines kept, `message`: "We could not check this proof: the model that turns your lines into Lean is not available right now. Your lines are saved: press Check to try again." |
| The model answered, but nothing usable came back | `failed`, `result: null`, no offers, lines kept, `message`: "We could not turn your lines into something we can check. That is our limitation, not a mistake of yours. Your lines are saved: you can write a line more plainly and press Check again." |
| Some lines could not be checked (`translation_failed` or `not_justified` after the retry) | `done`. Up to 2 such lines: one TA offer each. More than 2: no offers, and one `message`, e.g. "We could not check lines 3, 4 and 7. That is usually our limitation, not your mistake. You can ask your TA about any line with “I think this line is right”." |
| Hints with `MARGIN_HINTS=model`, no model | the template hints, at once. |

The golden store matches the lines exactly, ignoring all spaces and reading a hyphen `-` as a minus sign `−` (so a photo read as `r(k)=3ᵏ−1`, or `r(k) = 3ᵏ - 1` typed on a keyboard, matches a stored `r(k) = 3ᵏ − 1`): one other character off and the proof is not
golden. Mock: `get_session_no_model.json` (the demo with one full stop missing, no model).

### Line

| Field | Type | Meaning |
| --- | --- | --- |
| `n` | integer | Line number, 1-based. |
| `text` | string | Exactly what was written (plain Unicode maths). Never corrected by margin. |
| `flag` | string or null | Why the reader is unsure about this line, e.g. "This says T(n), but the lines around it use T(n+1). Please check what you wrote." `null` = confident. Only the student resolves a flag. |
| `page` | integer or null | Which uploaded image the line came from. |
| `unreadable` | boolean | Nobody could read this line. The student can set it at the confirm step. |

---

## Check result

`session.result`, and the body of `POST /check`.

```json
{
  "steps": [ <step>, ... ],
  "reaches_claim": true,
  "proved_under": ["n >= 3"],
  "goal_readback": "T(n+1) ≤ 2 log₂(n+1)"
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `steps` | array | One step per line, in order, same numbering as `lines`. |
| `reaches_claim` | boolean or null | Does the proof, taking the lines that hold, end at the claim? `null` = we had no claim to compare with. |
| `proved_under` | array of strings | Extra conditions the proof as a whole needs (from its `missing_condition` lines). `[]` = none. With `reaches_claim` this says what was actually proved: "Your proof reaches the claim, but only for n ≥ 3." |
| `goal_readback` | string | How we read the claim, in plain maths. `""` if unknown. |

### Step

```json
{
  "step": 5,
  "student_line": "By the induction hypothesis, T(k) ≤ 2 log₂ k.",
  "readback": "T(k) ≤ 2 log₂ k for k = ⌈(n+1)/3⌉, by the induction hypothesis",
  "status": "missing_condition",
  "reason": "This only holds when n ≥ 3. For example it fails at n = 2: left side is 1, right side is 0.",
  "counterexample": "n = 2: left side is 1, right side is 0",
  "passes_with": "n >= 3",
  "hints": [],
  "depends_on": []
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `step` | integer | Line number, starting at 1. |
| `student_line` | string | The line as the student wrote it. |
| `readback` | string | The statement we actually checked, so the student can see how their line was read. |
| `status` | string | One of the values below. |
| `reason` | string | Why, in words for the student. Always present. On a `verified` line it names the kind of reasoning ("Integer arithmetic."). Never a raw Lean error. |
| `counterexample` | string or null | Values that break the line, as `"<var> = <value>: left side is <a>, right side is <b>"`. |
| `passes_with` | string or null | The extra condition under which the line holds, as `"<var> <op> <integer>"` with op `>=`, `>` or `!=` (e.g. `"n >= 3"`, `"x != 0"`). Display `>=` as ≥ and `!=` as ≠. |
| `hints` | array of strings | The hints **revealed so far**: 0 to 3, gentle first. Each `POST .../hint` adds one. A line has at most 3, so hints left = `3 - hints.length`. A hint never contains the corrected line. |
| `depends_on` | array of integers | Earlier lines with a problem that this line rests on. See below. |

Each line is checked assuming the lines before it hold, so one mistake does not fail everything after it.

**`verified` with a non-empty `depends_on`** (e.g. line 6 with `depends_on: [5]`): show it as a valid step that
is only as good as line K, not as a plain tick. Wording: "A valid step, but it rests on line 5, which has a
problem." (the `reason` already says this). Suggested look: the verified colour, muted, with a link to line K.

Hints are offered for `false`, `missing_condition` and `not_justified` lines, and for a `verified` line with a
non-empty `depends_on` (the hints point at the line it rests on). No hints for a plainly `verified` line,
`assumption`, `note`, `unreadable` or `translation_failed`.

Reasons are written for display: conditions use ≥ and ≠ (e.g. "This only holds when n ≥ 3. For example it fails
at n = 2: left side is 1, right side is 0."), while `passes_with` keeps the ASCII grammar (`"n >= 3"`).

On a `false` line the reason names the first part of the line that fails and its two expressions, as the
student writes them, and says how they differ when the numbers show a simple pattern: "This does not hold: at
k = 1, T(k) + 2k + 1 is 4 but k² + 2k is 3. For every k we tried, T(k) + 2k + 1 is exactly 1 more than k² + 2k."
(the counterexample is then that part's own, in the format above). When the expressions cannot be named (too
long, a plain number, no variables) the reason stays "This does not hold: <counterexample>."

### status

| Value | Meaning |
| --- | --- |
| `verified` | Lean proved the line from the lines above. |
| `false` | The line is wrong; see `counterexample`. |
| `missing_condition` | The line holds only under an extra condition; see `passes_with`. |
| `not_justified` | Not shown to be wrong, but it does not follow from the lines above ("add a step"). |
| `unreadable` | The handwriting could not be read. |
| `translation_failed` | We could not turn the line into a Lean statement. Our failure, not the student's: say so. |
| `assumption` | The student's own hypothesis (e.g. "let n ≥ 2", an induction hypothesis). Nothing to prove. |
| `note` | A heading or comment with no mathematical claim (e.g. "Proof by strong induction."). Nothing was checked. |

---

## Escalation

An escalation is a line the student wants their TA to look at. It is created as an **offer** by the backend
(after "still stuck" with all 3 hints used, after a dispute, or when a line stays `not_justified` /
`translation_failed` after the Lean agent's retries); the student opens it, edits the draft, and sends it from
their own mail app. margin itself never sends email (it works with Wi-Fi off).

```json
{
  "id": "e-7b21d0aa",
  "session_id": "s-3f9a2c1e",
  "step": 5,
  "trigger": "hints_exhausted",
  "status": "offered",
  "student_message": "",
  "draft": null,
  "to": "",
  "mailto": null,
  "eml": null,
  "ta_note": null,
  "created_at": "2026-11-29T09:21:40Z",
  "updated_at": "2026-11-29T09:21:40Z"
}
```

| Field | Meaning |
| --- | --- |
| `trigger` | `hints_exhausted` (stuck after 3 hints), `student_dispute`, or `not_justified_after_retries`. |
| `status` | `offered` → `opened` (draft written) → `sent` (handed to the mail app) → `resolved` (the TA overrode the verdict) or `denied` (the TA kept the verdict, see below). A `sent` escalation becomes `stale` when the student re-checks the proof (`POST /lines`): its line number may now mean a different line, so the TA can no longer act on it. Show it greyed out ("You changed this proof after asking"). |
| `student_message` | What the student wrote when disputing. |
| `draft` | `null` until opened. Then `{"subject": "...", "body": "..."}`: the student reviews and edits it. |
| `to` | The TA's address. May be `""`: the student fills it in. |
| `mailto`, `eml` | Set by `send`: a `mailto:` link to open the mail app, and the same email as `.eml` text (offer it as a download). |
| `ta_note` | The TA's note once decided: on a `denied` escalation always set (why the verdict stands); on a `resolved` one the TA's note, or `null` if the TA approved without one. |
| `ta_hint` | `string \| null`. The TA's optional hint when denying ("Something to think about"); `null` otherwise (and on every escalation that is not `denied`). Show it styled like a hint, as a nudge rather than an answer. |

At most one open escalation per line in a check: asking again (stuck or dispute) returns the session with the
existing one. "Open" covers `offered`, `opened`, `sent` and `denied`: once the TA has denied a line, stuck and
dispute on it create nothing new until the student re-checks. A `resolved` line is accepted and has no
problem left.

### No email; TA deny

(Frontend, 29 Nov. Deny, `ta_hint` and the optional override note are implemented in the backend.)

- **No email any more.** The frontend no longer uses `draft`, `to`, `mailto`, `eml`, or
  `PUT /sessions/{id}/escalations/{eid}`, and shows no email anywhere (student or TA). Everything happens inside
  margin: the student sees what will go to the TA (the line, margin's verdict, their reason) and presses
  **Confirm send**, which calls `POST .../open` then `POST .../send` (no body) in sequence. `open` + `send` now
  just mean "the student confirmed sending this line to the TA's inbox in margin"; the human checkpoint is that
  press. The sections above that describe the email are kept for reference only. Proposal for the backend
  owner: the email drafting in the escalation agent (draft, mailto, `.eml`) can be removed, and `open` can stop
  writing a draft.
- **Status `denied`** (new): `sent` → `resolved` (approved) | `denied` (the TA kept the verdict). `ta_note`
  holds the TA's note (`null` when the TA approved without one; always set on `denied`). A denied escalation stays as history after a re-check, like a resolved one.
  The line keeps its status and hints, so the student can keep working on it; the frontend does not offer
  "I'm still stuck" again on a line whose TA answer is `denied`.
- **TA inbox**: `GET /ta/escalations` also lists `denied` escalations (so: sent, resolved, denied, stale). The
  frontend shows them in two tabs: Open (`sent`) and Closed (`resolved`, `denied`, `stale`).
- **Endpoint** `POST /ta/escalations/{eid}/deny`, below. Body `{"note": "...", "hint": "..."}`: `note`
  (why the verdict stands) is required; `hint` (something for the student to think about) is optional (a string,
  or omitted).
- **Escalation field `ta_hint`** (see "Escalation"): the TA's optional hint when denying, `null` otherwise.

- **Override `note` is optional.** Approving a step needs no comment: an empty or missing `note` on
  `POST /ta/escalations/{eid}/override` gives `ta_note` `null` and the line's reason exactly
  "Accepted by your TA.". (The frontend may stop sending "This step is fine." for an empty note.)
- **Offline sending (frontend only, no API change).** The frontend queues **Confirm send** on the student's
  laptop while it is offline (a demo switch simulates this) and replays `open` + `send` for each queued question,
  in order, once it is back online. A `409`/`404` on replay drops that question (its `detail` is shown).

---

## Endpoints

### POST /sessions

Start a session. **Frontend calls it** when the student submits a photo, or types their lines.

**Photo:** `multipart/form-data` with
- `images`: one or more PNG or JPEG files, in page order (repeat the field). At most 6, 10 MB each.
- `context` (optional): the definitions the question gives, e.g. `T(1) = 1, T(n) = T(⌈n/3⌉) + 1`.
- `claim` (optional): what is to be proved, e.g. `T(n) ≤ 2 log₂ n for all n ≥ 2`.
- `title` (optional), `student_id` (optional, default `"local"`).

→ `201` Session in state `reading`. The vision agent runs in the background; stream `/events` or poll
`GET /sessions/{id}` until `awaiting_confirmation`. If the photo cannot be read the session still goes to
`awaiting_confirmation`, with one flagged line and a `message` asking the student to type the lines.

**Typed:** `application/json`
```json
{"lines": ["Base case n = 2: ...", "Let n ≥ 2 and ..."], "context": "...", "claim": "...", "title": "", "student_id": "local"}
```
→ `201` Session in state `awaiting_confirmation` (typed lines are confirmed like photo lines).

Errors: `400` no images / no lines, or a line (or `context`, `claim`, `title`) that is not a string; `413` an
image over 10 MB or more than 6 images (`{"detail": "Please upload at most 6 photos."}`); `415` not an image.

Mocks: `post_sessions_photo.json` (reading), `get_session_awaiting_confirmation.json`.

### GET /sessions/{id}

The whole session. **Frontend calls it** on page load, to poll while an agent runs (every 2 s is fine), and
after the TA has acted (the student "resumes").

Errors: `404`.

Mocks: `get_session_reading.json`, `get_session_awaiting_confirmation.json`, `get_session_checking.json`,
`get_session_done.json`, `get_session_failed.json`, `get_session_resumed.json`.

### GET /sessions/{id}/events

Server-sent events (`text/event-stream`) about the agents working on this session. **Frontend calls it** with
`new EventSource(url)` straight after `POST /sessions` and `POST /lines`, to show live progress.

Each event is one unnamed SSE message (use `onmessage`), with an `id:` line (the event's `seq`) and a JSON
`data:` line:

```
id: 7
data: {"seq": 7, "state": "formalising", "agent": "lean", "phase": "heartbeat", "message": "Turning your lines into Lean...", "seconds": 42.0}
```

| Field | Meaning |
| --- | --- |
| `seq` | A number that increases with every event of a session, also across a backend restart (it is large, e.g. `28667203024`: do not assume it starts at 1). The `id:` line carries the same number. Reconnecting with `Last-Event-ID` (EventSource does this) or `?after=<seq>` skips events already seen. |
| `state` | The session state when the event was sent. |
| `agent` | `supervisor`, `vision`, `lean`, `checker`, `tutor`, `escalation` or `memory`. |
| `phase` | `start` (an agent began), `heartbeat` (still running, every 3 s), `end` (finished), `decision` (the supervisor chose what to do next; `message` says what and why), `error` (an agent failed; `message` is student-safe), `finished` (the session is at rest; **call `close()`**, or the browser reconnects). |
| `message` | One sentence for the progress display. |
| `seconds` | Seconds since this agent's action started (0 for `decision`/`finished`). |

While a run is going, the stream replays **the current run's** events from its start (never an earlier run's:
after photo → confirm, the stream starts with the check run's first event, not the reading run's `finished`), then
follows live ones, and ends with exactly one `finished` once the run is over. Connecting to a session at rest
(`awaiting_confirmation`, `done` or `failed`, nothing running) gives exactly one fresh `finished` event, with its
own id. So: open a new `EventSource` after each `POST /sessions` and `POST /lines`, and close it on `finished`.
A comment line (`: keepalive`) is sent when nothing else has been sent for a few seconds.

Example: `frontend/mocks/api/events_example.txt`.

### POST /sessions/{id}/lines

The student's confirmed lines. **This is the confirm checkpoint**: the check starts only here. **Frontend calls
it** when the student presses "Check my proof" on the confirm screen, and when they edit lines and re-check.

```json
{"lines": [{"text": "Base case n = 2: ...", "unreadable": false}, {"text": "Then T(n+1) = ...", "unreadable": false}]}
```

Lines are numbered 1..N in the order given; the student may edit, add or delete lines. `flag`s are not sent
back: confirming is the student's answer to them. `"unreadable": true` keeps a line in place without checking it.

→ `202` Session in state `formalising`. Stream `/events` or poll until `done` or `failed`. A re-check clears
the previous result, hints, and offers or drafts not yet sent; a sent escalation becomes `stale`; a resolved one
is kept as history.

A hint, stuck, dispute, open or TA override that was already in progress when the student re-checks is refused
with `409` ("This proof is being checked again. Please wait for the new result.") rather than applied to the
new check.

Errors: `400` no lines or an empty line that is not marked unreadable; `409` while a hint or an email draft is
being written for this session (a model hint can take minutes: wait for it), or while `reading`, `formalising` or
`checking`.

Mock: `post_lines.json`.

### POST /sessions/{id}/steps/{n}/hint

Reveal the next hint for line `n`. **Frontend calls it** when the student presses "Give me a hint" (and
"Another hint"). The first call writes the 3-hint ladder: instant with template hints, 20 to 150 s with the
model (the request stays open that long); later calls are instant. While the ladder is being written the
session's `progress` is the tutor's event ("Writing hints for this line...") and `GET /events` streams it
(`tutor` `start`, `heartbeat`s, `end`, then `finished`), so show a spinner on that line. Other requests, on this
session and others, are not held up.

Body: none. → `200` Session; `result.steps[n-1].hints` has one more hint.

Errors: `404` no such line; `409` session not `done`, the line has no hints (see "Step": plainly verified,
assumption, note, unreadable, translation_failed), all 3 are already shown, or the proof is being re-checked.

Mocks: `post_hint_1.json`, `post_hint_2.json`, `post_hint_3.json`.

### POST /sessions/{id}/steps/{n}/stuck

"I'm still stuck." **Frontend calls it** from the line's hint panel; show the button once all 3 hints are
revealed (before that the backend answers but creates no offer).

Body: none. → `200` Session. If the escalation rule fires, `escalations` has a new offer for this line
(trigger `hints_exhausted`): show "Ask your TA about this line?" with an Open button.

On a `verified` line that rests on another (non-empty `depends_on`) there is no offer: the line itself is valid.
The response's `notice` points the student to the line it rests on: "Line 6 is a valid step, but it rests on
line 5, which has a problem. Work on line 5 first: its hints, and asking your TA, are there." Show the notice and
link to that line. (A dispute on such a line does create an offer.) Mock: `post_stuck_resting.json`.

Errors: `404`, `409` session not `done`.

Mock: `post_stuck.json`.

### POST /sessions/{id}/steps/{n}/dispute

"I think this line is right." **Frontend calls it** from any line's menu, with the student's reason.

```json
{"message": "k = 1 only happens when n = 2, and I checked T(3) separately."}
```
→ `200` Session with a new offer (trigger `student_dispute`, `student_message` set).

Errors: `404`, `409` session not `done`.

Mock: `post_dispute.json`.

### POST /sessions/{id}/escalations/{eid}/open

(The frontend now calls `open` then `send` together when the student presses Confirm send, and ignores the
draft. See "No email; TA deny".)

Open an offer. **This writes the email draft**, so the student reads it before anything can be sent. **Frontend
calls it** when the student presses Open on an offer. Calling it again returns the same draft.

Body: none. → `200` Escalation with `status: "opened"` and `draft` set.

Errors: `404`; `503` if no draft could be written (rare: there is a template fallback).

Mock: `post_escalation_open.json`.

### PUT /sessions/{id}/escalations/{eid}

(No longer used by the frontend: there is no email to edit. See "No email; TA deny".)

Save the student's edits. **Frontend calls it** when the student edits the draft (on blur or on "Save").

```json
{"subject": "...", "body": "...", "to": "ta@example.ac.uk"}
```
All fields optional. → `200` Escalation.

Errors: `404`; `409` not opened yet, or already sent.

Mock: `put_escalation.json`.

### POST /sessions/{id}/escalations/{eid}/send

(The frontend sends no body and ignores `to`, `mailto` and `eml`: the line goes to the TA's inbox in margin.)

Hand the reviewed draft to the student's mail app. **Frontend calls it** when the student presses Send; then
open `mailto` (`window.location.href = mailto`) and offer `eml` as a download.

Body: optional `{"to": "..."}`. → `200` Escalation with `status: "sent"`, `mailto` and `eml`. The TA inbox
lists it from now on.

`to` may be a bare address or `TA Name <ta@uni.ac.uk>`; it may be empty (the student fills it in in their mail
app). `eml` is UTF-8 text exactly as the email library wrote it: headers may be encoded (`=?utf-8?b?...?=`) and a
body with very long lines may be quoted-printable or base64. Save it as-is (e.g. a `Blob` with type
`message/rfc822`, file name `question.eml`); do not parse or re-encode it.

Errors: `400` the address is not an email address (`detail`: "That does not look like an email address. Please
check the To field."; the escalation stays `opened`); `404`; `409` **not opened yet** (the student has not seen
the draft); `503` the email could not be prepared (safe to retry).

Mock: `post_escalation_send.json`.

### GET /ta/escalations

The TA inbox: every sent, resolved, denied or stale escalation, newest first. **Frontend calls it** on the TA screen.
For a `stale` item `student_line` is `""` and `status_of_step` is `null` (the student has changed the proof).

→ `200`
```json
{"escalations": [{"id": "e-7b21d0aa", "session_id": "s-3f9a2c1e", "student_id": "local", "title": "...",
  "step": 5, "student_line": "...", "status_of_step": "missing_condition", "trigger": "hints_exhausted",
  "status": "sent", "updated_at": "..."}]}
```

Mock: `get_ta_escalations.json`.

### GET /ta/escalations/{eid}

Everything the TA needs to judge one line, internal detail included (the Lean statement and Lean's message).
Never shown to the student. **Frontend calls it** when the TA opens an inbox item.

→ `200`
```json
{"escalation": <Escalation>, "session_id": "...", "title": "...", "context": "...", "claim": "...",
 "steps": [<step>, ...], "view": {"step": 5, "student_line": "...", "readback": "...", "status": "...",
 "reason": "...", "counterexample": "...", "passes_with": "...", "depends_on": [], "lean": "...",
 "lean_message": "...", "tactic": null, "hints_revealed": ["...", "...", "..."]}}
```
`steps` is the student's whole result, for context.

Errors: `404` no such escalation, or one the student has not sent (the TA never sees an unsent draft); `409`
the student has changed the proof since sending it (`stale`, or a resolved one from an earlier check).

Mock: `get_ta_escalation.json`.

### POST /ta/escalations/{eid}/override

The TA accepts the line. **Frontend calls it** when the TA presses "Approve", with an optional note (empty → the
note may be left out).

```json
{"note": "k = 1 only for n = 2, and T(3) = 2 ≤ 2 log₂ 3 holds. Fine, but say so in the proof."}
```
→ `200` the same shape as `GET /ta/escalations/{eid}`, updated: the escalation is `resolved`, the line is
`verified` with reason "Accepted by your TA: <note>", its revealed hints are cleared, it is removed from other
lines' `depends_on` (their reasons are rewritten), and `proved_under` is recomputed. No Lean run. The student's
session shows this on its next `GET`.

The accepted line's `counterexample`, `passes_with` and `depends_on` are cleared (the TA has judged the line
as a whole).

With no note (no body, `{}`, `null` or blank) the line's reason is exactly "Accepted by your TA." and `ta_note`
is `null`.

Unsent offers (`offered`, `opened`) on lines the override fixed (a problem before, plainly verified now, e.g. a
line that rested on the accepted one) are dropped, as a re-check would drop them. Sent escalations are kept, and
so is an offer on a line that was fine all along.

Errors: `404` no such escalation; `409` the escalation has not been sent yet (offered or opened), is already
decided (`resolved` or `denied`), is `stale`, or the student is re-checking the proof right now.

Mocks: `post_ta_override.json`, then `get_session_resumed.json` (the student's view afterwards).

### POST /ta/escalations/{eid}/deny

The TA keeps margin's verdict. **Frontend calls it** when the TA presses "Deny" with a reason (required) and,
optionally, a hint.

```json
{"note": "Line 5 uses the hypothesis at k = 1 when n = 2, where it does not hold.", "hint": "What is k when n = 2?"}
```
`hint` is optional: a string, or omitted (the frontend omits it when the TA leaves it empty). Missing, `null` or
blank gives `ta_hint: null`.

→ `200` the same shape as `GET /ta/escalations/{eid}`, updated: the escalation is `denied` with `ta_note` set and
`ta_hint` set to the hint (`null` if none was given).
The step is unchanged (status, reason, counterexample, `passes_with`, `depends_on`) and its revealed hints are
kept. No Lean run. The student's session shows the denied escalation (with the note) on its next `GET`, and the
TA inbox keeps listing it.

Errors (as for override): `400` **empty note** (an empty `hint` is fine); `404` no such escalation; `409` the escalation has not been sent
yet (offered or opened), is already decided (resolved or denied), is `stale`, or the student is re-checking the
proof right now. Override on a `denied` escalation is also a `409`.

A denied escalation stays as history after a re-check, like a resolved one, and the inbox keeps listing it
(its `GET /ta/escalations/{eid}` then answers `409`, as for a resolved one from an earlier check).

Mocks: `post_ta_deny.json`, then `get_session_denied.json` (the student's session with the denied escalation,
its note and hint).

### GET /sessions/{id}/log

The run log: every turn of the supervisor (what it observed, what it decided and why, which agent it ran, the
outcome) and every agent action the student or TA caused. **Frontend calls it** for the observability panel.

→ `200`
```json
{
  "session_id": "s-3f9a2c1e",
  "entries": [
    {"seq": 3, "at": "2026-11-29T09:15:02Z", "run": 2, "turn": 1, "by": "supervisor",
     "observed": "8 lines confirmed, no formalisation yet; budget 0/12 actions, 0 s of 600",
     "decision": "formalise", "why": "lines are confirmed and nothing is formalised yet",
     "agent": "lean", "action": "formalise(8 lines)", "outcome": "ok", "source": "model",
     "seconds": 71.4, "model_calls": 1, "tokens": 1204, "retries": 0, "critic_rejections": 0,
     "cache_hits": 0, "lean_runs": 1, "message": "8 steps formalised"}
  ],
  "totals": {"lean": {"actions": 1, "seconds": 71.4, "model_calls": 1, "tokens": 1204, "retries": 0,
             "critic_rejections": 0, "cache_hits": 0, "lean_runs": 1, "fallbacks": 0}},
  "budget": {"actions_used": 3, "actions_max": 12, "seconds_used": 98.3, "seconds_max": 600}
}
```

| Entry field | Meaning |
| --- | --- |
| `run` / `turn` | Which supervisor run (each `POST /lines` starts one) and which turn of its loop. `turn` is `null` for actions the student or TA caused. |
| `by` | `supervisor`, `student` (hint, stuck, dispute, open, send) or `ta` (override). |
| `observed` | What the supervisor saw before deciding (one line). |
| `decision`, `why` | What it chose to do and the rule that chose it. Decisions: `read`, `formalise`, `reformalise`, `golden`, `check`, `remember`, `offer_escalation`, `wait_for_student`, `finish`, `stop_budget`, `fail`, and for student/TA actions `confirm`, `hint`, `stuck`, `dispute`, `open`, `send`, `override`. |
| `agent`, `action` | Which agent ran, and the call. `null` when the decision needs no agent (e.g. `wait_for_student`). |
| `outcome` | `ok`, `fallback` (a deterministic fallback was used), `error` (failed; the session shows a safe message), `timeout`, `skipped`. |
| `source` | Where the answer came from: `model`, `template`, `golden`, `fallback`, `code`, or `null`. |
| `seconds`, `model_calls`, `tokens`, `retries`, `critic_rejections`, `cache_hits`, `lean_runs` | Cost of the action. `retries` = extra model calls inside the agent (e.g. Lean repairs). |
| `message` | One line on the result, for the panel. Safe to show: on a failure it names the kind and the error class (e.g. `"error: NotImplementedError"`, `"timeout: TimeoutError"`), never the error text, Lean output or a stack trace. The raw text is kept only in the backend's own `runlog.jsonl`. A `formalise` entry starts with "golden hit:" when the Lean agent answered from the golden store (no model call); a `golden` entry ("golden fallback: ...") means the supervisor used the store after the Lean agent failed. A `hint` entry written by the model names the critic's rejections by category only (e.g. "1 critic rejection(s): attempt 1: new_maths"), never the rejected hints, which may contain the fix. |

`totals` sums the entries per agent; its keys are agent names (`vision`, `lean`, `checker`, `memory`, `tutor`,
`escalation`), present only for agents that ran. Mock: `get_session_log.json`.

### GET /students/{student_id}/patterns

The "Pattern spotted" message also arrives live: right after a check, the event stream carries a `memory` event
with `phase: "end"` and the same message (e.g. "Pattern spotted: this is the 2nd time a hypothesis was used outside
the range it covers."), before `finished`. The patterns endpoint is the place to read it any time later.

Memory: which kinds of mistake this student makes. **Frontend calls it** on the results view (a "Pattern
spotted" card) and on a profile panel.

→ `200`
```json
{
  "student_id": "local",
  "mistake_counts": {"hypothesis_out_of_range": 2},
  "patterns": [{"mistake_type": "hypothesis_out_of_range", "label": "Using a hypothesis outside its range",
    "count": 2, "spotted": true,
    "message": "Pattern spotted: this is the 2nd time a hypothesis was used outside the range it covers.",
    "practice_questions": ["...", "..."]}],
  "hints_used_total": 3,
  "ladders_started": 1
}
```
`spotted` is true from 2 occurrences on; show `message` and the practice questions only then. Unknown student:
`200` with empty counts.

Mock: `get_student_patterns.json`.

### POST /check

Typed lines in, check result out, in one call (no photo, no confirm screen: the typed lines are the
confirmation). **Frontend calls it** only for a quick check or a demo fallback; the normal flow is sessions.

```json
{"lines": ["...", "..."], "context": "...", "claim": "...", "student_id": "local"}
```
→ `200` Check result (see above) plus `"session_id"`, so hints and escalation work on it afterwards.
Takes as long as the whole check: about 20 s for a proof in the golden store, several minutes live (see "Timings
to expect"). `503` with a safe message if the check could not be done.

Mock: `frontend/mocks/week3_proof.json`.

### GET /health

```json
{"ok": true, "model_url": "http://172.17.0.1:11434", "lean": "ready", "lean_warm": true, "warm_up_seconds": 3.4,
 "lean_error": null, "golden": true, "hints_mode": "template"}
```
For checking the backend is up, and that Lean works. The server warms Lean up in the background when it starts
(one trivial Lean run, which must come back clean):

| `lean` | Meaning |
| --- | --- |
| `warming` | still running (about 25 s on a cold machine); the first check is slower until it is `ready` |
| `ready` | Lean works; `warm_up_seconds` says how long the warm-up took |
| `failed` | Lean does not work (a broken or missing Lean folder): checks will fail. `lean_error` names the error class; the details are in `runlog.jsonl` |
| `off` | no warm-up was run (a test app) |

`lean_warm` is `true` only for `ready`. `golden` and `hints_mode` say how the server was started (`MARGIN_GOLDEN`,
`MARGIN_HINTS`).

### Running the demo from a clean start

Sessions, mistake counts ("Pattern spotted") and the TA inbox persist in `MARGIN_DATA_DIR` (default
`backend/data/`), so rehearsals show up in the demo. Before the demo either start the server on a fresh folder:

```
cd backend && MARGIN_DATA_DIR=$(mktemp -d) MARGIN_GOLDEN=1 MARGIN_HINTS=template MARGIN_LEAN_DIR=<repo>/lean \
    .venv/bin/uvicorn main:app --port 8000
```
or empty the current one, with the server stopped: `cd backend && .venv/bin/python tools/reset_demo.py` (it
removes only `sessions/`, `profiles.json` and `runlog.jsonl`, and refuses a folder that is not margin's).

---

## The demo story (what the mocks show)

The mocks are the real responses of one run of the real backend (`backend/tools/make_mocks.py`: golden demo proof,
template hints, the real checker, tutor and escalation). That run types the lines rather than reading a photo, so
four things are made by hand from real responses: `post_sessions_photo.json` and `get_session_reading.json` (the
typed session put in the `reading` state, with no lines yet and a progress event); the one flagged line in
`get_session_awaiting_confirmation.json` (line 3, added by hand); and `get_session_failed.json` (the confirmed
session with the check-failed message). Every session mock says `"source": "photo"` to tell the photo story. Ids,
times and the run log's seconds are from the real run.

1. `POST /sessions` with a photo → `post_sessions_photo.json` (`reading`), `get_session_reading.json`.
2. → `get_session_awaiting_confirmation.json`: 8 lines; line 3 is flagged (read as `T(n)` where the lines
   around it use `T(n+1)`; this flag is added by hand, see above).
3. The student fixes line 3 and confirms: `POST /lines` → `post_lines.json` (`formalising`), then
   `get_session_checking.json`, then `get_session_done.json`: line 5 `missing_condition` (`n >= 3`,
   counterexample at `n = 2`), line 6 `verified` with `depends_on: [5]`, `proved_under: ["n >= 3"]`.
4. Hints on line 5, one at a time: `post_hint_1.json`, `post_hint_2.json`, `post_hint_3.json`.
5. Still stuck: `post_stuck.json` (an offer). (A dispute instead would give `post_dispute.json`.)
6. Open the offer: `post_escalation_open.json` (the draft). Edit: `put_escalation.json`. Send:
   `post_escalation_send.json`.
7. TA: `get_ta_escalations.json`, `get_ta_escalation.json`, `post_ta_override.json`. Or the TA keeps the
   verdict on the dispute about line 5 (the second session): `post_ta_deny.json`, then the student's session
   `get_session_denied.json` (the denied escalation, with the TA's note and hint; line 5 unchanged).
8. The student's session afterwards: `get_session_resumed.json`. Line 5 accepted by the TA, line 6 plainly
   verified, `proved_under: []`.
9. Any time: `get_session_log.json`, `get_student_patterns.json`, `events_example.txt`.
10. Other states: `post_stuck_resting.json` ("still stuck" on line 6, which rests on line 5: a `notice`, no offer);
    `get_session_no_model.json` (one full stop off the golden demo and no model: `failed` with a clear message);
    `get_session_fixed.json` (the corrected 9-line proof: every line holds, `proved_under: []`), when the golden
    store has it.
   `get_session_failed.json` shows the `failed` state.
