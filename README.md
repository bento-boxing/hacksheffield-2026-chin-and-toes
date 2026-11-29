# Proofread

Proofread checks your handwritten maths proofs line by line, offline, and gives hints, never answers.

Built at HackSheffield 11. In the code the project is still called by its working name, "margin" (the Python
package, the `MARGIN_*` settings and the documents in `docs/`).

## Inspiration

Handwritten proofs often contain mistakes that the person writing them cannot see, such as a case missed in an induction, a step that does not follow from the lines above it, or a term dropped in the algebra. Feedback tends to arrive late and rarely says which line went wrong, and asking a chatbot usually ends with the chatbot writing the whole proof for you.

## What it does

You photograph your handwritten proof and say what the question asked you to prove. Proofread reads it into numbered lines, which you confirm, and then checks every line with Lean, a proof assistant used by research mathematicians. It tells you which line fails and why, with a counterexample or the condition under which the line would hold, and it offers up to three hints that never include the corrected line. If you disagree with a verdict you can send that line to a teaching assistant. Everything runs on one laptop with the Wi-Fi off.

## How we built it

Lean 4 with mathlib does the checking. Two small open models run locally through Ollama: glm-ocr reads the handwriting and qwen3:8b translates each line into Lean. Neither model decides whether a line is correct, because that comes from ordinary code driving Lean. A supervisor written in plain Python runs these parts as agents with a step budget and a visible log. The backend is FastAPI and the frontend is React. We wrote most of the code with Claude Code.

## Challenges we ran into

Everything runs on a laptop CPU, so translating a short proof takes one to two minutes. The language model sometimes corrected the student's mistake while translating it, which made a wrong line come out as verified, so we added a check in code that rejects translations which change the line. Handwriting was the other weak point, since the reader gets about two lines in three exactly right on our own notes.

## Accomplishments that we're proud of

On a first-year induction proof Proofread finds a case that is easy to miss. It reports that line 5 only holds when n ≥ 3, gives n = 2 as the counterexample, and concludes that the proof only establishes the result for n ≥ 3. It also works on a photographed proof with nothing stored, going from image to verdict in under three minutes offline.

## What we learned

A small local model is enough when it is never asked to judge the mathematics. The human steps also mattered more than we expected, because a proof we ran without stating the question mostly could not be checked.

## What's next for Proofread

Reading the question from a photo of the problem sheet, supporting proofs by cases and big-O questions, testing on phone photos of paper, and packaging everything as one desktop app.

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
