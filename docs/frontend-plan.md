# Frontend plan

How the frontend is built, and the work to do, in order. Read `frontend/CLAUDE.md` (the handoff) and
`docs/api.md` (the contract) first; if this plan disagrees with either, they win.

## Goals, in the order the judges weigh them

1. **UX (15%) and presentation (10%)**: the demo story must feel calm and obvious: upload → confirm →
   results → hint → TA → resume → fixed. Every wait of minutes must still feel alive.
2. **"Help someone think, not think for them"**: hints revealed one at a time, the readback next to each line,
   and the student owns every decision (confirming lines, sending the email).
3. **Agents visible**: progress events, the budget and the run log make the supervisor and the agents readable
   (observability, human-in-the-loop).
4. **Offline**: no CDN fonts, no remote assets, nothing fetched except `localhost:8000`.

## Architecture

### Stack

Keep what is there: Vite 8, React 19, TypeScript, pnpm. **No new runtime dependencies** unless one saves real
time. That means no router (a 30-line hash router is enough), no state library (one hook per session), no CSS
framework (plain CSS with custom properties) and no maths renderer (the lines are plain Unicode maths). Fewer
dependencies mean fewer Windows/devcontainer surprises and nothing that can reach the network during the demo.
Optional dev dependency: `vitest` for the few logic tests below.

### Layout

```
frontend/src/
  main.tsx                 entry
  App.tsx                  shell: header, route switch, dev scenario bar (mocks only)
  router.ts                hash routes + navigate()
  styles/                  tokens.css (colours, spacing, status colours), base.css, components.css
  api/
    types.ts               every type from docs/api.md (Session, Step, Line, Escalation, ProgressEvent,
                           CheckResult, TaInboxItem, TaEscalationDetail, RunLog, Patterns, Health)
    client.ts              the MarginApi interface + pick(VITE_USE_MOCKS) → httpApi | mockApi
    http.ts                fetch implementation; ApiError {status, detail}; 422 → generic message
    mock.ts                scripted fake backend built from frontend/mocks/api/*
    events.ts              subscribeProgress(id, onEvent): EventSource (real) | replay events_example.txt (mock)
                           | polling fallback; closes on phase 'finished'
  hooks/
    useSession.ts          load, hold, replace-on-response, follow progress, refetch on finished
    useAsyncAction.ts      busy/error state for one button; maps 409/400 detail to a toast
  lib/
    format.ts              ">=" → "≥", "!=" → "≠"; relative times; seconds → "1 min 20 s"
    status.ts              status → label, colour, icon, "has hints?"; the "rests on line K" variant
    download.ts            saveEml(eml) → Blob('message/rfc822') download as question.eml
  screens/
    StartScreen.tsx        photo upload (≤6 PNG/JPEG, ≤10 MB) or typed lines; context, claim, title
    ProgressScreen.tsx     reading / formalising / checking: live message, agent timeline, budget, elapsed
    ConfirmScreen.tsx      editable lines, flags highlighted, "can't read this" toggle, add/delete/reorder lines
    ResultsScreen.tsx      summary banner + one StepRow per line + escalations + pattern card
    TaInboxScreen.tsx      list of sent / resolved / stale escalations
    TaEscalationScreen.tsx one line in full (Lean detail allowed here only) + override with required note
  components/
    StepRow.tsx            status badge, student line, readback, reason, counterexample, passes_with,
                           depends_on links, actions (hint / stuck / dispute)
    HintLadder.tsx         revealed hints, "Another hint (n left)", spinner while the ladder is written,
                           "I'm still stuck" after three
    DisputeDialog.tsx      "I think this line is right" + reason
    EscalationCard.tsx     offered → opened (draft editor) → sent (mailto + .eml) → resolved / stale
    SummaryBanner.tsx      from reaches_claim + proved_under ("reaches its goal, but only for n ≥ 3")
    PatternCard.tsx        "Pattern spotted" + practice questions (only when spotted)
    ObservabilityPanel.tsx GET /log: per-agent totals, the supervisor's turns (observed → decision → why)
    StatusBadge.tsx, Toast.tsx, Spinner.tsx, ErrorBanner.tsx
```

