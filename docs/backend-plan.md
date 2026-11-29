# Backend plan: requirements for each part

Read `CLAUDE.md` first: it is the product brief. This file turns the backend half of it into requirements,
one section per part, so each part can be built on its own branch at the same time. It has been through an
independent review; the review's fixes are folded in.

## How the parts fit

```
photo(s) ──▶ 3 vision ──▶ lines ──▶ [student confirms] ──▶ 2 lean agent ──▶ ProofSpec ──▶ 1 checker ──▶ CheckResult
                                                                                             │
             6 supervisor + API + store + log + memory  ◀────────────────────────────────────┤
                                                                                             ▼
                                          5 escalation (TA email, override)  ◀──  4 tutor (hints on demand)
```

- Shared data shapes live in `backend/margin/schemas.py`. **Nobody edits that file, `config.py`, `llm.py`,
  `lean_runner.py`, `locks.py` or `requirements.txt` on a feature branch.** If a part needs a change, it says so
  in its report and the orchestrator makes it.
- Each part owns the files listed in its section and touches no others. Parts 1 to 5 are **pure functions**:
  no HTTP, no storage, no global state. Part 6 owns sessions, storage and the API.
- The function signatures in the stub modules are the contract. Add optional keyword arguments if needed; do
  not change or remove what is there.
- All model calls go through `margin.llm.chat` (with a `role` from `llm.ROLES`). All Lean runs go through
  `margin.lean_runner.run_lean`, and every generated Lean file starts with `lean_runner.HEADER`.

## Rules every part follows

- **Numbering.** Confirmed lines are numbered 1..N. There is exactly one `StepSpec` per `Line` with
  `step == n`, and `check_proof` returns exactly one `StepResult` per `StepSpec`, in order. Nothing merges,
  splits or renumbers lines.
- **Judge what the student wrote.** Every line is checked as a step from the lines above it, as written. We
  never substitute a corrected line. A line that only holds because of an earlier problem line says so
  (`depends_on`). Where Lean itself finds the repair (a missing condition), that condition is reported and
  collected in `CheckResult.proved_under`.
- **Model output is untrusted.** Model-written Lean passes `margin.guard` before it reaches Lean. The model
  never writes Python.
- **Students never see** raw Lean output, Lean syntax, or a hint that contains the corrected line.
- **Every model-backed function has a deterministic fallback** and records which path it used
  (`source: "model" | "template" | "golden" | "fallback"`).
- No cloud calls. No new system packages. No `pip install`. Do not pull models.
- Tests that need Lean, the model or the private images are marked `lean`, `model`, `images` and skip cleanly
  when the thing is missing.

## Facts measured on this laptop (plan around them)

- **Lean:** one run with `import Mathlib` takes 3-4 s warm, about 25 s cold, and maps about 4 GB. The dev
  container is capped at 8 GB. `run_lean` holds a machine-wide slot so at most two run at once. Never one run
  per tactic or per step.
- **One Lean file can check a whole proof.** Spike: a single `theorem` whose body is a chain of
  `have hK : <statement> := by margin_auto`, where `margin_auto` is a macro
  `first | (norm_num [*]; done; trace "MARGIN:norm_num") | (ring; done; trace "MARGIN:ring") | (omega; trace ...) | ... | fail "MARGIN:none"`.
  `lake env lean --json` gives one message per `have`: an `information` naming the tactic that closed it, or
  an `error` on that line (whose text includes the pretty-printed goal). Lean carries on after a failed `have`
  with the failed one assumed. An assumption is `have hK : <statement> := sorry`.
- **The demo finding works.** With `(ih : ∀ k, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k)` and
  `(hn : 2 ≤ n)`, the step `(T ((n+1+2)/3) : ℝ) ≤ 2 * Real.logb 2 ↑((n+1+2)/3)` fails, and passes once
  `(hc : 3 ≤ n)` is added, via `(apply_assumption <;> omega; done; ...)`. ⌈m/3⌉ is `(m + 2) / 3` in ℕ.
  Functions like `T` are binders with their defining facts as hypotheses
  (`(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1)`), not Lean definitions.
- **If the hypothesis has no lower bound, the finding vanishes.** Formalised literally as the student's real
  page has it (`∀ k, k ≤ n → ...`), the same step is *verified*, and that hypothesis contradicts `T 1 = 1`.
