"""Cross-process locks, so parallel work on this one laptop does not starve the model or exhaust memory."""

import contextlib
import fcntl
import time

from . import config


@contextlib.contextmanager
def slot(name: str, slots: int = 1, poll: float = 0.2):
    """Hold one of `slots` machine-wide slots called `name` for the duration of the block."""
    config.LOCK_DIR.mkdir(parents=True, exist_ok=True)
    while True:
        for i in range(slots):
            f = open(config.LOCK_DIR / f"{name}-{i}.lock", "w")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                f.close()
                continue
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
                f.close()
            return
        time.sleep(poll)
