"""Smoke test: one chat request to the model server.  Run: backend/.venv/bin/python backend/smoke_model.py

Needs MODEL_URL (the Ollama base URL) in the environment and the model below already pulled.
"""

import os
import sys
import time

import httpx

MODEL = "qwen3:8b"

model_url = os.environ.get("MODEL_URL")
if not model_url:
    sys.exit("MODEL_URL is not set (the dev container sets it).")

payload = {
    "model": MODEL,
    "think": False,
    "stream": False,
    "messages": [{"role": "user", "content": "In one short sentence: is 1 a prime number?"}],
}

start = time.perf_counter()
try:
    response = httpx.post(f"{model_url}/api/chat", json=payload, timeout=300)
except httpx.HTTPError as e:
    sys.exit(f"Could not reach {model_url}: {e!r}")
seconds = time.perf_counter() - start

if response.status_code != 200:
    # Ollama answers 404 with an error message when the model has not been pulled yet.
    sys.exit(f"HTTP {response.status_code} from {model_url}: {response.text}")

print(response.json()["message"]["content"])
print(f"time: {seconds:.1f}s")
