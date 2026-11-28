# Backend plan: requirements for each part

Read `CLAUDE.md` first: it is the product brief. This file turns the backend half of it into requirements,
one section per part, so that each part can be built on its own branch at the same time.

## How the parts fit

```
photo(s) ──▶ 3 vision ──▶ lines ──▶ [student confirms] ──▶ 2 lean agent ──▶ ProofSpec ──▶ 1 checker ──▶ CheckResult
                                                                                             │
             6 supervisor + API + store + log + memory  ◀────────────────────────────────────┤
                                                                                             ▼
                                          5 escalation (TA email, override)  ◀──  4 tutor (hints on demand)
```

- Shared data shapes live in `backend/margin/schemas.py`. **Nobody edits that file on a feature branch.**
  If a part needs a change, it says so in its report and the orchestrator makes it.
- Each part owns its own module(s), tests and fixtures, listed in its section. Parts 1 to 5 are **pure
  functions**: no HTTP, no database, no global state. Part 6 owns sessions, storage and the API.
- The function signatures already in the stub modules are the contract. Add optional keyword arguments if
  needed; do not change or remove what is there.
- All model calls go through `margin.llm.chat`. All Lean runs go through `margin.lean_runner.run_lean`.

## Facts measured on this laptop (plan around them)

- **Lean:** one run with `import Mathlib` takes 3-4 s warm, about 25 s cold, and maps about 4 GB. The dev
  container is capped at 8 GB, so never run more than two Lean processes at once, and never one run per tactic.
- **One Lean file can check a whole proof.** Spike result: a single `theorem` whose body is a chain of
  `have hK : <statement> := by margin_auto`, where `margin_auto` is a macro
  `first | (norm_num [*]; done; trace "MARGIN:norm_num") | (ring; done; trace "MARGIN:ring") | (omega; trace ...) | ... | fail "MARGIN:none"`.
  `lake env lean --json` then gives one message per `have`: an `information` naming the tactic that closed it,
  or an `error` on that line. Lean carries on after a failed `have`, so later steps are still checked with the
  failed one assumed. An assumption is `have hK : <statement> := sorry`.
- **The demo finding works with this mechanism.** With `(ih : ∀ k, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k)`
  and `(hn : 2 ≤ n)`, the step `T ((n+1+2)/3) ≤ 2 * Real.logb 2 ↑((n+1+2)/3)` fails, and passes once
  `(hc : 3 ≤ n)` is added, using the cascade entry `(apply_assumption <;> omega; done; ...)`.
  ⌈m/3⌉ is written `(m + 2) / 3` in ℕ. Functions like `T` are binders with their defining facts as hypotheses
  (`(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m, 2 ≤ m → T m = T ((m + 2) / 3) + 1)`), not Lean definitions.
- **A false earlier step poisons later ones.** In the spike, a wrong line (`5k = 6k`) plus `1 ≤ k` let `simp_all`
  "prove" an unrelated false step by contradiction. The checker must guard against this (part 1).
- **Logs are hard.** Steps that need `Real.logb` monotonicity or log algebra were not closed by the generic
  cascade. Polynomial, integer and power steps were.
- **Text model (`qwen3:8b`):** about 8 tokens/s, 11 s to load. A reply of 500 tokens is about a minute.
- **Vision model (`qwen3-vl:2b`):** 18 s to load, 34 s for a first small image, and `"think": false` did not
  obviously stop it thinking. Handwriting accuracy is unknown.
- **The model server is one CPU shared by everyone.** Calls queue. Set `MARGIN_LLM_CACHE=1` while developing so
  an identical call is answered from disk, and never leave a loop hammering it.

## Sample data

- `backend/fixtures/transcriptions/*.json`: typed copies of ten real handwritten proofs, with where each one is
  in the notes and its known mistakes. `fc2_lgt_w3_q1iii` is **the demo proof** (the student's real working,
  with real mistakes). These are in git.
