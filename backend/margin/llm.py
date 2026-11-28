"""The only place that talks to the model server (Ollama at config.MODEL_URL).

Every agent calls `chat`. It sends "think": false unless asked otherwise, and "stream": false, times the call,
and reports it to any registered listener (the run log uses this for the observability panel).
The models run on CPU: about 8 tokens/s for the text model, so keep prompts and replies short.
"""

import base64
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Callable

import httpx

from . import config
from .locks import slot

# The values of `role`. The run log groups by these.
ROLES = ("vision", "lean", "lean_repair", "tutor", "critic", "ta")


@dataclass
class LLMReply:
    text: str
    seconds: float
    prompt_tokens: int = 0
    output_tokens: int = 0
    cached: bool = False  # served from the development disk cache, not from the model


class LLMError(RuntimeError):
    pass


# Listeners get (role, model, reply) after every call. `role` is the agent name, e.g. "vision", "lean", "tutor".
listeners: list[Callable[[str, str, LLMReply], None]] = []


def chat(
    model: str,
    messages: list[dict],
    *,
    role: str = "",
    images: list[bytes] | None = None,  # attached to the last message
    format: dict | str | None = None,  # "json" or a JSON schema, to force structured output
    options: dict | None = None,  # Ollama options, e.g. {"temperature": 0, "num_predict": 400}
    keep_alive: int | str | None = None,  # 0 = unload the model straight after this call
    timeout: float = 600,
    think: bool = False,  # only for models that need their reasoning to work (e.g. a small prover); slow
) -> LLMReply:
    if not config.MODEL_URL:
        raise LLMError("MODEL_URL is not set")
    messages = [dict(m) for m in messages]
    if images:
        messages[-1]["images"] = [base64.b64encode(i).decode() for i in images]
    payload: dict = {"model": model, "messages": messages, "think": bool(think), "stream": False}
    payload["options"] = {"temperature": 0, **(options or {})}
    if format is not None:
        payload["format"] = format
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive

    cache_file = None
    if config.LLM_CACHE:
        key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        cache_file = config.LLM_CACHE_DIR / f"{key}.json"
        if cache_file.exists():
            d = json.loads(cache_file.read_text(encoding="utf-8"))
            reply = LLMReply(d["text"], d["seconds"], d["prompt_tokens"], d["output_tokens"], cached=True)
            _notify(role, model, reply)
            return reply

    try:
        with slot("model"):  # one call at a time: the model server is a single CPU
            start = time.perf_counter()  # time the call itself, not the wait for the slot
            r = httpx.post(f"{config.MODEL_URL}/api/chat", json=payload, timeout=timeout)
            seconds = time.perf_counter() - start
    except httpx.HTTPError as e:
        raise LLMError(f"could not reach the model server: {e!r}") from e
    if r.status_code != 200:
        raise LLMError(f"model server answered HTTP {r.status_code}: {r.text[:300]}")
    d = r.json()
    reply = LLMReply(
        text=d.get("message", {}).get("content", ""),
        seconds=seconds,
        prompt_tokens=d.get("prompt_eval_count", 0),
        output_tokens=d.get("eval_count", 0),
    )
    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps(
                {
                    "text": reply.text,
                    "seconds": reply.seconds,
                    "prompt_tokens": reply.prompt_tokens,
                    "output_tokens": reply.output_tokens,
                }
            ),
            encoding="utf-8",
        )
    _notify(role, model, reply)
    return reply


def _notify(role: str, model: str, reply: LLMReply) -> None:
    for listener in listeners:
        listener(role, model, reply)
