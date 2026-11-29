# Proofread (code name "margin") — project brief

The app is shown to users as **Proofread** (renamed 29 Nov). The code, the Python package, the environment
variables (`MARGIN_*`) and these documents still say "margin": that is the same thing.

Hackathon project (HackSheffield 11, 24 hours, team of 2). Read this before making changes.

## What it is
A local-first tool that checks **handwritten maths proofs line by line**. A student photographs their working;
the app reads it, turns each line into a Lean 4 claim, checks every step, and tells the student exactly which
step fails and why, with a counterexample, using **hints, never the corrected proof**.
Everything runs **offline on one ordinary laptop** (no GPU, no cloud APIs). Coursework never leaves the device.

Demo story: a first-year proof by induction (see "Demo proof" below). Lean verifies most lines and flags one
line as "missing case: only valid when n ≥ 3", with the counterexample n = 2.

## Current state (Sunday 29 Nov, 4am): backend built and rehearsed, frontend to do
The backend half of the plan below is built, tested and reviewed, on branch `backend-dev` (`main` has an earlier
copy; the API and the mocks have the same shape on both).
The frontend is still the placeholder page. Update this section as things land.

What exists (details and requirements: `docs/backend-plan.md`; the HTTP contract: `docs/api.md`):
- `backend/margin/checker.py`: checks every line with Lean, assuming the lines above it as written. Verdicts,
  missing conditions with counterexamples, which earlier problem line a line rests on (`depends_on`), and what
  the proof establishes (`reaches_claim`, `proved_under`).
- `backend/margin/lean_agent.py`: confirmed lines → Lean statements with `qwen3:8b`, a compile check, up to two
  repairs. `MARGIN_GOLDEN=1` uses a stored formalisation for a known proof (`backend/fixtures/proofs/`).
- `backend/margin/vision.py`: photos → numbered lines with `glm-ocr` (the default since 29 Nov; `qwen3-vl:2b` and
  `qwen3.5:4b` also supported), flags for likely misreads, fallback to typed input.
- `backend/margin/tutor.py`: three hints per problem line, a code critic that rejects anything giving the fix
  away, deterministic template hints (the default), mistake types, practice questions.
- `backend/margin/escalation.py`: escalation rules, the email to the TA (template), mailto/.eml hand-over,
  TA override.
- `backend/margin/supervisor.py` + `backend/main.py`: sessions, the plan/act/observe loop with a budget, human
  checkpoints enforced in code, run log, memory, server-sent progress events. 18 endpoints.
- `frontend/mocks/api/`: one mock per API response, **generated from the real backend** by
  `backend/tools/make_mocks.py`. The frontend builds from these and `docs/api.md`.
- `frontend/`: still only the placeholder page. **Frontend work starts from `frontend/CLAUDE.md`**: the
  handoff, with the flow, the mock for each step, the types and the rules the UI must follow.

The demo proof is `backend/fixtures/transcriptions/demo_q1iii_tidy.json` (8 lines). Through the real API it
gives: line 5 "only holds when n ≥ 3", counterexample at n = 2; line 6 a valid step that rests on line 5; the
proof holds for n ≥ 3 only.

Measured on the demo laptop (CPU only), so plan around these:
- **Check:** about 17-21 s for the demo proof (two Lean runs) once Lean is warm; the server warms Lean at
  start (25 s cold). 49 s while the model was translating another proof. The short stored proofs take 4-33 s.
- **Formalise, live:** 2.5 to 3 minutes for 8 lines with `qwen3:8b`, plus up to two repairs. The 6-line live
  demo proof needs one model call of about 50 s; confirm to result took 127 s with stored proofs being checked
  alongside. With the stored formalisation it is instant.