- **A false earlier line poisons later ones.** A wrong line (`5k = 6k`) plus `1 ≤ k` let `simp_all` "prove" an
  unrelated false step by contradiction.
- **Logs are hard.** Steps needing `Real.logb` monotonicity or log algebra were not closed by the generic
  cascade. Polynomial, integer and power steps were.
- **Text model (`qwen3:8b`):** about 8 tokens/s, 11 s to load. 500 tokens of reply is about a minute.
- **Vision model (`qwen3-vl:2b`):** 18 s to load, 34 s for a first small image; `"think": false` did not
  obviously stop it thinking. Handwriting accuracy is unknown.
- **The model is one CPU.** `llm.chat` holds a machine-wide slot: calls queue. Set `MARGIN_LLM_CACHE=1` while
  developing so an identical call is answered from disk.

## Sample data and the demo

- `backend/fixtures/transcriptions/*.json`: typed copies of real handwritten proofs, with where each is in the
  notes and its known mistakes.
- **The demo proof is `demo_q1iii_tidy`**: 8 lines, with an expected result for every line in the file. It is
  the must-pass target for parts 1, 2, 4, 5 and 6. `fc2_lgt_w3_q1iii` is the student's real 20 lines of the
  same proof, with more mistakes: a stretch target, reported on honestly, not required to match anything.
- `backend/fixtures/proofs/<id>.json`: formalised proofs, **one fixed format**, written by part 1 and used by
  part 2 as its golden store:
  `{"id", "context", "claim", "lines": [...], "spec": <ProofSpec>, "expected": [{"step", "status", "passes_with"?, "depends_on"?}]}`
- `handwritten_notes/`: the original PDFs (private coursework, **ignored by git**, only on this laptop).
  Part 3 crops page images from them into `handwritten_notes/test_set/`.

---

## Part 1: Checker (branch `feat/checker`)

Owns `margin/checker.py`, `margin/guard.py`, `margin/numeric.py` (new), `fixtures/proofs/`, their tests.
`check_proof(spec) -> CheckResult`, `validate_spec(spec) -> dict[int, str]`, `reason_for(...) -> str`.
Deterministic code. No model calls.

**Build in this order; each stage is useful on its own.**

1. **Guard.** `validate_spec` runs `guard.validate_binders` / `validate_lean_prop` on the binders, the goal and
   every step. A step that fails becomes `translation_failed`; bad binders make every step
   `translation_failed`. Never a crash.
2. **Pass A, one Lean run.** `HEADER` + the `margin_auto` macro + the have-chain theorem. `claim` steps use
   `margin_auto`; `assumption` steps are admitted; `note`, `unreadable` and `lean = None` steps are left out of
   the file (statuses `note`, `unreadable`, `translation_failed`). Map messages to steps by line number. Keep
   every statement on one line so a parse error cannot swallow later steps; if Lean reports a parse error, fall
   back to one `example` per step.
3. **Cascade.** At least `norm_num [*]`, `ring`, `omega`, `linarith`, `nlinarith`, `simp_all`, `decide`,
   `positivity`, `field_simp` then `ring`, applying an earlier hypothesis and discharging its conditions
   (`hypothesis`), and cancelling a non-zero factor (`cancel`, needed for `x² = x ⇒ x = 1` given `x ≠ 0`).
   Cheap and specific first. Each entry must fully close the goal. Record the entry that closed each step in
   `detail.tactic` using the names in `schemas.TACTICS`, for pass B successes too.
