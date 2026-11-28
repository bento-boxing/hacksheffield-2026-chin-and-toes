"""Smoke test: can the backend check a statement with Lean + mathlib?  Run: backend/.venv/bin/python backend/smoke_lean.py"""

import sys

from margin.lean_runner import run_lean

SOURCE = """\
import Mathlib

example (n : ℕ) (h : 3 ≤ n) : 2 ≤ (n + 1 + 2) / 3 := by omega
"""

run = run_lean(SOURCE)
print("PASS" if run.clean else "FAIL", f"in {run.seconds:.1f}s")
for m in run.messages:
    print(f"{m.severity} line {m.line}: {m.text}")
sys.exit(0 if run.clean else 1)