- `handwritten_notes/`: the original PDFs (private coursework, **ignored by git**, only on this laptop). Page
  images are made from them by part 3 into `handwritten_notes/test_set/`.
- Tests that need Lean, the model or the private images are marked `lean`, `model`, `images` (see
  `backend/pytest.ini`) and must skip cleanly when the thing is missing.

## Guardrails that apply to every part

- No cloud calls. No new system packages. No `pip install`: ask the orchestrator for a dependency.
- Model output is untrusted. Before any model-written text reaches Lean or Python it is validated in code
  (part 1 owns the validators; part 2 calls them).
- Students never see raw Lean output, Lean syntax, or a hint that contains the corrected line.
- Every model-backed function has a deterministic fallback, so the app still answers if the model is down or
  too slow. Results record which path was used (`source: "model" | "template" | "golden"`).

---

## Part 1: Checker (`margin/checker.py`, branch `feat/checker`)

`check_proof(spec: ProofSpec) -> CheckResult`. Deterministic code. No model calls.

**Requirements**

1. **Validate first.** `validate_spec(spec)` rejects anything that is not plain propositions and binders:
   no `#`, `import`, `open`, `:=`, `by`, `sorry`, `run_cmd`, `macro`, `elab`, `unsafe`, `IO`, newlines inside a
   statement, or unbalanced brackets. A step that fails validation becomes `translation_failed`, not a crash.
2. **Pass A, one Lean run:** build the have-chain file described above. `claim` steps use `margin_auto`,
   `assumption` steps are admitted, `note` steps and steps with `lean = None` are left out of the file.
   Map messages back to steps by line number. The tactic that closed a step is stored in `detail.tactic`.
3. **Cascade:** at least `norm_num [*]`, `ring`, `omega`, `linarith`, `nlinarith`, `simp_all`, `decide`,
   `positivity`, `field_simp` then `ring`, and applying a hypothesis then discharging its conditions with
   `omega`/`linarith`/`norm_num`. Order: cheap and specific first. Each entry must fully close the goal.
4. **Pass B, one more Lean run, only if needed.** One file of independent `example`s covering:
   - every failed step again with each **side condition** added as an extra hypothesis. Candidates come from the
     variables: for `nat`/`int` `v`: `v ≥ 1`, `v ≥ 2`, `v ≥ 3`, `v ≠ 0`; for `real` `v`: `v ≠ 0`, `v > 0`.
     Skip conditions the binders already give. Weakest passing condition wins → `missing_condition` with
     `passes_with` written like `n >= 3`.
   - **the poison guard:** every step that passed in pass A *after* a failed step is re-checked with the failed
     steps removed from its hypotheses. If it still passes, it is `verified`. If it only passes with the failed
     step assumed, it stays `verified` but `detail.depends_on_failed` lists that step and `reason` says
     "Follows from step K, which has a problem." A step that only passes because the hypotheses contradict each
     other must not be reported as plainly verified.
5. **Counterexample search (Python, no Lean):** evaluate `py` over small values of the variables (respecting
   `Variable.min` and the `py` of earlier assumptions) with a **safe evaluator**: parse with `ast`, allow only
   numbers, names, arithmetic, comparisons, boolean operators, and calls to a whitelist (`log2`, `log`, `sqrt`,
   `ceil`, `floor`, `abs`, `min`, `max`, `comb`, plus functions defined in `py_setup`, which is validated the
   same way and may be recursive). No attributes, imports, subscripts or comprehensions. Time-limited. Use a
   tolerance for real comparisons so rounding never produces a fake counterexample.
   - failed in Lean, no side condition passes, counterexample found → `false`, `counterexample` like `n = 2: ...`.
   - `missing_condition` steps also get a `counterexample` (a value that breaks the passing condition) if found.
   - failed in Lean, nothing else found → `not_justified`.
   - **Lean is the authority:** a numeric counterexample never overrides a step Lean verified. If that ever
     happens, log it loudly: it means the `py` and `lean` forms disagree.
