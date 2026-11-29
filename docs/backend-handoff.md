# Handoff to the backend: what the frontend needs

For Ella, from the frontend side. Written 29 Nov. The frontend is on branch `henri`, and it is built and tested on
the mocks only. The contract changes it needs are in `docs/api.md` under **"No email; TA deny"** (deny, the optional note and the mocks were built on 29 Nov: items 1 to 3 below are done); this
note puts them in order.

## 1. Run it against the real backend first

The frontend has never talked to the real backend:

```
git pull && git switch henri
cd backend && MARGIN_GOLDEN=1 .venv/bin/uvicorn main:app --port 8000
cd frontend && corepack pnpm install && VITE_USE_MOCKS=false corepack pnpm dev    # http://localhost:5173
```

(`corepack pnpm` works when pnpm isn't installed globally. CORS must allow exactly `http://localhost:5173`.)

Walk the demo: type the demo proof (the start screen has "Use the example question") → confirm → results → 3 hints
on line 5 → "I'm still stuck" → **Confirm send** → TA inbox (header) → approve. Things the mocks could not test:

- Server-sent events through the real server: reconnects, and `finished` closing the stream.
- A real photo upload (about 45 s a page) on the progress screen.
- 409s from `open` / `send` (the mocks never return one there).

## 2. Contract changes, in priority order

| # | Change | Why | Until it lands |
| --- | --- | --- | --- |
| 1 | **`POST /ta/escalations/{eid}/deny`** with body `{"note": "...", "hint": "..."}`. `note` is required; `hint` is optional. New escalation status `denied`, new field `ta_hint: string \| null`. The line keeps its verdict and hints. Errors as for override (400 empty note, 404, 409 not sent / already decided / stale / re-checking). Override on a denied escalation → 409. `GET /ta/escalations` lists denied items too. | The TA approves or denies the student's dispute. On deny, the student sees the TA's reason plus an optional hint. | On the real backend, Deny shows "Deny isn't available on this backend yet." |
| 2 | **Override `note` becomes optional.** An empty note gives `ta_note: null` and the reason "Accepted by your TA." | Approving should be one click. | The frontend sends "This step is fine." when the note is empty. |
| 3 | **Regenerate the mocks** after 1 and 2: `post_ta_deny.json`, and a session with a denied escalation (e.g. `get_session_denied.json`). | `frontend/src/api/mocks.test.ts` guards every mock's shape. | The mock backend (`frontend/src/api/mock.ts`) fakes deny in memory. |
| 4 | Optional: **`flag_severity: "unclear" \| "check" \| null`** on `Line`. | The confirm screen marks lines red (must retype) or amber (please check). Today red only covers `unreadable`, empty text and the reader's `[?]`, because `flag` text mixes serious and minor reasons. | The frontend reads `unreadable`, `text` and `flag` only. |

## 3. Email is gone from the product

The student no longer emails the TA. "Confirm send" puts the line and the student's reason in the TA inbox in
margin. Behind that button the frontend calls `open`, then `send` with no body. It no longer uses `draft`, `to`,
`mailto`, `eml` or `PUT /sessions/{id}/escalations/{eid}`.

You can remove the email drafting whenever convenient; nothing breaks if you leave it. Email is still mentioned in:

- `backend/margin/escalation.py`, `supervisor.py`, `store.py`, `schemas.py`, `config.py`
- `backend/tests/fakes.py`, `test_escalation.py`, `test_review_fixes.py`, `test_supervisor_api.py`
- the root `CLAUDE.md` (the TA agent "drafts an email"), and `docs/backend-plan.md`

The pitch is local-first: checking never needs a connection. Only the disputed line and the student's reason leave
the laptop, and only after Confirm send. While offline, the frontend stores the question on the laptop and sends it
when the connection is back (frontend only, no API change). There is a demo "offline" switch in the header pill.

## 4. Things to look at

- **The mock run log shows an error.** In `get_session_log.json` the `offer_escalation` entry has outcome `error`
  with the message "invalid: IndexError". The observability panel shows it as a red ✗, which the judges would see.
  Is it a real backend bug?
- **A dispute offer is left over after the TA accepts another line.** After the TA accepts line 5, a dispute offer
  on line 6 stays `offered` even though line 6 is now plainly verified. Should it go stale or be removed?
- **Ceiling brackets on the projector.** ⌈ ⌉ look like [ ] in the maths font. The frontend will pick a clearer font.
  Nothing for you to do.

## 5. Where things are

- `docs/frontend-plan.md`: the frontend architecture.
- `frontend/CLAUDE.md`: the flow and the UI rules, updated for no email and approve/deny.
- `frontend/src/api/`: types, the http client and the mock backend. **Any API change shows up here first.**
- The dev "MOCK" bar under the header jumps to any state. It only shows with `VITE_USE_MOCKS=true`.