4. **Pass B, one more Lean run, only if needed.** Independent `example`s, each under
   `set_option maxHeartbeats` small enough to keep the run short:
   - **Side conditions** for every failed step. Candidates per variable, in this fixed order:
     `v ≠ 0`, `v ≥ 1`, `v > 0`, `v ≥ 2`, `v ≥ 3` (drop duplicates for ℕ and anything the binders already give).
     First that passes → `missing_condition`, `passes_with` in the grammar `<var> <op> <int>` with op one of
     `>=`, `>`, `!=` (e.g. `n >= 3`, `x != 0`).
   - **Relation check** for a failed `=` step: does it hold as `≤` or `≥` (also under the side conditions)?
     If so the step is `false` (or `missing_condition` if only under a condition) and the reason says "this
     holds as ≤, not as =".
   - **Dependency check** for every step that passed in pass A after a problem step (failed, or an
     inconsistent assumption): re-check it with the problem steps removed from its hypotheses. Still passes →
     plainly `verified`. Passes only with them → `verified` with `depends_on = [K, ...]` and the reason
     "A valid step, but it rests on line K, which has a problem."
   - **Consistency check** for every assumption K: `example <binders> <earlier ok steps> (hK) : False := by margin_auto`.
     If it closes, the assumption contradicts what came before: status `false`, `detail.inconsistent = True`,
     reason "This assumption cannot hold: it contradicts the lines above." Later steps that used it get
     `depends_on` K by the dependency check.
   - **Reaches the claim:** `spec.goal` from all steps except `false` and `not_justified` ones
     (`missing_condition` steps stay in). `reaches_claim` is the result; `None` if there is no goal.
     `proved_under` = the `passes_with` of every `missing_condition` step, without duplicates.
5. **Numeric search (`numeric.py`).** For steps that failed in Lean:
   - **Python form.** Use `StepSpec.py` if the fixture gives one. Otherwise derive it in code from Lean's own
     pretty-printed goal in the pass A error (run with `set_option pp.numericTypes true` so literals carry
     their type and casts show as `↑`), following ℕ semantics exactly: `/` between naturals is floor division,
     `-` between naturals truncates at 0, `Real.logb b 0 = 0`. If the statement is outside what the translator
     handles, skip the search for that step. The same for functions in the binders: use `py_setup` if given,
     otherwise build an evaluator from binder facts of the shapes `F c = v` and `∀ m, cond → F m = expr`;
     otherwise skip.
   - **Safe evaluation.** `ast`-based, whitelist only: numbers, names, arithmetic, comparisons, boolean
     operators, calls to `log2`, `log`, `sqrt`, `ceil`, `floor`, `abs`, `min`, `max`, `comb` and the proof's own
     functions (`def`/`if`/`return` allowed in `py_setup` only). No attributes, imports, subscripts,
     comprehensions. Caps on exponent size, recursion depth and total steps; **no signals** (this runs in a
     worker thread). Tolerance on real comparisons so rounding never fakes a counterexample.
   - **Search.** Naturals/integers from `Variable.min` (or 0) up to about 60; reals over
     `{-2, -1, -0.5, 0, 0.5, 1, 2, 3}`. Candidate values must satisfy the binder hypotheses and the earlier
     lines that were verified or assumed.
   - **Outcome.** No side condition passed and a counterexample exists → `false`. A `missing_condition` step
     also gets a counterexample that breaks its condition, if one exists. Nothing found → `not_justified`.
     Format: `"n = 2: left side is 1, right side is 0"`.
   - **Lean is the authority.** If the search contradicts a step Lean verified, that step is not plainly
     verified: it rests on an inconsistent hypothesis. Run the consistency check on what it used.
6. **`reason_for`**, in words for a student, for every status. verified: norm_num → "Arithmetic."; ring →
   "Algebra: both sides expand to the same thing."; omega → "Integer arithmetic."; linarith/nlinarith →
   "Follows from the lines above by combining inequalities."; hypothesis → "Uses an earlier line, and its
   conditions hold."; log → "Log rules."; with `depends_on` → the "rests on line K" sentence.
   false → "This does not hold: at <case>, <expression> is <a> but <expression> is <b>." naming the first
   failing link of the line, plus "For every <var> we tried, <expression> is exactly <amount> more/less than
   <expression>." when the difference is a constant or a multiple of the variable (`checker.NamedFailure`);
   otherwise "This does not hold: <counterexample>." missing_condition → "This only holds when <passes_with>.
   For example it fails at <counterexample>." not_justified → "We could not confirm this follows from the
   lines above. Add a step explaining why." assumption → "This is your assumption. It is taken as given."
   note → "No claim to check on this line." unreadable → "This line could not be read."
   translation_failed → "We could not turn this line into something we can check. That is our limitation,
   not a mistake of yours."
7. At most 3 Lean runs per proof. Measure the demo proof and report the real time.

