"""Measure the vision agent against the typed fixtures, on the private page crops (not in git).

    python -m tests.vision_eval <setting-name> [ids...]      (from backend/, MARGIN_LLM_CACHE=1 recommended)

Line accuracy: the reader's lines are aligned to the fixture's lines (order kept, gaps allowed); a fixture line
counts as read when its aligned line is identical after `norm` (spacing, minus signs, super/subscripts, × and ·).
Character accuracy: 1 - edit distance / length, over the whole proof (lines joined with newlines), after `norm`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

from margin import config, llm, vision

# The crops live in the main checkout's handwritten_notes/ (ignored by git); a worktree sits 3 levels below it.
if os.environ.get("MARGIN_TEST_SET"):  # an explicit location wins (and lets the tests check their skip)
    _CANDIDATES = [Path(os.environ["MARGIN_TEST_SET"])]
else:
    _CANDIDATES = [config.REPO_DIR / "handwritten_notes" / "test_set"]
    _CANDIDATES += [p / "handwritten_notes" / "test_set" for p in config.REPO_DIR.parents[:3]]
TEST_SET = next((p for p in _CANDIDATES if p.is_dir()), _CANDIDATES[0])
# The repo's own typed fixtures. Not config.FIXTURES_DIR: the test suite points that at a temporary folder.
FIXTURES = config.BACKEND_DIR / "fixtures" / "transcriptions"

COMPARE_IDS = ["fc2_sgt_w3_q2", "fc2_notes_w3_hanoi", "dst_lgt_w1_q2"]

_Q = {"model": "qwen3-vl:2b"}
SETTINGS: dict[str, dict] = {
    # qwen3-vl:2b (first comparison)
    "base": {**_Q, "prompt": "latex"},  # the first setting: whole page, 800 px, greyscale, LaTeX prompt
    "final": {**_Q},  # its MODELS entry (= "unicode")
    "colour": {**_Q, "prompt": "latex", "grey": False},
    "w640": {**_Q, "prompt": "latex", "width": 640},
    "w1024": {**_Q, "prompt": "latex", "width": 1024, "max_height": 1800},
    "strips2": {**_Q, "prompt": "latex", "strips": 2},
    "strips3": {**_Q, "prompt": "latex", "strips": 3},
    "unicode": {**_Q, "prompt": "unicode"},
    "json": {**_Q, "prompt": "json"},
    # glm-ocr
    "glm_text": {"model": "glm-ocr", "prompt": "ocr_text", "prefill": False, "width": 800, "max_height": 1400},
    "glm_formula": {"model": "glm-ocr", "prompt": "ocr_formula", "prefill": False, "width": 800,
                    "max_height": 1400},
    "glm_text_s3": {"model": "glm-ocr", "prompt": "ocr_text", "prefill": False, "strips": 3, "width": 800,
                    "max_height": 1400},
    "glm_text_w1200": {"model": "glm-ocr", "prompt": "ocr_text", "prefill": False, "width": 1200,
                       "max_height": 2000},
    "glm_final": {"model": "glm-ocr"},  # its MODELS entry
    "glm_final_noctx": {"model": "glm-ocr", "use_context": False},  # flags without the question's context
    # qwen3.5:4b
    "q35_unicode": {"model": "qwen3.5:4b", "prompt": "unicode", "prefill": False},
    "q35_unicode_prefill": {"model": "qwen3.5:4b", "prompt": "unicode", "prefill": True},
    "q35_latex": {"model": "qwen3.5:4b", "prompt": "latex", "prefill": False},
    "q35_final": {"model": "qwen3.5:4b"},  # its MODELS entry
}

_SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿᵏⁱᵃᵇᶜᵈᵉᶠᵍʰʲˡᵐᵒᵖʳˢᵗᵘᵛʷˣʸᶻ"
_SUB = "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕₖₗₘₙₒₚₛₜᵢⱼᵣᵤᵥₓ"


def norm(s: str) -> str:
    """Compare what was read, not how it was typed: drop spaces, unify minus/times, mark scripts."""
    # a handwritten product dot is "·" or "." depending on who typed it
    s = s.replace("½", "1/2").replace("−", "-").replace("–", "-").replace("×", "*").replace("·", ".")
    s = s.replace("⋅", ".").replace("≥", ">=").replace("≤", "<=").replace("∴", "therefore")
    out = []
    for ch in s:
        if ch in _SUP:
            out.append("^" + unicodedata.normalize("NFKC", ch))
        elif ch in _SUB:
            out.append("_" + unicodedata.normalize("NFKC", ch))
        else:
            out.append(ch)
    s = "".join(out)
    return re.sub(r"\s+", "", s)


def lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def sim(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    return 1 - lev(a, b) / max(len(a), len(b))


def align(pred: list[str], ref: list[str]) -> list[tuple[int | None, int | None]]:
    """Monotone alignment maximising total similarity (Needleman-Wunsch with zero gap cost)."""
    P, R = [norm(x) for x in pred], [norm(x) for x in ref]
    n, m = len(P), len(R)
    S = [[sim(P[i], R[j]) for j in range(m)] for i in range(n)]
    D = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            D[i][j] = max(D[i - 1][j], D[i][j - 1], D[i - 1][j - 1] + S[i - 1][j - 1])
    pairs: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i > 0 and j > 0:
        if D[i][j] == D[i - 1][j - 1] + S[i - 1][j - 1] and S[i - 1][j - 1] > 0.3:
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif D[i][j] == D[i - 1][j]:
            pairs.append((i - 1, None)); i -= 1
        else:
            pairs.append((None, j - 1)); j -= 1
    pairs += [(k, None) for k in range(i - 1, -1, -1)] + [(None, k) for k in range(j - 1, -1, -1)]
    return pairs[::-1]


def score(pred: list[str], ref: list[str]) -> dict:
    pairs = align(pred, ref)
    exact = sum(1 for a, b in pairs if a is not None and b is not None and norm(pred[a]) == norm(ref[b]))
    near = sum(1 for a, b in pairs if a is not None and b is not None and sim(norm(pred[a]), norm(ref[b])) >= 0.8)
    P, R = "\n".join(norm(x) for x in pred), "\n".join(norm(x) for x in ref)
    return {
        "ref_lines": len(ref),
        "read_lines": len(pred),
        "line_acc": round(exact / len(ref), 3),
        "line_acc_80": round(near / len(ref), 3),
        "char_acc": round(max(0.0, 1 - lev(P, R) / max(1, len(R))), 3),
        "pairs": pairs,
    }


def pages(fid: str) -> list[Path]:
    return sorted((TEST_SET / fid).glob("page*.png"), key=lambda p: int(re.sub(r"\D", "", p.stem)))


def evaluate(fid: str, **settings) -> dict:
    fx = json.loads((FIXTURES / f"{fid}.json").read_text(encoding="utf-8"))
    ref = fx["lines"]
    settings = dict(settings)
    if settings.pop("use_context", True):  # the question's definitions and claim, as the app would know them
        settings["context"] = f"{fx.get('context', '')}\n{fx.get('claim', '')}"
    calls: list[llm.LLMReply] = []
    listener = lambda role, model, reply: calls.append(reply)  # noqa: E731
    llm.listeners.append(listener)
    try:
        t0 = time.perf_counter()
        tr = vision.read_images([p.read_bytes() for p in pages(fid)], **settings)
        wall = time.perf_counter() - t0
    finally:
        llm.listeners.remove(listener)
    pred = [ln.text for ln in tr.lines]
    sc = score(pred, ref)
    n_pages = len(pages(fid))
    model_s = sum(c.seconds for c in calls)
    return {
        "id": fid, "settings": settings, "source": tr.source, "pages": n_pages, "calls": len(calls),
        "model_seconds": round(model_s, 1), "s_per_page": round(model_s / n_pages, 1),
        "output_tokens": sum(c.output_tokens for c in calls), "prompt_tokens": sum(c.prompt_tokens for c in calls),
        "cached": bool(calls) and all(c.cached for c in calls), "wall": round(wall, 1),
        **sc, "lines": [{"n": ln.n, "text": ln.text, "flag": ln.flag, "page": ln.page} for ln in tr.lines],
        "ref": ref,
    }


def main(argv: list[str]) -> None:
    name = argv[0]
    ids = argv[1:] or COMPARE_IDS
    if ids == ["all"]:
        ids = sorted(p.name for p in TEST_SET.iterdir() if p.is_dir() and not p.name.startswith("_"))
    out_dir = config.BACKEND_DIR / ".cache" / "vision_eval"  # ignored by git
    out_dir.mkdir(parents=True, exist_ok=True)
    for fid in ids:
        r = evaluate(fid, **SETTINGS[name])
        (out_dir / f"{name}__{fid}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{name:8s} {fid:26s} pages={r['pages']} calls={r['calls']} s/page={r['s_per_page']:6.1f} "
              f"out_tok={r['output_tokens']:4d} lines {r['read_lines']}/{r['ref_lines']} "
              f"line_acc={r['line_acc']:.2f} (≥80%: {r['line_acc_80']:.2f}) char_acc={r['char_acc']:.2f} "
              f"cached={r['cached']}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
