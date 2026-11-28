"""Smoke test: can the backend check a statement with Lean + mathlib?  Run: backend/.venv/bin/python backend/smoke_lean.py"""

import sys

from lean_check import check_lean

SOURCE = """\
import Mathlib

example (n : ℕ) (h : 3 ≤ n) : 2 ≤ (n + 1 + 2) / 3 := by omega
"""

result = check_lean(SOURCE)
print("PASS" if result.ok else "FAIL", f"in {result.seconds:.1f}s")
if result.output:
    print(result.output)
sys.exit(0 if result.ok else 1)