- **Handwriting:** `glm-ocr` reads about 63% of lines exactly on full proofs from the test set (89% of
  characters), 25-60 s per page, and never "corrected" a student's mistake; its errors are character misreads
  (T read as π, O as 0, LHS as 2HS), most of which are now flagged on the confirm screen. Short, neat inductions
  read with 0-2 lines to fix. Only tested on clean digital-ink exports, not phone photos. The confirm step is
  essential; the main demo proofs use typed lines.
- **Photo to verdict, unedited (29 Nov, the ten cropped test proofs, definitions and claim typed in):** plain
  algebraic inductions work (two Hanoi proofs, triangular numbers, a 13-line sum bound: 41 of 42 verdicts right).
  Inductions with logs and ceilings mostly come back "could not translate" after 7-8 minutes, and the big-O, Θ
  and counting questions fail outright. A whole page instead of a crop doubles the lines read (half are not the
  proof). The two Hanoi crops match the stored proofs (spaces are ignored): about 25 s to read, 25 s to check.
- **Hints:** template hints are instant and better than the model's for the demo line. The model path takes
  12-40 s per attempt and is often rejected by the critic for working the answer out for the student.
- **RAM:** both models loaded together take about 8 GB; one Lean run maps about 4 GB.
- Lean is pinned to `v4.37.0-rc1` with a matching mathlib. **Don't run `lake update`**: it re-downloads several GB.