6. **Reaches the claim:** if `spec.goal` is set, check it from all the steps (in pass A's file, as a final
   `have`). `CheckResult.reaches_claim` is the answer.
7. **`reason` for every step**, in words for a student, built from the status and tactic. Examples: norm_num →
   "Arithmetic."; ring → "Algebra: both sides expand to the same thing."; omega → "Integer arithmetic.";
   linarith/nlinarith → "Follows from the earlier lines by combining inequalities."; hypothesis → "Applies an
   earlier line, and its conditions hold."; assumption → "This is your assumption. It is taken as given.";
   note → "No claim to check on this line."; translation_failed → "We could not turn this line into something
   we can check. That is our limitation, not a mistake of yours."
8. At most 3 Lean runs per proof. Target: under 15 s warm for a 10-step proof.

**Fixtures and tests** (`fixtures/proofs/*.json` = hand-written `ProofSpec` plus expected status per step):

- `demo_q1iii`: the demo proof, formalised by hand from `fc2_lgt_w3_q1iii`, faithful to what the student
  wrote, mistakes included. **Must** give `missing_condition` with `passes_with: "n >= 3"` and a counterexample
  at `n = 2` on the line that applies the induction hypothesis.
- `sgt_w3_q2`, `triangular`, `hanoi`: every claim `verified`.
- `sgt1_theta`: the wrong line is `false` with a counterexample; the line after it is not plainly `verified`.
- `x_squared`: "x² = x ⇒ x = 1" → `missing_condition` with `x != 0` (write it as real `x`).
- A seeded-error variant of `sgt_w3_q2` (e.g. `5k` → `6k`) → `false`, and later lines are not poisoned.
- Unit tests for the validator and the safe evaluator, including attempts to break out of them.

**Stretch, time-boxed to an hour after everything above passes:** make the demo proof's log lines verify
(`Real.logb` monotonicity via `gcongr`/`Real.logb_le_logb_of_le`, `logb 2 2 = 1`, log of a product) by adding
targeted cascade entries. If they will not close, leave them `not_justified` and report exactly which ones.

**Out of scope:** hints, any model call, HTTP.

---

## Part 2: Lean agent (`margin/lean_agent.py`, branch `feat/lean-agent`)

`formalise(lines: list[Line], context: str = "") -> ProofSpec`. One call to `qwen3:8b` in the normal case.

**Requirements**

1. **Expand chains in code before the model sees anything.** A line that starts with a relation (`=`, `≤`, `≥`,
   `<`, `>`) continues the previous line: its left-hand side is the previous line's last expression. Give the
   model the expanded form ("½(3k²−k) + 3k+1 = ½(3k²−k+6k+2)"), keep the student's original text in
   `student_line`.
2. **One model call** returns, for the whole proof: binders, variables, `py_setup`, goal, and per line: `kind`
   (`claim` / `assumption` / `note`), `lean`, `py`, `readback`. Use Ollama structured output (`format` = a JSON
   schema) and a compact prompt with a notation cheat-sheet (ℕ vs ℝ casts, `(m + 2) / 3` for ⌈m/3⌉,
   `Real.logb 2 x`, functions as binders with defining facts) and two short worked examples. Keep the reply
   small: the model writes 8 tokens a second.
