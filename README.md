# Proofread

Proofread checks your handwritten maths proofs line by line, offline, and gives hints, never answers.

Built at HackSheffield 11. In the code the project is still called by its working name, "margin" (the Python
package, the `MARGIN_*` settings and the documents in `docs/`).

## Inspiration

First-year maths students hand-write proofs every week, and usually the only person who can say which line went wrong is a tutor shared with a whole class. A chatbot will write the entire proof instead, which short-circuits the thinking the exercise was set for. We wanted every student to get line-by-line feedback on their own laptop, including those who cannot reach office hours or pay for a private tutor.

## What it does

You photograph your handwritten proof and tell Proofread what you were asked to prove. It reads the page into numbered lines for you to confirm, then checks each line with Lean, a proof assistant used by research mathematicians. A line that fails comes back with a counterexample and up to three hints that never give the corrected line away. If you disagree with a verdict, a teaching assistant can inspect that line and overrule it. Everything stays on your device, so it works with the Wi-Fi off and your coursework is never uploaded.

## How we built it

Lean 4 with mathlib does the checking, so the verdicts need no AI at all. Two small open models run locally through Ollama so that students do not have to write Lean: glm-ocr reads the handwriting and qwen3:8b translates each line. A supervisor in plain Python runs six specialised agents in a plan, act and observe loop with a step budget and a decision log. Guardrails are enforced in code, so nothing is checked before the student confirms the lines. We wrote most of the code with Claude Code, with FastAPI behind a React interface.

## Challenges we ran into

Everything runs on a laptop CPU, which means translating a short proof takes one to two minutes. The language model sometimes corrected the student's mistake while translating it, so we added a check that rejects translations which change the line.

## Accomplishments that we're proud of

On a first-year induction proof, Proofread reports that line 5 only holds when n ≥ 3 and gives n = 2 as the counterexample. It also takes a photographed proof with nothing stored from image to verdict in under three minutes offline.

## What we learned

A small local model is enough when it is never asked to judge the mathematics, which is what lets Proofread run on an ordinary laptop with no subscription.

## What's next for Proofread

We want to read the question from a photo of the problem sheet and to support proofs by cases. Proofread currently needs 16 GB of memory, so making it lighter would bring it to the students most likely to be left out.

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
[Ollama](https://ollama.com) running on the host machine. It was built and tested on a Linux laptop with 16 GB
of RAM and no graphics card. **On Windows, follow [Steps 1 to 3 as changed for Windows](#on-windows) below.**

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

### On Windows

The container is the same Linux container as above, so the app behaves the same. What changes is how you open it,
where Ollama is, and how much memory Docker gets. Set up this way on Windows 11 with Docker Desktop (WSL 2) and 16 GB of RAM.

**Before you start:** install the Ollama Windows app and pull the two models (Step 1 above, in PowerShell). Start
Docker Desktop and leave it running (closing its window is fine; quitting it stops the container). It does not
start by itself after a restart unless you turn on "Start Docker Desktop when you sign in".

**Step 2 on Windows: clone the repository into a container volume.** Do not use "Reopen in Container" on a
folder on the C: drive. Docker reads Windows folders slowly, so the first-time mathlib download into `lean/.lake`
can run for most of an hour without finishing, and Lean stays slow afterwards. It would also replace the
Windows `node_modules` in that folder with Linux ones.

1. In VS Code, run **Dev Containers: Clone Repository in Container Volume…** with
   `https://github.com/bento-boxing/hacksheffield-2026-chin-and-toes` and pick your branch.
2. The first attempt stops with `invalid mount config for type "bind": bind source path does not exist`. That is
   expected: `devcontainer.json` mounts `.devcontainer` read-only from a folder on the host, and a volume has no
   such folder. Fix the cloned copy by pasting this into PowerShell:

   ```powershell
   $vol = docker volume ls -q --filter name=hacksheffield-2026-chin-and-toes-
   @'
   set -e
   cd /w/hacksheffield-2026-chin-and-toes
   f=.devcontainer/devcontainer.json
   sed -i "s|source=\${localWorkspaceFolder}/.devcontainer,target=\${containerWorkspaceFolder}/.devcontainer,type=bind|source=$VOL,target=\${containerWorkspaceFolder}/.devcontainer,type=volume,volume-subpath=hacksheffield-2026-chin-and-toes/.devcontainer|; s|http://172.17.0.1:11434|http://host.docker.internal:11434|" $f
   git -c safe.directory='*' update-index --skip-worktree $f
   chown -R 1000:1000 .
   grep -nE 'containerWorkspaceFolder}/.devcontainer|"MODEL_URL"' $f
   '@ | docker run -i --rm -e VOL=$vol -v "${vol}:/w" mcr.microsoft.com/devcontainers/base:bookworm bash -c 'sed ''1s/^\xef\xbb\xbf//; s/\r$//'' | bash'
   ```

   It prints two lines, the new `.devcontainer` mount and `"MODEL_URL": "http://host.docker.internal:11434"`.
   It changes only the copy inside the volume: `.devcontainer` is still mounted read-only, from the volume instead
   of the host; the container finds Ollama on Windows; the files belong to the container's user; and git ignores
   the edited `devcontainer.json`, so it is never committed over the Linux setting. If you have cloned more than
   once, `docker volume ls` lists several volumes; set `$vol` to the one you want.
3. Open the container from **Remote Explorer → Dev Volumes → hacksheffield-2026-chin-and-toes**. Do not run
   "Clone Repository in Container Volume" again, which makes a new clone without the fix. The first start runs
   `post-create.sh` as on Linux, including the several-GB mathlib download, which is much quicker into the volume.

**Step 3 on Windows: start the backend with one Lean check at a time.** Docker Desktop gives its Linux VM half of
the machine's memory (about 7.6 GB of 16), and one Lean run maps about 4 GB:

```
cd backend && MARGIN_GOLDEN=1 MARGIN_MAX_RUNS=1 .venv/bin/uvicorn main:app --port 8000
```

The interface starts as in Step 3 above. The models are not part of that memory: they run in Ollama on Windows,
and Ollama uses a graphics card if it finds one (check with `ollama ps` while a proof is being translated).
`smoke_model.py` (below) confirms the container can reach it.

**Git on Windows.** The volume holds its own clone, separate from any checkout on your C: drive; the two only
meet through GitHub, so push from one and pull in the other. Committing from inside the container is simplest.
The repository stores Unix line endings: a Windows checkout usually shows them as Windows line endings, and git
converts them back when you commit (`.gitattributes` keeps shell scripts Unix-only, so they run in the
container). Don't copy `node_modules` or `backend/.venv` between Windows and the container, as each is built for
its own system (both are ignored by git). Windows also treats `File.ts` and `file.ts` as the same name, so don't
rename a file by changing only its capitals.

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