Run (inside the dev container):
```
cd backend && MARGIN_GOLDEN=1 .venv/bin/uvicorn main:app --port 8000
cd frontend && VITE_USE_MOCKS=false pnpm dev
cd backend && .venv/bin/python -m pytest -q -m "not model and not lean"    # fast tests
```
`MARGIN_GOLDEN=1` is the demo-safe setting: the stored demo proofs then need no model call. Hints are template
hints by default (decided 28 Nov: they are instant and better than the 8B model's); `MARGIN_HINTS=model` asks the
model first, with the critic checking its output.

### Demo plan (decided 29 Nov)
One proof is fully live, the rest are stored (their Lean statements are in `backend/fixtures/proofs/`; Lean still
checks them live). Two sessions run at once (`MARGIN_MAX_RUNS`), so the order is:
1. Photograph the handwritten live proof (`backend/fixtures/transcriptions/demo_live_odd_sum.json`: the sum of
   the first n odd numbers is n²), fix any misread on the confirm screen, press Check. The model takes 1 to 2
   minutes. **Write it exactly as in that file**: the model was rehearsed on that wording (6 runs, identical).
2. Meanwhile, show the stored proofs, typed exactly as in their files: `demo_q1iii_tidy` (line 5 only holds for
   n ≥ 3; hints, still stuck, email to the TA, TA override), `demo_q1iii_fixed` (the corrected proof, all
   verified), and if there is time `demo_consecutive_slip` / `demo_consecutive_fixed` (a dropped term: line 3
   false at n = 0) and `x_squared` / `demo_x_squared_fixed` (dividing by x needs x ≠ 0).
3. Go back to the live proof: every line verified.

A stored proof only matches if its lines are exactly as stored, with all spaces ignored and a keyboard hyphen counting as a minus sign (so a cleanly read
photo of a stored proof matches too). Anything else goes to the
model and waits behind the live proof. Nothing else may call the model while the live proof runs: keep template
hints. Proofs by cases are not supported: avoid them.

`cd backend && .venv/bin/python tools/rehearse_demo.py` runs this whole plan against a running server (typed
lines, no photo) and compares every result with what is expected; `tools/reset_demo.py` clears the data after.
Last run, 29 Nov 04:00: all as expected, lowest available memory 3.5 GB.

## What we're judged on (keep these in mind when choosing what to build)
- **Main track, theme "Off The Grid":** local-first, private, works with Wi-Fi off. Demo it with Wi-Fi off.
- **Reply "AI on Campus" track** (our priority): learning/assessment, judged on originality (30%), relevance (20%),
  industry application (20%), UX (15%), presentation (10%), security/resilience (5%). They want **real agents**:
  an orchestrator with a plan/act/observe loop and step budget, tools, memory, code-enforced guardrails, logging.
  Bonus marks: multi-agent roles, dynamic adaptation, human-in-the-loop (inspect/override/resume), observability.
  Their key question: "does it help someone think, or think for them?"

## Pipeline and agents
Agents are **roles with their own prompts and tools**, not separate models. All text agents share one model.

1. **Supervisor**: orchestrates the run, enforces a step budget, routes between agents, triggers escalation.
2. **Vision agent**: photo → numbered lines. Transcribes **verbatim and never corrects maths**. Flags unclear or
   suspicious lines (e.g. `T(n)` where neighbours use `T(n+1)`) for the student to decide. Never guesses.
3. **Student confirm step (human checkpoint)**: the student fixes or accepts each line before checking.
4. **Lean agent**: formalises the whole proof in **one model call** (theorem + each line as a `have hK`), plus a
   plain-English read-back of each step. Compiles; on a Lean *syntax/elaboration* error, feeds the error back and
   repairs, **max 3 attempts**. Never blames the student for a translation failure.
5. **Checker (deterministic code, not AI)**: checks each step **assuming the earlier steps hold**, so one mistake
   doesn't cascade. Tries tactics in order: `norm_num`, `ring`, `omega`, `linarith`, `nlinarith`, `simp`, `decide`.
   If all fail: retry with common side conditions (`n ≥ 1`, `n ≥ 3`, `n ≠ 0`, `x ≠ 0`, `x > 0`) → if one passes,
   status `missing_condition`. Then counterexample search (numeric evaluation in Python for small values) →
   `false` with the counterexample. Otherwise `not_justified`. Also check the last step actually reaches the claim.
6. **Tutor agent**: writes a **3-level hint ladder** from the structured result (nudge → pointer → show evidence).
   Adapts to the student: if they keep asking for more hints or repeat a mistake type, change approach.
7. **Critic agent**: rejects any hint that contains the corrected line or full fix; tutor regenerates.
8. **TA agent**: drafts an email to the TA/lecturer when an escalation trigger fires. The **student reviews and sends**.
   TA review screen lets the TA inspect a step, override the verdict ("this step is fine"), and the student resumes.

Escalation triggers (in code): a step stays `not_justified` after the Lean agent's retries; the student has used
all 3 hints and is still stuck; the student disputes a verdict.

Statuses (the only things students see; **never show raw Lean errors**):
`verified` (say which tactic/reason: algebra, log rules, integer arithmetic) · `false` (counterexample) ·
`missing_condition` (passes with condition X) · `not_justified` ("add a step") · `unreadable` (the handwriting
could not be read) · `translation_failed` (we could not turn the line into Lean; not the student's fault) ·
`assumption` (the student's hypothesis) · `note` (a heading or comment; nothing to check).

Memory: per-student record of mistake types (e.g. "hypothesis used outside its range", "divided by a variable that
could be 0") → "pattern spotted" + targeted practice questions.

Observability: log each agent's time, retries, and critic rejections; show a small panel in the UI.

## Models (via Ollama at `$MODEL_URL`)
- `qwen3-vl:2b`: vision agent. Send `"keep_alive": 0` so it unloads right after reading (RAM is tight).
- `qwen3:8b`: all text agents. Always send `"think": false` (thinking is far too slow on CPU). Fallback: `qwen3:4b`.
- Experiment: `qwen3.5:4b` (multimodal) could replace both. Only switch if it reads handwriting better.
- Keep model calls to a minimum: about 2 per proof (read, formalise) plus hints on demand. Lean does the proving.
- No prover models (too slow on CPU). No cloud APIs, ever.

## Hardware constraints
Demo runs on one Linux laptop: 16 GB RAM, CPU only. The dev container is capped at 8 GB; Ollama runs in its own
container. Stream progress to the UI (SSE or WebSocket) so slow steps still feel alive.

## Repo layout and ownership
- `backend/`: FastAPI (Python). Agents, checker, Lean runner, `POST /check`. Owner: Ella.
- `lean/`: Lean 4 + mathlib project used by the checker. Owner: Ella.
- `frontend/`: Vite + React + TS (pnpm). Owner: teammate (develops on Windows, natively, without the container).
  `VITE_USE_MOCKS=true` uses `frontend/mocks/*.json`; `false` calls `http://localhost:8000`.
- `docs/api.md`: the API contract. **Any change to the JSON format goes into `docs/api.md` and the mock files
  first, then the code.**

## Work split
Only Ella's laptop can run the backend, the models and Lean. The teammate works on Windows against the mocks, so
**the mock files are the interface between the two of us**.

**First, together:** agree the calls that are still undecided (read photo → lines, confirm lines → check, hints,
escalation) in `docs/api.md`, and write one mock file for each. Until those exist the frontend is guessing.

**Ella (backend, Lean), in order of risk.** The first three are unproven and the demo depends on them:
1. Checker on a hand-written Lean file for the demo proof, no model involved: the right status on all 8 lines,
   including `missing_condition` on line 5.
2. Lean agent: can `qwen3:8b` formalise the proof into that shape within 3 repair attempts?
3. Vision agent on a real photo (handwriting is untested so far).
4. Tutor hints, with a simple code check standing in for the critic.
5. Escalation triggers and the TA email draft.
6. Supervisor loop, logging, memory (last; these are the first things to cut).

If 2 or 3 fails, the fallback for the demo is typed input or a pre-confirmed transcription. Decide that early.

**Teammate (frontend, mocks only):**
- The screens: photo upload, the confirm-lines step, the results view with all eight statuses and the "rests on line K" state, the hint ladder
  revealed one hint at a time, dispute and email review, the TA override view, progress display.
- More mock files: one per status, plus the second demo proof (x² = x), so every state can be built without
  the backend.
- The pitch and the demo script (UX and presentation are 25% of the Reply marks and need no backend).

**Integration:** Ella is the integrator, because only her laptop runs the full app. The teammate pushes small and
often; Ella pulls and runs with `VITE_USE_MOCKS=false` each time one of her steps lands, starting as soon as
step 1 works. Don't leave the first end-to-end run until near the 8am freeze.

## Dev environment
- Ella works in the dev container (`.devcontainer/`, **read-only inside the container**; edit from the host and
  rebuild). `bash .devcontainer/post-create.sh` (re)installs dependencies and mathlib; safe to rerun.
- The teammate runs only the frontend on Windows: `cd frontend && pnpm install && pnpm dev`.
- Don't add system packages at runtime (no sudo). If one is needed, say so; it goes in the Dockerfile.

## Demo proof (FC2 Week 3, Q1 iii)
Claim: `T(n) ≤ 2 log₂ n` for all `n ≥ 2`, where `T(1) = 1`, `T(n) = T(⌈n/3⌉) + 1`.
Strong induction; line 5 applies the hypothesis at `k = ⌈(n+1)/3⌉`. When `n = 2`, `k = 1`, and
`T(1) = 1 > 0 = 2 log₂ 1`, so the step is only valid for `n ≥ 3` (missing base case). The claim itself still holds
(`T(3) = 2 ≤ 3.17`). Logs and ceilings are hard for Lean automation; it's fine to detect this case by numeric
evaluation of `T` and the bound for small `n`. Second demo idea: "x² = x ⇒ x = 1" (divides by x; missing `x ≠ 0`).
The expected result for this proof, all 8 lines, is in `frontend/mocks/week3_proof.json`.

## Priorities if short on time (cut in this order)
1. Observability panel 2. Memory / patterns 3. Critic agent (fall back to a simple code check)
4. The `qwen3.5` experiment.
Never cut: the confirm step, the Lean check, the missing-condition result, the TA escalation.
Features freeze at 8am Sunday; after that, only fix bugs on the demo proofs.