**Fixtures (`fixtures/proofs/`) and tests.** Each fixture has a hand-written `ProofSpec` and expected results.

- `demo_q1iii_tidy`: **must** match the `expected` table in its transcription fixture: line 5
  `missing_condition`, `passes_with: "n >= 3"`, counterexample at `n = 2`; `proved_under == ["n >= 3"]`. The
  hypothesis on line 2 is `∀ k, 2 ≤ k → k ≤ n → ...`. Lines 6 and 7 need logs: see stage 8.
- `sgt_w3_q2`, `triangular`, `hanoi`, `hanoi3`: every claim `verified`, no `depends_on`.
- `sgt1_theta`: the wrong line is `false` with a counterexample; the next line shows `depends_on`.
- `x_squared`: "x² = x ⇒ x = 1" over the reals → `missing_condition`, `x != 0`, counterexample `x = 0`.
- `sgt_w3_q2_slip`: `sgt_w3_q2` with `5k` changed to `6k` on one line → that line `false`; later lines either
  plainly verified or carrying `depends_on`; nothing is "verified" by contradiction.
- `literal_hypothesis`: the demo with the hypothesis written without its lower bound → the consistency check
  marks the assumption `false`/`inconsistent`.
- Unit tests for the guard and the safe evaluator, including attempts to break out of each.

8. **Log support, time-boxed to one hour after stages 1 to 7 pass.** Make lines 6 and 7 of the demo verify by
   adding targeted cascade entries (`Real.logb_le_logb_of_le`, `Nat.cast_div_le`, `Real.logb_self_eq_one`,
   log of a product or power, `gcongr`), traced as `log`. If they will not close in the time, leave them
   `not_justified` and report exactly what blocked each.
9. **Stretch:** a `ProofSpec` for the real 20-line proof (`fc2_lgt_w3_q1iii`) and a table of what the checker
   says about each line.

---

## Part 2: Lean agent (branch `feat/lean-agent`)

Owns `margin/lean_agent.py`, its prompt files and tests.
`formalise(lines, context="", claim="", *, only_steps=None, previous=None) -> ProofSpec`.

1. **Expand chains in code before the model sees anything.** A line starting with a relation (`=`, `≤`, `≥`,
   `<`, `>`) continues the previous line: its left side is the previous line's last expression. A line with
   several relations (`a = b = c`) is one step stating all of them (a conjunction). The model gets the expanded
   text; `student_line` keeps the original. Line count and numbering never change.
2. **Sort lines in code where possible.** Headings, "Q.E.D.", and pure prose with no relation are `note` and
   are not sent to the model. `Line.unreadable` → kind `unreadable`, not sent.
3. **One model call** (role `lean`) for the rest, with Ollama structured output and a tight `num_predict`. Per
   line: `kind`, `lean`, `readback` (at most about 15 words). Once per proof: `binders`, `variables`, `goal`,
   `goal_readback`. **The model does not write Python.** The prompt carries a short notation sheet (ℕ vs ℝ
   casts, `(m + 2) / 3` for ⌈m/3⌉, `Real.logb 2 x`, `Real.sqrt`, `Nat.choose`, functions as binders with
   defining facts, no `open`) and two short worked examples. Budget the reply: the model writes 8 tokens/s.
4. **Faithful, not helpful.** State what the student wrote, mistakes included. Never repair the maths. Two
   rules that are part of faithfulness:
   - A line that restates the theorem being proved is a `note` and supplies `goal`; it is never an `assumption`.
   - An induction hypothesis is the claim restricted to the student's range **and to the claim's own domain**:
     for a claim "for all n ≥ 2", "assume T(k) ≤ 2 log₂ k for all k ≤ n" means
     `∀ k, 2 ≤ k → k ≤ n → ...`. That is what the hypothesis says, not a correction.
   - `goal` is the conclusion of the inductive step under the binders, not the "for all n" statement.
