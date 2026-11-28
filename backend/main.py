"""margin backend. Run from backend/:  .venv/bin/uvicorn main:app --reload --port 8000"""

import os

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

# Base URL of the Ollama server. The dev container sets it (see .devcontainer/devcontainer.json).
MODEL_URL = os.environ.get("MODEL_URL")

app = FastAPI(title="margin")

# The Vite dev server (frontend) runs on another port, so the browser needs CORS to call us.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"ok": True, "model_url": MODEL_URL}


@app.post("/check")
def check():
    # Contract: docs/api.md. Sample response: frontend/mocks/week3_proof.json
    raise HTTPException(status_code=501, detail="POST /check is not implemented yet")
