"""Run Lean on a piece of source text, inside the Lean project (config.LEAN_DIR).

One run costs 3-4 s when warm and about 25 s cold, because it loads all of mathlib.
Batch as much as possible into one file; never run Lean once per tactic or per step.
"""

import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

from . import config
from .locks import slot

# Every Lean file this project generates starts with this, so a statement that elaborates for the Lean agent
# elaborates identically for the checker. No `open`: write names in full (Real.logb, Nat.choose).
# autoImplicit is off so a statement that forgets a binder is an error, not a silent "for all k".
HEADER = "import Mathlib\n\nset_option autoImplicit false\nset_option linter.unusedVariables false\n\n"

# True once a run in this process has finished in time with an answer (a clean run or Lean's own messages), e.g.
# the server's warm-up. The Lean agent only puts a compile check after a repair call when Lean is known to work,
# so a missing or broken Lean never costs a model call first.
ANSWERED = False


@dataclass
class LeanMessage:
    severity: str  # "error" | "warning" | "information"
    line: int  # 1-based line in the source that was passed in
    column: int
    text: str


@dataclass
class LeanRun:
    exit_code: int  # 0 = no errors (warnings such as `sorry` still give 0)
    messages: list[LeanMessage] = field(default_factory=list)
    seconds: float = 0.0
    timed_out: bool = False
    raw: str = ""  # anything Lean printed that was not a JSON message

    @property
    def errors(self) -> list[LeanMessage]:
        return [m for m in self.messages if m.severity == "error"]

    @property
    def clean(self) -> bool:
        """True only for a real proof: no errors and no `sorry` anywhere."""
        return self.exit_code == 0 and not self.timed_out and not any("sorry" in m.text for m in self.messages)


def run_lean(source: str, timeout: float = 180) -> LeanRun:
    """Write `source` to a temporary file in the Lean project and check it with `lake env lean --json`."""
    global ANSWERED
    fd, path = tempfile.mkstemp(prefix="check_", suffix=".lean", dir=config.LEAN_DIR)
    start = time.perf_counter()
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(source)
        try:
            with slot("lean", config.MAX_LEAN_PROCESSES):
                start = time.perf_counter()  # time the run itself, not the wait for a slot
                proc = subprocess.run(
                    ["lake", "env", "lean", "--json", os.path.basename(path)],
                    cwd=config.LEAN_DIR,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
        except subprocess.TimeoutExpired:
            return LeanRun(exit_code=-1, seconds=time.perf_counter() - start, timed_out=True)
        run = LeanRun(exit_code=proc.returncode, seconds=time.perf_counter() - start)
        raw = []
        for line in (proc.stdout + proc.stderr).splitlines():
            try:
                m = json.loads(line)
                run.messages.append(LeanMessage(m["severity"], m["pos"]["line"], m["pos"]["column"], m["data"]))
            except (ValueError, KeyError, TypeError):
                if line.strip():
                    raw.append(line)
        run.raw = "\n".join(raw)
        if run.exit_code == 0 or run.messages:
            ANSWERED = True
        return run
    finally:
        os.unlink(path)