3. **Faithful, not helpful.** The formalisation states what the student wrote, including their mistakes. It
   never repairs the maths. An induction hypothesis is written as the student stated it; if the student gave
   no lower bound, do not invent one (the checker's side-condition search is what finds it).
4. **Compile check and repair.** Build a skeleton (every step `sorry`) and run Lean once. For statements that
   fail to elaborate, send one repair call containing only those statements and their errors. **At most 3 model
   calls in total.** A statement still failing after that gets `lean = None` (→ `translation_failed`). The
   student is never blamed for it.
5. **Validate** every model-written `lean`, `py`, `binders`, `py_setup` with the part 1 validators before use.
   (Until part 1 lands, code against `checker.validate_spec` and a local stand-in.)
6. **Golden store:** `fixtures/proofs/*.json` can hold a known-good `ProofSpec` for a known set of lines. When
   `MARGIN_GOLDEN=1` and the confirmed lines match a stored proof (after whitespace normalisation), return it
   with `source = "golden"` and no model call. This is the demo safety net and it must be visible in the log.
7. **Fallback:** if the model is unreachable or returns nothing usable, return a `ProofSpec` whose steps are all
   `translation_failed` (`lean = None`), not an exception.

**Evaluation (report the numbers honestly):** run on all ten `fixtures/transcriptions`. For each: did it
elaborate, how many model calls, seconds, and how many steps are faithful to the student's line (judge by
reading them, and by running the checker once part 1 is merged). Say plainly which proofs the 8B model cannot
formalise. Iterate on the prompt against the three clean polynomial proofs first, then the demo proof.

**Out of scope:** proving anything, hints, HTTP.

---

## Part 3: Vision agent (`margin/vision.py`, branch `feat/vision`)

`read_images(images: list[bytes]) -> Transcription`. Model: `qwen3-vl:2b`, sent with `keep_alive: 0`.

**Requirements**

1. **Build the test set first:** crop the pages named in `fixtures/transcriptions/*.json` from
   `handwritten_notes/` into `handwritten_notes/test_set/<id>/pageN.png` (use PyMuPDF from the scratch
   environment the orchestrator names; do not add it to `requirements.txt`). Look at each crop to check it
   contains the whole proof and nothing else. Correct the typed fixture if the crop shows it is wrong, and say so.
2. **Verbatim.** Transcribe exactly what is written, in plain Unicode maths. Never fix maths, never complete a
   line, never drop a line. Marker annotations in another colour are not the student's working: leave them out
   if the model can tell, otherwise flag the line.
