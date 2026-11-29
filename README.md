# Proofread (code name "margin")

A local-first app that checks handwritten maths proofs line by line with Lean 4.

## Run it

**Frontend only (Windows OK):**

```
cd frontend && pnpm install && pnpm dev
```

This needs only Node and pnpm. It shows sample data from `frontend/mocks/`, so no backend is required.

**Full app: open in the dev container** (VS Code: "Dev Containers: Reopen in Container").

The container installs everything by running `.devcontainer/post-create.sh` once, after it is created:
frontend packages, the backend's Python packages (in `backend/.venv`), and Lean with mathlib (several GB the
first time). That script only runs in the container. Outside it, nothing is installed for you.

Then, in two terminals inside the container:

```
cd backend && .venv/bin/uvicorn main:app --reload --port 8000
cd frontend && VITE_USE_MOCKS=false pnpm dev
```

## Layout

| Folder | What |
| --- | --- |
| `frontend/` | Vite + React + TypeScript. `VITE_USE_MOCKS` (in `frontend/.env`): `true` loads JSON from `frontend/mocks/`, `false` calls the backend at `http://localhost:8000`. |
| `backend/` | FastAPI. Reads `MODEL_URL` (the Ollama server) from the environment; the dev container sets it. |
| `lean/` | Lean 4 project with mathlib. The backend runs Lean here to check each line. |
| `docs/api.md` | The API contract between frontend and backend. |

## Smoke tests (in the container)

```
backend/.venv/bin/python backend/smoke_lean.py    # Lean + mathlib can check a statement
backend/.venv/bin/python backend/smoke_model.py   # the model at $MODEL_URL answers (needs qwen3:8b pulled)
```
