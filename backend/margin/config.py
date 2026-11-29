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
# glm-ocr read 63% of lines exactly on the test set (qwen3-vl:2b: 30%) and never "corrected" a student's
# mistake. Chosen 29 Nov after a three-way comparison; see margin/vision.py.
VISION_MODEL = os.environ.get("MARGIN_VISION_MODEL", "glm-ocr")

# Sessions, memory and logs (ignored by git).
DATA_DIR = Path(os.environ.get("MARGIN_DATA_DIR", BACKEND_DIR / "data"))

# Development only: reuse identical model replies from disk so tests and experiments don't wait on the CPU.
LLM_CACHE = os.environ.get("MARGIN_LLM_CACHE", "") == "1"
LLM_CACHE_DIR = Path(os.environ.get("MARGIN_LLM_CACHE_DIR", BACKEND_DIR / ".cache" / "llm"))

FIXTURES_DIR = BACKEND_DIR / "fixtures"

# Demo safety net: when "1", a proof whose confirmed lines match a stored fixture uses that fixture's
# formalisation instead of calling the model. Always recorded in the run log as source "golden".
GOLDEN = os.environ.get("MARGIN_GOLDEN", "") == "1"

# "template" (default): deterministic hints built from the checker's result; instant, and they never give the
# fix away. "model": ask the text model first, check its hints with the critic, fall back to the template.
HINTS_MODE = os.environ.get("MARGIN_HINTS", "template")

# Who escalation emails are addressed to. Empty = the student fills it in.
TA_EMAIL = os.environ.get("MARGIN_TA_EMAIL", "")

# Cross-process locks (shared by every worktree on this machine): the model is one CPU, Lean maps 4 GB.
LOCK_DIR = Path(os.environ.get("MARGIN_LOCK_DIR", "/tmp/margin-locks"))
MAX_LEAN_PROCESSES = 2
# How many supervisor runs (sessions being read, formalised or checked) go at once; a further one waits its turn.
# Two lets a stored proof be checked while a live one is still with the model.
MAX_RUNS = max(1, int(os.environ.get("MARGIN_MAX_RUNS", "2")))

# Experimental, off unless set. A small Lean prover model used as a last resort on lines the fixed tactics
# cannot close; Lean still has to accept whatever it writes.
PROVER_MODEL = os.environ.get("MARGIN_PROVER_MODEL", "")
# Experimental, off unless set. A Lean-specific formaliser to use instead of TEXT_MODEL in the Lean agent.
FORMALISER_MODEL = os.environ.get("MARGIN_FORMALISER_MODEL", "")
