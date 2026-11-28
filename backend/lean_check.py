"""Run Lean on a piece of source text, inside the Lean project in lean/."""

import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

LEAN_DIR = Path(__file__).resolve().parent.parent / "lean"


@dataclass
class LeanResult:
    ok: bool
    output: str  # Lean's messages (errors and warnings); empty when the file checks cleanly
    seconds: float


def check_lean(source: str, timeout: float = 120) -> LeanResult:
    """Write `source` to a temporary file in lean/ and check it with `lake env lean`."""
    fd, path = tempfile.mkstemp(prefix="check_", suffix=".lean", dir=LEAN_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(source)
        start = time.perf_counter()
        try:
            proc = subprocess.run(
                ["lake", "env", "lean", os.path.basename(path)],
                cwd=LEAN_DIR,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return LeanResult(False, f"timed out after {timeout}s", time.perf_counter() - start)
        seconds = time.perf_counter() - start
        output = (proc.stdout + proc.stderr).strip()
        # A proof containing `sorry` is only a warning to Lean (exit code 0), so reject it here.
        ok = proc.returncode == 0 and "sorry" not in output
        return LeanResult(ok, output, seconds)
    finally:
        os.unlink(path)
