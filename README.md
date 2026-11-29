# Proofread

Proofread checks your handwritten maths proofs line by line, offline, and gives hints, never answers.

Built at HackSheffield 11. In the code the project is still called by its working name, "margin" (the Python
package, the `MARGIN_*` settings and the documents in `docs/`).

## Inspiration

On a first-year maths module, students hand-write proofs every week, and the only person who can tell them which line went wrong is a tutor with a room full of other students to get round. That attention is the real barrier. Feedback comes back days later as a mark, the model solution takes a different route from yours, and a chatbot will write the whole proof for you, which short-circuits the thinking the exercise was set for. Students who cannot get to office hours or afford a private tutor go without. We wanted every student to have a patient checker for their own working that lives on their own laptop, needs no account or signal, and leaves the proof for them to finish.

## What it does

You photograph your handwritten proof and say what the question asked you to prove. Proofread reads it into numbered lines, which you confirm, and then checks every line with Lean, a proof assistant used by research mathematicians. It tells you which line fails and why, with a counterexample or the condition under which the line would hold, and it coaches you with up to three hints that never give the corrected line away. If you are still stuck or you disagree with a verdict, that one line goes to a teaching assistant, who can inspect the reasoning, overrule it or reply, and you carry on from there.

It is local-first in the strict sense of the theme. The photo, both models and the checking stay on your device, so it works with the Wi-Fi off, there is no service to go down the night before an exam, and your coursework is never uploaded anywhere.

## How we built it

Lean 4 with mathlib does the checking. Two small open models run locally through Ollama: glm-ocr reads the handwriting and qwen3:8b translates each line into Lean. Neither model decides whether a line is correct. The checking itself needs no AI at all, and the models are there so that a first-year does not have to learn Lean to use it.

A supervisor written in plain Python orchestrates six specialised agents (reader, translator, checker, tutor, TA helper and memory) in a plan, act and observe loop with a step budget, streaming progress to the browser and logging every decision. The guardrails are enforced in code: nothing is checked until the student confirms the lines, a translation that changes what the student wrote is rejected, and a hint that contains the fix is thrown away. The backend is FastAPI and the frontend is React. We wrote most of the code with Claude Code.

## Challenges we ran into

Everything runs on a laptop CPU, so translating a short proof takes one to two minutes. The language model sometimes corrected the student's mistake while translating it, which made a wrong line come out as verified, so we added a check in code that rejects translations which change the line. Handwriting was the other weak point, since the reader gets about two lines in three exactly right on our own notes, which is why the student always confirms what was read.

## Accomplishments that we're proud of

On a first-year induction proof Proofread finds a case that is easy to miss. It reports that line 5 only holds when n ≥ 3, gives n = 2 as the counterexample, and concludes that the proof only establishes the result for n ≥ 3. It also works on a photographed proof with nothing stored, going from image to verdict in under three minutes offline.

## What we learned

A small local model is enough when it is never asked to judge the mathematics, and that is also what lets the whole thing run on an ordinary laptop with no subscription. The human steps mattered more than we expected, because a proof we ran without stating the question mostly could not be checked.

## What's next for Proofread

Reading the question from a photo of the problem sheet, supporting proofs by cases and big-O questions, and testing on phone photos of paper. It currently needs a laptop with 16 GB of memory, so making it lighter is what would bring it to the students most likely to be left out.

---

## Run it

There are two ways to run Proofread. The first needs only Node and shows recorded data. The second is the real
thing and needs the dev container, Lean and the two models.

### 1. The interface on its own (any computer, no backend)

```
cd frontend
corepack pnpm install
corepack pnpm dev
```

Open http://localhost:5173. The interface runs against recorded responses from the real backend
(`frontend/mocks/`), so every screen works, but nothing is actually checked. A bar under the header lets you jump
to any state of the example proof.

### 2. The full app (the dev container)

**What you need:** Docker, VS Code with the Dev Containers extension, about 20 GB of disk, and
[Ollama](https://ollama.com) running on the host machine. It was built and tested on a laptop with 16 GB of RAM
and no graphics card.

**Step 1: get the two models** (on the host, once; about 8 GB):

```
ollama pull glm-ocr
ollama pull qwen3:8b
```

**Step 2: open the repository in the dev container** (VS Code: "Dev Containers: Reopen in Container"). The first
time, the container runs `.devcontainer/post-create.sh`, which installs the frontend packages, the backend's
Python packages (into `backend/.venv`) and Lean with a prebuilt mathlib. That download is several GB and takes a
while. The container expects Ollama at `http://172.17.0.1:11434` (set as `MODEL_URL`).

**Step 3: start the backend and the interface**, in two terminals inside the container:

```
cd backend && MARGIN_GOLDEN=1 .venv/bin/uvicorn main:app --port 8000
```

```
cd frontend && VITE_USE_MOCKS=false corepack pnpm dev --host 127.0.0.1
```

Open http://localhost:5173. Ports 5173 and 8000 both have to be forwarded to your machine (VS Code does this by
itself; check its Ports panel if the page says it cannot reach the checker).

- `MARGIN_GOLDEN=1` lets the proofs in `backend/fixtures/proofs/` use their stored translation into Lean, so they
  are checked in 10 to 50 seconds. Lean still checks them live. Any other proof is translated by the model, which
  takes one to two minutes.
- The backend warms Lean up when it starts. `http://localhost:8000/health` shows `"lean_warm": true` when it is
  ready (about 10 to 30 seconds).
- Do not run `lake update` in `lean/`: the Lean and mathlib versions are pinned, and updating re-downloads
  several GB.

**To try it:** on the "Type it" tab press "Use the example question" and then check the proof. Line 5 comes back
as "only holds when n ≥ 3". On the "Photo" tab the same link fills in the question for a handwritten proof that
the sum of the first n odd numbers is n².

### Check that it works

```
cd backend && .venv/bin/python smoke_lean.py           # Lean and mathlib can check a statement
cd backend && .venv/bin/python smoke_model.py          # the model at $MODEL_URL answers
cd backend && .venv/bin/python tools/rehearse_demo.py  # with the backend running: every demo proof, with timings
cd backend && .venv/bin/python tools/reset_demo.py     # with the backend stopped: clear sessions and the TA inbox
```

### Tests

```
cd backend && .venv/bin/python -m pytest -q -m "not model and not lean"   # about 860 tests, 20 seconds
cd backend && .venv/bin/python -m pytest -q -m "not model"                # adds the tests that run Lean (minutes)
cd frontend && corepack pnpm test
```

## Layout

| Folder | What |
| --- | --- |
| `frontend/` | The interface: Vite, React and TypeScript. `VITE_USE_MOCKS` (default `true`, in `frontend/.env`) chooses between the recorded responses and the backend at `http://localhost:8000`. |
| `backend/` | FastAPI. `margin/` holds the supervisor, the handwriting reader, the translator, the checker, the hints and the TA flow; `fixtures/proofs/` holds the stored translations. |
| `lean/` | The Lean 4 project with mathlib that the checker runs. |
| `docs/api.md` | The contract between the interface and the backend (18 endpoints). |
| `CLAUDE.md`, `frontend/CLAUDE.md` | The project brief and the frontend handoff, with the measured timings and the demo plan. |
