"""Paths and settings, all overridable from the environment."""

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent

# The Lean project. Override when running from a git worktree, which has no lean/.lake of its own.
LEAN_DIR = Path(os.environ.get("MARGIN_LEAN_DIR", REPO_DIR / "lean"))

# Ollama base URL. The dev container sets MODEL_URL.
MODEL_URL = os.environ.get("MODEL_URL", "")
TEXT_MODEL = os.environ.get("MARGIN_TEXT_MODEL", "qwen3:8b")
VISION_MODEL = os.environ.get("MARGIN_VISION_MODEL", "qwen3-vl:2b")

# Sessions, memory and logs (ignored by git).
DATA_DIR = Path(os.environ.get("MARGIN_DATA_DIR", BACKEND_DIR / "data"))

# Development only: reuse identical model replies from disk so tests and experiments don't wait on the CPU.
LLM_CACHE = os.environ.get("MARGIN_LLM_CACHE", "") == "1"
LLM_CACHE_DIR = Path(os.environ.get("MARGIN_LLM_CACHE_DIR", BACKEND_DIR / ".cache" / "llm"))

FIXTURES_DIR = BACKEND_DIR / "fixtures"