### Routes (hash, so a refresh and a shared link work with no server config)

| Route | Screen |
| --- | --- |
| `#/` | StartScreen |
| `#/s/:sessionId` | picks a screen from `session.state`: `reading`/`formalising`/`checking` → Progress, `awaiting_confirmation` → Confirm, `done` → Results, `failed` → Confirm with the `message` banner |
| `#/s/:sessionId/log` | Observability panel (also openable as a drawer from Results) |
| `#/ta` | TA inbox |
| `#/ta/:escalationId` | TA view of one line |

The session id in the URL is the only client-side persistence. The backend keeps sessions across restarts, so
reloading `#/s/:id` resumes anywhere. Keep the last session id in `localStorage` for a "continue" link on the
start screen.

### Data flow

- **The server is the source of truth.** Every student `POST`/`PUT` returns the whole `Session`; `useSession`
  replaces its copy. Escalation calls return an `Escalation`, which is merged into `session.escalations` by id.
  No optimistic updates: actions are fast, except the first hint (spinner on that line).
- **Progress**: after `POST /sessions` and `POST /lines` (and the first hint when the model writes hints), open
  `subscribeProgress`. Show each event's `message`; on `finished`, close and `GET` the session. If
  `EventSource` errors twice, fall back to polling `GET /sessions/{id}` every 2 s and showing
  `progress.message`. Never assume `seq` starts at 1.
- **`notice`** (only on the response to an action) → a toast next to the line, with a link to the line it
  names. Never stored.
- **Errors**: `ApiError.detail` is safe to show as is. 409 → toast with the detail, then refetch the session
  (the state probably moved on). 422 → "Something went wrong sending that. Please try again." Network down →
  "Can't reach margin on this laptop" banner with a retry.

### The mock backend (`api/mock.ts`)

The mocks are one story, so the fake backend is a small script over them, not a static file server. It keeps
an in-memory "current session" and moves through the files:

| Call | Mock behaviour |
| --- | --- |
| `createSession` | return `post_sessions_photo.json` (typed: same, but skip to awaiting confirmation); after ~3 s of replayed events → `get_session_awaiting_confirmation.json` |
| `confirmLines` | `post_lines.json` → replay `events_example.txt` (compressed to ~5 s) → `get_session_done.json`. If the lines match the corrected proof → `get_session_fixed.json` |
| `hint(5)` | `post_hint_1/2/3.json` by count; a fourth → `ApiError(409)` |
| `hint(n≠5)` | synthesised from the step (three generic hints) so every hintable row can be clicked |
| `stuck(5)` / `stuck(6)` | `post_stuck.json` / `post_stuck_resting.json` |
| `dispute(n)` | `post_dispute.json` |
| `open` / `put` / `send` | `post_escalation_open.json` / `put_escalation.json` (merged with the edits) / `post_escalation_send.json`; `send` before `open` → 409 |
| TA calls | `get_ta_escalations.json`, `get_ta_escalation.json`, `post_ta_override.json` (empty note → 400) |
| `getSession` after an override | `get_session_resumed.json` |
| log / patterns | `get_session_log.json`, `get_student_patterns.json` |

Plus a **dev scenario bar** (mocks only, hidden in the real build) to jump straight to any state: reading,
confirm, checking, done, failed, no-model, resumed, fixed, TA inbox. It is how every screen gets built and
demoed without clicking through the whole story, and it doubles as a demo fallback if the backend dies.

Mock JSON is loaded with `import.meta.glob('../../mocks/api/*.json')` and `events_example.txt` with `?raw`.
Never edit the mock files: they are generated by `backend/tools/make_mocks.py`.

## Rules the UI must follow (from the handoff, restated as checks)