5. **Compile check and repair.** One Lean run of `HEADER` + one top-level
   `example <binders> : <statement> := sorry` per step (so an error stays with its step). For statements that
   fail to elaborate, one repair call (role `lean_repair`) with only those statements and their errors.
   **At most 3 model calls in total.** Still failing → `lean = None`. The student is never blamed.
   A statement whose numbers differ from the student's line (it "corrected" a slip) goes to the same repair
   call, with the difference named ("where the line has `k² + 2k`, the statement has `k ^ 2 + 2 * k + 1`: it
   adds the number 1") and the instruction to keep the mistake. When such a repair is certain and Lean has
   already answered in this process (the server's warm-up), the first Lean run waits until after the repair,
   so Lean runs once on everything. The supervisor's one retry (`only_steps`) applies the same check.
6. **Guard** every model-written `binders`, `goal` and `lean` with `margin.guard` before any Lean run; a
   rejected statement goes to repair like an elaboration failure.
7. **Golden store.** When `config.GOLDEN` and the confirmed lines match the `lines` of a file in
   `fixtures/proofs/` (compare ignoring all whitespace, a hyphen counting as a minus sign), return its `spec` with `source = "golden"` and no
   model call. Until part 1 merges, write your own stand-in fixture for `sgt_w3_q2` in the fixed format.
8. **`only_steps` + `previous`:** re-formalise just those steps of an earlier spec in one call, keeping the
   rest. Used by the supervisor for its single retry of `translation_failed` steps.
9. **Fallback:** model unreachable or unusable → a `ProofSpec` with `source = "fallback"` whose claims all
   have `lean = None`. Not an exception.

**Evaluation (report real numbers).** Tune the prompt on `sgt_w3_q2`, `triangular`, `hanoi`, then
`demo_q1iii_tidy`. For those four: elaborated or not, model calls, seconds, tokens, and how many lines are
faithful (read them; list each unfaithful one). Then, if time allows, the other transcriptions. Say plainly
what the 8B model cannot formalise.

---

## Part 3: Vision agent (branch `feat/vision`)

Owns `margin/vision.py`, its tests, and `handwritten_notes/test_set/` (not in git).
`read_images(images: list[bytes]) -> Transcription`. Model `qwen3-vl:2b`, role `vision`, `keep_alive: 0`.

1. **Build the test set first.** Crop the pages named in `fixtures/transcriptions/*.json` from
   `handwritten_notes/` into `handwritten_notes/test_set/<id>/pageN.png`, using the PyMuPDF environment the
   orchestrator names (not `requirements.txt`). Look at every crop: whole proof, nothing else. If a crop shows
   the typed fixture is wrong, **report the correction; do not edit the fixtures** (parts 1 and 2 build on them).
2. **Verbatim.** Exactly what is written, in plain Unicode maths. Never fix maths, complete a line, or drop a
   line. Marker annotations in another colour are not the student's working: leave them out if the model can
   tell, otherwise flag the line.
3. **Flags.** `flag` is set when the model reports doubt, or code heuristics fire: unbalanced brackets,
   characters outside the expected set, a symbol that disagrees with its neighbours (the brief's example:
   `T(n)` where the lines around it use `T(n+1)`), a line far shorter or longer than the rest. Flags are for
   the student to resolve; the agent never resolves them.
4. **Speed.** Preprocess with Pillow. Find out why `"think": false` is not respected and fix it if you can
   (prompt switch, template, options) without pulling another model. Target: under 60 s per page once loaded.
5. **Fallback:** on any failure return a `Transcription` with `source = "fallback"` and one line flagged
   "could not read this image", so the student can type the lines.

**Evaluation (report real numbers).** Pick three proofs (`fc2_sgt_w3_q2`, `fc2_notes_w3_hanoi`,
`dst_lgt_w1_q2`) and compare: whole page vs. horizontal strips, two image sizes, two prompts. Then run the
best setting on the whole test set: seconds per page, and line and character accuracy against the typed
fixtures. If the 2B model cannot read this handwriting usefully, say so with examples: that decides whether
the demo uses typed input.

---

## Part 4: Tutor and critic (branch `feat/tutor`)

Owns `margin/tutor.py`, its tests.
`make_hints(step, proof, profile=None) -> HintLadder`, `classify_mistake(step)`, `practice_questions(type)`.

1. **Three hints, increasing:** (1) where to look, (2) the exact thing to check, (3) the evidence (the
   counterexample or the failing case) and a question. **Never the corrected line, never the full fix**
   ("add a base case for n = 3" is a fix).
2. **One model call** (role `tutor`, structured output, short) from the structured result: the student's
   line, readback, status, reason, counterexample, passes_with, depends_on, and the two lines before it.
3. **Critic, in code** (the brief's fallback is the main path). Reject a ladder if any hint: tells the student
   what to write ("you should write", "replace", "add a base case", "the correct", "change it to"); contains
   an equation or inequality that is not found in the proof's own lines, readbacks, reason or counterexample;
   contains Lean syntax; or if there are not exactly three non-empty, distinct hints. Quoting any line of the
   proof, the reason or the counterexample is allowed (the mock's "The hypothesis needs k ≥ 2" must pass).
   On rejection regenerate, at most twice, then use the template. Count rejections.
4. **Template hints:** deterministic, per status (`false`, `missing_condition`, `not_justified`), built from
   the structured result. Must pass the critic. Used when the model fails or is rejected three times, or when
   `config.HINTS_MODE == "template"`.
5. **`classify_mistake`:** code only, returning a `schemas.MistakeType` or `None`, by the definitions in
   `schemas.py` ("applies an earlier hypothesis" = `detail.tactic == "hypothesis"` in pass B, or a hypothesis
   mentioned in the readback).
6. **Adapt to the student** (decided in code, passed to the prompt and the template): if the profile shows
   this mistake type before, say it is a repeat and lead with a small case to try by hand; if the student
   usually takes all three hints (`hints_used_total / ladders_started` near 3), make hint 1 more concrete.
7. **`practice_questions`:** two or three fixed questions per mistake type.

**Tests:** critic (good ladders pass, each kind of leak is caught, the mock's hints pass); templates for the
demo step, the `x_squared` step and a `false` step; a `model` test that the live ladder for the demo step
passes the critic. Build your input `StepResult`s by hand from the demo's expected table. Report real example
ladders and seconds per ladder.

---

## Part 5: Escalation and TA (branch `feat/escalation`)

Owns `margin/escalation.py`, its tests.

1. **`should_escalate`:** `not_justified_after_retries` when the step is `not_justified` or
   `translation_failed`; `hints_exhausted` when `hints_shown >= 3 and still_stuck`; `student_dispute` when
   `disputed`. Never on verified, assumption, note or unreadable steps unless disputed. A trigger creates an
   **offer**; the draft is only written when the student opens it (part 6 enforces that).
2. **`draft_email`: template first.** A short email from the student to the TA: the question, the student's
   line, what margin said in plain words, the counterexample if any, the student's own message if they
   disputed, and what they are asking. The deterministic template is the default path and must be good. One
   optional model call (role `ta`) may polish the wording when `MARGIN_TA_EMAIL_MODE=model`; reject its output
   and keep the template if it adds any number or expression not in the proof data. No raw Lean, no blame.
3. **`handoff(draft, to)`** → `(mailto link, .eml text)`. Nothing is sent by the app; it works with Wi-Fi
   off. `to` defaults to `config.TA_EMAIL`, which may be empty.
4. **`apply_override(proof, step, note)`:** a copy where that step is `verified`, reason
   "Accepted by your TA: <note>", `detail.overridden_by = "ta"`, revealed hints cleared. Remove that step from
   every other step's `depends_on` and rebuild those reasons with `checker.reason_for` (until part 1 merges,
   call it through a small wrapper you can fake in tests). Recompute `proved_under`. Does not run Lean.
5. **`ta_view(proof, step) -> TAView`.**

**Tests:** every trigger and non-trigger; the template email for the demo step; `handoff` output is a valid
`mailto:` and parses as an email; override including the dependent-step case. Report an example email.

---

## Part 6: Supervisor, API, storage, log, memory (branch `feat/supervisor-api`)

Owns `margin/supervisor.py`, `margin/store.py`, `margin/runlog.py`, `margin/memory.py`, `backend/main.py`,
`docs/api.md`, `frontend/mocks/api/` (new, backend-owned) and `frontend/mocks/week3_proof.json`.
Builds against the stubs of parts 1 to 5 with fakes, so it does not wait for them.

1. **Contract first, as its own commit, before any code.** Design the HTTP API in `docs/api.md` and write one
   mock JSON file per response into `frontend/mocks/api/`. The frontend teammate builds from these, so they are
   pushed for review as soon as they exist. Keep the per-step format; add the `note` status, per-step
   `depends_on`, top-level `reaches_claim` and `proved_under`; `hints` means hints revealed so far. Proposed:
   - `POST /sessions` (multipart: images, plus `context` and `claim` text; or JSON `{lines, context, claim}`
     for typed input) → `{session_id}`
   - `GET /sessions/{id}` → the whole session: state, lines with flags, check result, escalations
   - `GET /sessions/{id}/events` → server-sent events while agents run
   - `POST /sessions/{id}/lines` → the student's confirmed lines (each may be marked unreadable); starts the check
   - `POST /sessions/{id}/steps/{n}/hint` → reveals the next hint for that step
   - `POST /sessions/{id}/steps/{n}/stuck`, `.../dispute` → may create an escalation offer
   - `GET|PUT /sessions/{id}/escalations/{k}` (opening it writes the draft), `POST .../send` → mailto + .eml
   - `GET /ta/escalations`, `GET /ta/escalations/{k}` (TAView), `POST /ta/escalations/{k}/override`
   - `GET /sessions/{id}/log` → run log; `GET /students/{id}/patterns` → memory
   - `POST /check` stays: typed lines (+ context, claim) in, check result out, synchronous.
2. **Supervisor: a plan/act/observe loop with a budget.** States
   `reading → awaiting_confirmation → formalising → checking → done`, plus `failed`. Each turn: read the
   session state (observe), choose the next action in code (plan), run one agent as a tool (act), log all
   three. It makes real decisions, each logged: re-formalise only the `translation_failed` steps once if budget
   remains; fall back to the golden store or to typed input on timeout or agent failure; stop and offer
   escalation when the budget runs out. Budget: at most 12 agent actions and a wall-clock limit (default 10
   minutes; a formalise call alone can take 2 to 4). Up to `MARGIN_MAX_RUNS` runs (default 2) go at once; a further one waits its turn.
3. **Human checkpoints enforced in code:** no check before the lines are confirmed; no "sent" before the
   student has opened the draft; a TA decision only on a sent escalation of the current check (a deny needs a
   note; an override's note is optional, decided 29 Nov).
4. **Storage:** one JSON file per session in `config.DATA_DIR`, plus one for student profiles. Survives a
   restart, so a session can resume after a TA override. The full hint ladder is stored here, never in
   `StepResult.hints`, which holds only revealed hints.
5. **Hints on demand:** the first request for a step builds the ladder (part 4) and stores it; each request
   reveals one more and updates the profile (`hints_used_total`, `ladders_started`).
6. **Memory (keep it small):** after each check, `classify_mistake` per problem step updates the profile.
   "Pattern spotted" when a type reaches 2. `GET /students/{id}/patterns` returns counts, the message and
   `practice_questions`.
7. **Run log:** each action records agent, action, seconds, tokens, model calls, retries, critic rejections,
   cache or golden hits, outcome. Per session, and appended to a JSONL file. `GET /sessions/{id}/log` returns
   the entries and a per-agent total.
8. **Streaming:** server-sent events (`agent`, `phase`, `message`, `seconds`) from a plain
   `StreamingResponse`, with a heartbeat every few seconds during slow calls.
9. **Resilience:** an agent that raises ends the session in a clear state with a student-safe message. Uploads
   are size-limited and must be images.

**Tests:** the whole flow with fake agents (typed lines → confirm → check → hint ×3 → stuck → offer → open
draft → send → TA override → resume); budget exhaustion; each checkpoint; restart persistence; SSE emits
events. After parts 1 to 5 merge: one end-to-end run on `demo_q1iii_tidy` with the real agents, and the mocks
regenerated from real output.

---

## Order and merging

1. `backend-foundation`: this plan, the shared modules, stubs, fixtures.
2. Parts 1 to 6 start together, each on its own branch from the foundation.
3. Each merges into `backend-dev` as soon as it is green; part 6's contract commit is pushed first.
4. Part 6 then swaps its fakes for the real agents and runs the end-to-end test on the demo proof.
5. `CLAUDE.md`'s "Current state" section is updated at that point. `main` is only updated by the repo owner.
