"""Observability: the run log (persistent) and the live event stream (in memory).

Run log: one entry per supervisor turn (observed / decision / why / agent / outcome / cost) and per agent
action the student or TA caused. Stored in the session file and appended to DATA_DIR/runlog.jsonl.

Events: what the UI streams over SSE while agents run (docs/api.md, GET /sessions/{id}/events).

Model-call counting: `llm.chat` notifies listeners after every call. The listener below adds the call to the
collector of the thread it ran in, so each agent action gets its own model_calls / tokens / cache_hits.
"""

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config, llm, store

# ---------------------------------------------------------------- per-action cost collection


@dataclass
class CallStats:
    model_calls: int = 0
    tokens: int = 0
    cache_hits: int = 0
    roles: list[str] = field(default_factory=list)


_local = threading.local()


def start_collecting() -> CallStats:
    stats = CallStats()
    _local.stats = stats
    return stats


def stop_collecting() -> None:
    _local.stats = None


def _on_llm(role: str, model: str, reply: "llm.LLMReply") -> None:
    stats = getattr(_local, "stats", None)
    if stats is None:
        return
    stats.model_calls += 1
    stats.tokens += (reply.prompt_tokens or 0) + (reply.output_tokens or 0)
    stats.cache_hits += 1 if reply.cached else 0
    stats.roles.append(role)


if _on_llm not in llm.listeners:
    llm.listeners.append(_on_llm)

# ---------------------------------------------------------------- run log

ENTRY_FIELDS = ("seq", "at", "run", "turn", "by", "observed", "decision", "why", "agent", "action", "outcome",
                "source", "seconds", "model_calls", "tokens", "retries", "critic_rejections", "cache_hits",
                "lean_runs", "message")
COUNTERS = ("model_calls", "tokens", "retries", "critic_rejections", "cache_hits", "lean_runs")


def make_entry(**kw) -> dict:
    e = {k: None for k in ENTRY_FIELDS}
    e.update({k: 0 for k in COUNTERS})
    e.update(outcome="ok", seconds=0.0, message="", at=store.now_iso())
    stats: CallStats | None = kw.pop("stats", None)
    raw = kw.pop("raw", None)
    if stats is not None:
        e["model_calls"], e["tokens"], e["cache_hits"] = stats.model_calls, stats.tokens, stats.cache_hits
    for k, v in kw.items():
        if k not in e:
            raise KeyError(f"unknown run log field {k}")
        e[k] = v
    e["seconds"] = round(float(e["seconds"] or 0.0), 2)
    if raw:
        e["_raw"] = str(raw)[:2000]  # raw error text: JSONL file only, never the API
    return e


def record(sid: str, entry: dict) -> dict:
    """Append one entry to the session's log and to the machine-wide JSONL file. Raw error text (`_raw`) goes
    only to the JSONL file: the session copy is what the observability panel shows."""
    raw = entry.pop("_raw", None)

    def add(s: store.Session) -> None:
        entry["seq"] = len(s.log) + 1
        s.log.append(entry)

    store.mutate(sid, add)
    try:
        path = Path(config.DATA_DIR) / "runlog.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with store.lock("runlog.jsonl"), open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"session_id": sid, **entry, **({"raw": raw} if raw else {})},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass  # the session copy is the one the UI reads
    return entry


def record_system(entry: dict) -> None:
    """A machine-level event (e.g. the Lean warm-up failed) for the JSONL file. Not shown in any session."""
    try:
        path = Path(config.DATA_DIR) / "runlog.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with store.lock("runlog.jsonl"), open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"session_id": None, "at": store.now_iso(), **entry}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def totals(entries: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for e in entries:
        agent = e.get("agent")
        if not agent:
            continue
        t = out.setdefault(agent, {"actions": 0, "seconds": 0.0, **{k: 0 for k in COUNTERS}, "fallbacks": 0})
        t["actions"] += 1
        t["seconds"] = round(t["seconds"] + (e.get("seconds") or 0.0), 2)
        for k in COUNTERS:
            t[k] += e.get(k) or 0
        t["fallbacks"] += 1 if e.get("outcome") == "fallback" else 0
    return out


# ---------------------------------------------------------------- live events


class EventBus:
    """Per-session progress events, kept in memory for the SSE stream. Thread-safe.

    `seq` increases per session and keeps increasing across a backend restart: the first event a process emits
    for a session takes the current time in milliseconds (since 2026-01-01), so a browser reconnecting with an
    old Last-Event-ID never skips new events. Each run (`new_run`) starts a fresh window: streams only ever
    replay the current run's events.
    """

    EPOCH_MS = 1767225600000  # 2026-01-01T00:00:00Z

    def __init__(self, keep: int = 500):
        self._events: dict[str, list[dict]] = {}
        self._seq: dict[str, int] = {}
        self._run_start: dict[str, int] = {}
        self._windows: dict[str, int] = {}  # sid -> how many windows (runs or actions) have been opened
        self._lock = threading.Lock()
        self._keep = keep

    def _next(self, sid: str) -> int:
        seq = self._seq.get(sid)
        seq = int(time.time() * 1000) - self.EPOCH_MS if seq is None else seq + 1
        self._seq[sid] = seq
        return seq

    def new_run(self, sid: str) -> None:
        """Events emitted from now on belong to a new run; earlier ones are no longer replayed."""
        with self._lock:
            self._events[sid] = []
            self._run_start[sid] = (self._seq[sid] + 1) if sid in self._seq else 0
            self._windows[sid] = self._windows.get(sid, 0) + 1

    def emit(self, sid: str, state: str, agent: str, phase: str, message: str, seconds: float = 0.0) -> dict:
        with self._lock:
            ev = {"seq": self._next(sid), "state": state, "agent": agent, "phase": phase, "message": message,
                  "seconds": round(seconds, 1)}
            evs = self._events.setdefault(sid, [])
            evs.append(ev)
            if len(evs) > self._keep:
                del evs[: len(evs) - self._keep]
            return ev

    def window(self, sid: str) -> int:
        """A token for the current window, for `emit_in_window` (a counter: two windows never share one)."""
        with self._lock:
            return self._windows.get(sid, 0)

    def emit_in_window(self, sid: str, window: int, *args, **kw) -> dict | None:
        """Emit only if the window `window` is still the current one (so an action that ends after a new run
        started can never put its `finished` into that run's stream)."""
        with self._lock:
            if self._windows.get(sid, 0) != window:
                return None
        return self.emit(sid, *args, **kw)

    def since(self, sid: str, after: int = 0) -> list[dict]:
        """This run's events with seq > after."""
        with self._lock:
            start = self._run_start.get(sid, 0)
            return [e for e in self._events.get(sid, []) if e["seq"] > after and e["seq"] >= start]

    def latest(self, sid: str) -> dict | None:
        with self._lock:
            evs = self._events.get(sid)
            return dict(evs[-1]) if evs else None

    def last_seq(self, sid: str) -> int:
        with self._lock:
            return self._seq.get(sid, 0)