- [ ] Nothing is checked before the confirm screen, typed lines included.
- [ ] `readback` shown next to every line in Results.
- [ ] `verified` + non-empty `depends_on` = its own look: the verified colour, muted, "rests on line K", with a link.
- [ ] Hints one at a time; `3 - hints.length` left; "I'm still stuck" only after three; a 4th request is never sent.
- [ ] Hint buttons only on `false`, `missing_condition`, `not_justified`, and verified-with-`depends_on`.
- [ ] `notice` from stuck → toast + link to the line.
- [ ] Send is disabled until the offer is opened; after send: `window.location.href = mailto` and a `.eml`
      download saved byte-for-byte.
- [ ] TA override button disabled while the note is empty.
- [ ] No raw Lean on any student screen; `view.lean`, `view.lean_message` and `view.tactic` only in the TA view.
- [ ] `failed` and no-model: show `message`, keep the lines, offer Check again.
- [ ] `stale` escalation greyed out: "You changed this proof after asking".
- [ ] `>=` shown as ≥ and `!=` as ≠ in `passes_with` and `proved_under`.

## Status design

| Status | Label | Look |
| --- | --- | --- |
| `verified` | Holds | green tick; the reason names the kind of reasoning |
| `verified` + `depends_on` | Holds, but rests on line K | muted green, link icon, link to line K |
| `false` | Wrong | red; counterexample shown prominently |
| `missing_condition` | Only when n ≥ 3 | amber; `passes_with` + counterexample |
| `not_justified` | Needs a step | amber-outline; "add a step explaining why" |
| `assumption` | Your assumption | neutral grey |
| `note` | Note | de-emphasised, no badge colour |
| `unreadable` | Couldn't read | blue-grey; "retype this line" → back to Confirm |
| `translation_failed` | We couldn't check this | blue-grey; "our limitation, not your mistake" |

Colour is never the only signal: each status also has an icon and a word (accessibility, and the projector).

## Parallel build (how we actually do it)

Once the foundation exists, the screens only touch their own files, so they can be built at the same time.

**Step 1: foundation (one agent, serial, about 30 min).** Phase 0, plus everything agents would otherwise fight over:
`api/types.ts`, the full `MarginApi` interface with **both** implementations (`http.ts` and the complete scripted
`mock.ts`), `events.ts`, `useSession`, `useAsyncAction`, `lib/*`, `styles/tokens.css`, shared atoms
(StatusBadge, Toast, Spinner, ErrorBanner), the router and `App.tsx` already wired to **stub** screens and
components (each stub exports the final name and props). After this, `pnpm build` passes.

**Step 2: five agents in parallel, each owning only its own files.**

| Agent | Owns | Done when (on mocks) |
| --- | --- | --- |
| A · Start + progress | `StartScreen`, `ProgressScreen` | upload/typed → live progress → lands on Confirm |
| B · Confirm + results | `ConfirmScreen`, `ResultsScreen`, `StepRow`, `SummaryBanner` | every status + rests-on state, re-check loop |
| C · Learning loop | `HintLadder`, `DisputeDialog`, `EscalationCard` | hints 1→3, stuck/notice, dispute, open → edit → send → .eml |
| D · TA side | `TaInboxScreen`, `TaEscalationScreen` | inbox → line → override → student sees resumed |
| E · Agents visible | `ObservabilityPanel`, `PatternCard` | log totals + supervisor turns, pattern card |

Rules for every agent: never edit a file it does not own (it reports a needed change to `api/`, `lib/` or
`styles/` instead of making it); keep the stub's props; `pnpm build` must pass for its own files.

**Step 3: integration (serial, about 30 min).** Merge, click through the whole demo story on mocks, fix
seams, then run against the real backend.

## Work, in order

Each phase ends with something demoable on mocks. Cut from the bottom, in the order the root `CLAUDE.md` gives:
observability → patterns → polish. Never cut: confirm, results with readback, hints, TA escalation and override.