3. **Flags.** A line gets a `flag` when (a) the model reports it is unsure, or (b) code heuristics fire:
   unbalanced brackets, characters outside the expected set, a symbol that disagrees with its neighbours (the
   brief's example: `T(n)` where the lines around it use `T(n+1)`), or a line far shorter or longer than the
   rest. Flags are for the student to resolve. The agent never resolves them itself.
4. **Speed and memory:** preprocess with Pillow (resize, greyscale, contrast). Find the image size and prompt
   that balance accuracy and time. Investigate why `"think": false` is not respected by this model and fix it if
   possible. Target: under 60 s per page once the model is loaded.
5. **Fallback:** on failure return a `Transcription` with one line flagged "could not read this image", so the
   student can type the lines in.

**Evaluation (report the numbers honestly):** for every test-set proof: seconds per page, and line-level and
character-level accuracy against the typed fixture. Try at least: whole page vs. page cut into horizontal
strips; two image sizes; two prompts. If the 2B model cannot read this handwriting well enough to be useful,
say so with examples: that decides whether the demo uses typed input. Do not pull other models.

**Out of scope:** interpreting the maths, HTTP.

---

## Part 4: Tutor and critic (`margin/tutor.py`, branch `feat/tutor`)

`make_hints(step, proof, profile=None) -> HintLadder` and `classify_mistake(step) -> str | None`.

**Requirements**

1. **Three hints, increasing:** (1) a nudge about where to look, (2) a pointer to the exact thing to check,
   (3) the evidence (the counterexample or the failing condition) and a question. **Never the corrected line
   and never the full fix** ("add a base case for n = 3" is a fix).
2. **One model call** (`qwen3:8b`, structured output, short) writes all three from the structured result: the
   student's line, readback, status, reason, counterexample, passes_with, and the two lines before it.
3. **Critic, in code:** reject a ladder if any hint contains: the `passes_with` condition presented as the
   thing to write; a rewritten version of the student's line (an equation or inequality that is not a quote of
   the student's line or of the counterexample); imperative fix phrases ("you should write", "replace", "add a
   base case", "the correct"); Lean syntax; or if there are not exactly three non-empty, distinct hints.
   On rejection regenerate, at most twice, then fall back. Count rejections in `critic_rejections`.
4. **Template fallback:** deterministic hints built from the structured result, one set per status
   (`false`, `missing_condition`, `not_justified`). Must itself pass the critic. Used when the model fails, is
   rejected three times, or `MARGIN_HINTS=template`.
5. **`classify_mistake`:** code, no model. At least: `hypothesis_out_of_range` (missing_condition on a step that
   applies an earlier hypothesis), `division_by_possible_zero` (missing_condition with `!= 0` or `> 0`),
   `arithmetic_slip` (false, on an equation), `wrong_inequality` (false, on an inequality), `unjustified_step`
   (not_justified). `None` for verified, assumption, note, unreadable, translation_failed.
6. **Adapt to the student:** if `profile` shows this mistake type has happened before, or the student usually
   uses all three hints, change approach: say it is a repeat ("you have met this before"), lead with a small
   concrete case to try by hand, keep the wording shorter. The choice is made in code and passed to the prompt.
7. **Practice questions:** `practice_questions(mistake_type) -> list[str]`, a small fixed bank (2 or 3 per
   type), no model call.

**Tests:** critic unit tests (good ladders pass; each kind of leak is caught); template hints for the demo
step, the `x_squared` step and a `false` step; a `model`-marked test that the live ladder for the demo step
passes the critic. Report hint quality with real examples, and seconds per ladder.

**Out of scope:** deciding when hints are shown, storing anything, HTTP.

---

## Part 5: Escalation and TA (`margin/escalation.py`, branch `feat/escalation`)

**Requirements**

1. **`should_escalate(step, hints_shown, still_stuck, disputed)`**: the rules, in code. Fires
   `not_justified_after_retries` when the step is `not_justified` or `translation_failed` (the Lean agent has
   already used its retries by then); `hints_exhausted` when `hints_shown >= 3 and still_stuck`;
   `student_dispute` when `disputed`. Never fires on verified, assumption or note steps unless disputed.
2. **`draft_email(escalation, proof, proof_title)`**: a short email from the student to the TA: which question,
   the student's line, what margin said (status and reason in plain words), the counterexample if any, the
   student's own message if they disputed, and what they are asking. One model call with a deterministic
   template fallback. No raw Lean, no blame, no invented facts: every maths expression in the email must come
   from the proof data (check this in code; fall back to the template if not).
3. **Nothing is sent.** The student reviews and edits the draft. "Send" means: hand back a `mailto:` link and
   an `.eml` text; delivery is the student's mail app. The app works with Wi-Fi off.
4. **`apply_override(proof, step, note)`**: returns a copy where that step is `verified`, `reason` is
   "Accepted by your TA: <note>", `detail.overridden_by = "ta"`, hints cleared. If that step was listed in
   another step's `depends_on_failed`, remove it there and fix that step's reason. Does not re-run Lean.
5. **TA view data:** `ta_view(proof, step) -> dict` with everything a TA needs to judge the step: student line,
   readback, status, reason, counterexample, and the internal detail (Lean statement and Lean message).

**Tests:** every trigger and non-trigger; the template email for the demo step; override, including the
dependent-step case; a `model`-marked test for the live draft. Report an example email.

**Out of scope:** storing escalations, HTTP, the TA screen itself.

---

## Part 6: Supervisor, API, storage, log, memory (branch `feat/supervisor-api`)

Owns `margin/supervisor.py`, `margin/store.py`, `margin/runlog.py`, `margin/memory.py`, `backend/main.py`,
`docs/api.md` and `frontend/mocks/`. Builds against the stubs of parts 1 to 5 using fakes, so it does not wait.

**Requirements**

1. **Contract first.** Before any code: design the HTTP API in `docs/api.md` and write a mock JSON file for
   every response into `frontend/mocks/`. Commit that on its own so the frontend can start. Keep the existing
   per-step format. Add the `note` status and the top-level `reaches_claim`. Proposed shape:
   - `POST /sessions` (multipart: one or more images, optional `context` text; or JSON `{lines: [...]}` for
     typed input) → `{session_id}`
   - `GET /sessions/{id}` → the whole session: state, lines with flags, check result, hints shown, escalations
   - `GET /sessions/{id}/events` → server-sent events: progress while agents run
   - `POST /sessions/{id}/lines` → the student's confirmed lines; starts formalise and check
   - `POST /sessions/{id}/steps/{n}/hint` → the next hint for that step
   - `POST /sessions/{id}/steps/{n}/stuck` and `/dispute` → may create an escalation with a draft email
   - `GET|PUT /sessions/{id}/escalations/{k}`, `POST .../send` → review, edit, hand over the email
   - `GET /ta/escalations`, `GET /ta/escalations/{k}`, `POST /ta/escalations/{k}/override`
   - `GET /sessions/{id}/log` → observability; `GET /students/{id}/patterns` → memory
   - `POST /check` stays: typed lines in, `CheckResult` out, synchronous.
2. **Supervisor = a real plan/act/observe loop with a step budget.** State machine:
   `reading → awaiting_confirmation → formalising → checking → done`, plus `failed`. Each turn the supervisor
   looks at the session state (observe), picks the next action in code (plan), runs one agent as a tool (act),
   and records all three in the run log. Budget: a maximum number of agent actions per run (default 12) and a
   wall-clock limit; when either runs out it stops cleanly, marks what is unfinished and offers escalation.
   Agents run in a worker thread so the API stays responsive; one run at a time (the model is one CPU).
3. **Human checkpoints are enforced in code:** checking cannot start until the lines are confirmed; an email
   cannot be marked sent until the student has opened the draft; an override needs a TA note.
4. **Storage:** SQLite (stdlib) in `config.DATA_DIR`. Sessions, results, hint reveals, escalations, profiles.
   Survives a restart: a session can be resumed after the TA overrides.
5. **Hints on demand:** the first request for a step's hints generates the ladder (part 4) and stores it; each
   request reveals one more. Reveals feed the profile (`hints_used_total`) and trigger rule 2 of part 5.
6. **Memory:** after each check, `classify_mistake` per failed step updates the profile. "Pattern spotted" when
   a mistake type reaches 2. `GET /students/{id}/patterns` returns counts, the pattern message, and practice
   questions from part 4.
7. **Run log and observability:** every agent action records agent, action, seconds, model tokens, retries,
   critic rejections, cache/golden hits, outcome. Kept per session and appended to a JSONL file.
   `GET /sessions/{id}/log` returns entries plus per-agent totals.
8. **Streaming:** server-sent events with small JSON events (`agent`, `phase`, `message`, `seconds`), using a
   plain `StreamingResponse`. A slow model call still emits a heartbeat every few seconds.
9. **Resilience:** if any agent raises, the session ends in a clear state with a student-safe message, never a
   stack trace. Uploads are size-limited and must be images.

**Tests:** the full flow with fake agents (typed lines → confirm → check → hint ×3 → stuck → escalation →
TA override → resume); budget exhaustion; checkpoint enforcement; restart persistence; SSE emits events.
After parts 1 to 5 merge: one end-to-end run on the demo proof with the real agents.

---

## Order and merging

1. `backend-foundation` (this plan, `schemas.py`, `llm.py`, `lean_runner.py`, stubs, fixtures).
2. Parts 1 to 6 start together, each on its own branch from the foundation.
3. Merge order into `backend-dev`: 1 checker → 2 lean agent → 4 tutor → 5 escalation → 3 vision → 6 supervisor.
4. Part 6 then swaps its fakes for the real agents and runs the end-to-end test on the demo proof.
5. `main` is only updated by the repo owner.