### Phase 0 · Foundations (≈1.5 h)
1. `api/types.ts` from `docs/api.md` (the handoff types + TA, log, patterns, health shapes).
2. `api/client.ts` interface, `http.ts` with `ApiError`, `mock.ts` skeleton returning the static mocks.
3. `router.ts`, `App.tsx` shell, `styles/tokens.css` with the status palette.
4. `useSession` + `useAsyncAction`; `lib/format.ts`, `lib/status.ts`.
5. A test that loads every mock and runs it through runtime type guards, so a regenerated mock that changes
   shape fails loudly.
6. Delete the old `checkProof` / `week3_proof.json` usage.

### Phase 1 · Core student flow (≈3 h): **the demo's spine**
7. StartScreen: drag-and-drop photos with thumbnails and page order, or a "type your lines" textarea (one line
   per line); context and claim fields prefilled with the demo question via a "use the example" link.
8. Progress: `events.ts` (EventSource + mock replay + polling fallback); ProgressScreen with the current message,
   a per-agent timeline (vision → lean → checker → memory), elapsed time and budget. Copy that sets the
   expectation ("this can take a few minutes").
9. ConfirmScreen: editable lines, flag callouts, "can't read this" toggle, add/delete lines, "Check my proof"
   (blocked while any non-unreadable line is empty). `failed`/no-model banner variant.
10. ResultsScreen: SummaryBanner, StepRow for all eight statuses + the rests-on state, jump-links between lines,
    "Edit and re-check" back to Confirm.

### Phase 2 · Learning loop (≈2 h)
11. HintLadder: reveal one at a time, spinner for a slow first hint, hints left, "I'm still stuck".
12. Stuck → offer or `notice` toast; DisputeDialog.
13. EscalationCard: offer → Open → draft editor (to, subject, body; save on blur) → Send → mailto + `.eml`
    download → "sent" state; `stale` and `resolved` (shows `ta_note`) states.

### Phase 3 · TA side (≈1.5 h)
14. TaInboxScreen (status chips, stale items greyed).
15. TaEscalationScreen: the claim and context, the whole proof for context with the line highlighted, the
    readback, the verdict, the hints the student saw, the student's message, a collapsible "Lean detail"
    (statement, Lean message, tactic) and the override form with a required note.
16. Student side picks up the override: on refocus / a "Refresh" button, `GET` the session → resumed view.

### Phase 4 · Agents made visible (≈1.5 h)
17. ObservabilityPanel: per-agent totals (time, model calls, Lean runs, retries, critic rejections, golden
    hits), the supervisor's turns as a timeline (observed → decision → why → outcome), the budget bar.
18. PatternCard on Results + the live `memory` event as a toast after a check.

### Phase 5 · Demo hardening (≈1.5 h)
19. Dev scenario bar; every state reachable in one click.
20. Error and empty states: backend down, 409 race, 413/415 upload errors, no escalations, unknown student.
21. Polish: projector-friendly type sizes, keyboard focus, a reduced-motion check, a favicon and title.
22. Run against the real backend on Ella's laptop (`VITE_USE_MOCKS=false`), fix the differences, rehearse
    the script with Wi-Fi off.

## Open questions (not blockers)

- **Photo + typed in one session?** The API takes one or the other. The start screen offers both as tabs.
- **TA screen access**: same app at `#/ta`, linked from the footer. For the demo, a second browser window.
- **Line reordering on Confirm**: up/down buttons, no drag library.
- **The "fixed" moment**: `get_session_fixed.json` needs the corrected proof typed exactly; keep its lines in
  a dev-only "paste the corrected proof" button for the demo.

## Integration checklist (with Ella)

- [ ] `pnpm dev` against `MARGIN_GOLDEN=1` backend: the whole story end to end.
- [ ] CORS: the frontend must run on `http://localhost:5173` exactly.
- [ ] SSE through the real server: reconnect behaviour, `finished` closes the stream.
- [ ] A real photo upload (about 45 s/page): the progress screen holds up.
- [ ] Reset the demo data (`tools/reset_demo.py`) before rehearsing.
