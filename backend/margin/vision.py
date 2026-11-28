"""Vision agent: photos of handwriting -> numbered lines. Spec: docs/backend-plan.md, part 3.

Pipeline, per uploaded image (one model call per image, or per strip when `strips` > 1):
  preprocess (Pillow: orientation, greyscale + autocontrast, resize) -> qwen3-vl:2b -> parse the reply
  (strip LaTeX into plain Unicode maths) -> code heuristics add flags -> numbered `Line`s.

The reader transcribes verbatim and never corrects maths. Doubt is never resolved here: a doubtful line gets a
`flag` with the reason, and the student settles it at the confirm step.

Thinking: the `qwen3-vl:2b` tag is Qwen3-VL-2B-*Thinking* (Ollama renderer "qwen3-vl-thinking"). It ignores
`"think": false` and the `/no_think` soft switch and writes a long <think> block before every answer. Ending the
conversation with an assistant turn that already holds an empty think block (`THINK_PREFILL`) makes Ollama
continue after it, so the model answers straight away (measured: 164 -> 10 output tokens on a one-line reply).
It still sometimes writes a draft, a stray "</think>" and the answer again; `parse_reply` keeps the last part.

Speed: Ollama resizes every image to about 1,100-1,200 prompt tokens whatever its pixel size (800x345, 800x1131
and half-page strips all cost the same), so a page is ~20 s of prompt evaluation plus ~30 tokens/s of output:
25-55 s per page on the shared CPU. Strips double the cost; `num_predict` stops a repetition loop.
Accuracy on the 10-proof test set (whole page, unicode prompt): 77% characters, 34% of lines exactly right.
"""

from __future__ import annotations

import base64
import io
import json
import re
import statistics
import time
import unicodedata

from PIL import Image, ImageOps

from . import config, llm
from .schemas import Line, Transcription

# An assistant turn that already contains an (empty) reasoning block; Ollama continues from it.
THINK_PREFILL = "<think>\n\n</think>\n\n"

FALLBACK_FLAG = "could not read this image"

# ---------------------------------------------------------------- prompts

PROMPTS = {
    # Ask for Unicode directly. Code still converts any LaTeX the model writes anyway.
    "unicode": (
        "Transcribe the handwritten maths in this image, exactly as written.\n"
        "- One output line per handwritten line, top to bottom. Do not merge, split or skip lines.\n"
        "- Copy every symbol as written. Never correct, finish or simplify the maths, even if it looks wrong.\n"
        "- Plain text with Unicode maths symbols (≤ ≥ ≠ · × ½ ² ⌈ ⌉ log₂ √ ∀ ∈ ∴), not LaTeX.\n"
        "- If you cannot read part of a line, write [?] there.\n"
        "- Leave out ticks and crosses. Output only the lines, nothing else."
    ),
    # Let the model use LaTeX, which it writes naturally; code turns it into Unicode.
    "latex": (
        "Transcribe the handwritten maths in this image, exactly as written, one output line per handwritten "
        "line, top to bottom. Use LaTeX for the maths. Copy the symbols as written: never correct, finish or "
        "simplify anything, even if it looks wrong. Write [?] for anything you cannot read. "
        "Output only the lines."
    ),
    # Structured output: the reply is forced into LINES_SCHEMA, so each line can carry the model's own doubt.
    "json": (
        "Transcribe the handwritten maths in this image, exactly as written, one entry per handwritten line, "
        "top to bottom. Use LaTeX for the maths. Copy the symbols as written: never correct, finish or "
        "simplify anything, even if it looks wrong. Set \"unsure\" to true for a line you cannot read with "
        "confidence."
    ),
}
LINES_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "unsure": {"type": "boolean"}},
                "required": ["text", "unsure"],
            },
        }
    },
    "required": ["lines"],
}
DEFAULT_PROMPT = "unicode"  # best of latex / unicode / json on the three-proof comparison

# Settings chosen by the evaluation (see the report on branch feat/vision); keyword arguments override them.
DEFAULTS = {
    "width": 800,  # resize so the image is at most this wide (px); image tokens grow with the area
    "max_height": 1400,  # and at most this tall; a tall page is scaled down further
    "strips": 1,  # 1 = whole page in one call; n > 1 = cut into n horizontal strips at blank rows
    "grey": True,  # greyscale + autocontrast (coloured ink becomes dark grey)
    "num_predict": 1200,  # hard cap on reply tokens per call (a 20-line page is ~600)
}

# ---------------------------------------------------------------- preprocessing


def preprocess(data: bytes, *, width: int = 800, max_height: int = 1400, grey: bool = True) -> Image.Image:
    """Decode, fix the camera orientation, optionally greyscale + autocontrast, and shrink to fit."""
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    im = im.convert("RGB")
    if grey:
        g = ImageOps.grayscale(im)
        g = ImageOps.autocontrast(g, cutoff=1)
        im = g.convert("RGB")
    scale = min(1.0, width / im.width, max_height / im.height)
    if scale < 1.0:
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
    return im


def to_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def ink_rows(im: Image.Image, threshold: int = 180) -> list[bool]:
    """For each pixel row: does it contain ink (a pixel darker than `threshold` after greyscale + autocontrast,
    so light green or purple ink on cream paper still counts)?"""
    g = ImageOps.autocontrast(ImageOps.grayscale(im), cutoff=1)
    w, h = g.size
    px = g.load()
    step = max(1, w // 400)  # sample columns; strokes are several px wide
    return [any(px[x, y] < threshold for x in range(0, w, step)) for y in range(h)]


def split_strips(im: Image.Image, n: int) -> list[Image.Image]:
    """Cut the image into about `n` horizontal strips, only through blank rows (never through handwriting)."""
    if n <= 1:
        return [im]
    rows = ink_rows(im)
    h = len(rows)
    # Blank runs: candidate cut positions (their middle), with their length.
    gaps: list[tuple[int, int]] = []
    y = 0
    while y < h:
        if rows[y]:
            y += 1
            continue
        y0 = y
        while y < h and not rows[y]:
            y += 1
        if y0 > 0 and y < h:  # interior gaps only
            gaps.append(((y0 + y) // 2, y - y0))
    cuts: list[int] = []
    for k in range(1, n):
        target = h * k / n
        best = None
        for mid, length in gaps:
            if any(abs(mid - c) < h / (3 * n) for c in cuts):
                continue
            score = abs(mid - target) - 2 * length  # prefer wide gaps near the target
            if best is None or score < best[0]:
                best = (score, mid)
        if best is not None and abs(best[1] - target) < h / (2 * n):
            cuts.append(best[1])
    cuts = sorted(set(cuts))
    edges = [0, *cuts, h]
    return [im.crop((0, a, im.width, b)) for a, b in zip(edges, edges[1:]) if b - a > 4]


# ---------------------------------------------------------------- LaTeX -> plain Unicode

_SUP = dict(zip("0123456789+-−=()nkiabcdefghjlmoprstuvwxyz", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿᵏⁱᵃᵇᶜᵈᵉᶠᵍʰʲˡᵐᵒᵖʳˢᵗᵘᵛʷˣʸᶻ"))
_SUB = dict(zip("0123456789+-−=()aehklmnopstijruvx", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₕₖₗₘₙₒₚₛₜᵢⱼᵣᵤᵥₓ"))

_SYMBOLS = {
    r"\leqslant": "≤", r"\geqslant": "≥", r"\leq": "≤", r"\geq": "≥", r"\le": "≤", r"\ge": "≥",
    r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\sim": "~", r"\equiv": "≡",
    r"\cdot": "·", r"\cdots": "⋯", r"\ldots": "…", r"\dots": "…", r"\times": "×", r"\div": "÷", r"\pm": "±",
    r"\lceil": "⌈", r"\rceil": "⌉", r"\lfloor": "⌊", r"\rfloor": "⌋",
    r"\forall": "∀", r"\exists": "∃", r"\in": "∈", r"\notin": "∉", r"\subseteq": "⊆", r"\subset": "⊂",
    r"\therefore": "∴", r"\because": "∵", r"\implies": "⇒", r"\Rightarrow": "⇒", r"\rightarrow": "→",
    r"\to": "→", r"\Leftrightarrow": "⇔", r"\iff": "⇔", r"\leftarrow": "←", r"\mapsto": "↦",
    r"\infty": "∞", r"\sum": "Σ", r"\prod": "Π", r"\partial": "∂",
    r"\Theta": "Θ", r"\theta": "θ", r"\Omega": "Ω", r"\omega": "ω", r"\alpha": "α", r"\beta": "β",
    r"\gamma": "γ", r"\delta": "δ", r"\Delta": "Δ", r"\epsilon": "ε", r"\varepsilon": "ε", r"\lambda": "λ",
    r"\mu": "μ", r"\pi": "π", r"\sigma": "σ", r"\phi": "φ", r"\varphi": "φ",
    r"\log": "log", r"\ln": "ln", r"\exp": "exp", r"\sin": "sin", r"\cos": "cos", r"\tan": "tan",
    r"\max": "max", r"\min": "min", r"\lim": "lim",
    r"\quad": " ", r"\qquad": " ", r"\,": " ", r"\;": " ", r"\:": " ", r"\!": "", r"\ ": " ",
    r"\{": "{", r"\}": "}", r"\%": "%", r"\&": "&", r"\#": "#", r"\_": "_",
    r"\checkmark": "",
}
_BLACKBOARD = {"N": "ℕ", "R": "ℝ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ"}


def _group(s: str, i: int) -> tuple[str, int]:
    """Read one TeX argument at s[i:]: a {...} group (nesting-aware) or one character. Returns (text, end)."""
    while i < len(s) and s[i] == " ":
        i += 1
    if i >= len(s):
        return "", i
    if s[i] == "{":
        depth, j = 0, i
        while j < len(s):
            if s[j] == "{":
                depth += 1
            elif s[j] == "}":
                depth -= 1
                if depth == 0:
                    return s[i + 1 : j], j + 1
            j += 1
        return s[i + 1 :], len(s)
    if s[i] == "\\":
        m = re.match(r"\\[A-Za-z]+", s[i:])
        if m:
            return m.group(0), i + len(m.group(0))
    return s[i], i + 1


def _script(text: str, table: dict[str, str], marker: str) -> str:
    """Superscript/subscript `text` with Unicode if every character has a form, else ^(...) / _(...)."""
    text = text.strip()
    if text and all(c in table for c in text):
        return "".join(table[c] for c in text)
    return f"{marker}{text}" if len(text) == 1 else f"{marker}({text})"


def _wrap(t: str) -> str:
    """Parenthesise a fraction part unless it is a single number or symbol."""
    t = t.strip()
    return t if re.fullmatch(r"[\w.√⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉]+", t) else f"({t})"


def latex_to_unicode(s: str) -> str:
    """Turn the LaTeX a vision model likes to write into the plain Unicode maths of `Line.text`."""
    out: list[str] = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            m = re.match(r"\\([A-Za-z]+|.)", s[i:])
            name = "\\" + (m.group(1) if m else "")
            i += len(name)
            if name in (r"\frac", r"\dfrac", r"\tfrac"):
                a, i = _group(s, i)
                b, i = _group(s, i)
                a, b = latex_to_unicode(a), latex_to_unicode(b)
                if (a.strip(), b.strip()) == ("1", "2"):
                    out.append("½")
                else:
                    out.append(f"{_wrap(a)}/{_wrap(b)}")
            elif name in (r"\binom", r"\dbinom", r"\tbinom"):
                a, i = _group(s, i)
                b, i = _group(s, i)
                out.append(f"({latex_to_unicode(a).strip()} choose {latex_to_unicode(b).strip()})")
            elif name == r"\sqrt":
                a, i = _group(s, i)
                a = latex_to_unicode(a).strip()
                out.append("√" + (a if re.fullmatch(r"\w", a) else f"({a})"))
            elif name in (r"\text", r"\mathrm", r"\textrm", r"\mathit", r"\textit", r"\operatorname",
                          r"\mathbf", r"\textbf", r"\boxed", r"\underline", r"\overline", r"\mbox"):
                a, i = _group(s, i)
                out.append(latex_to_unicode(a))
            elif name in (r"\mathbb", r"\Bbb"):
                a, i = _group(s, i)
                out.append(_BLACKBOARD.get(a.strip(), a))
            elif name in (r"\left", r"\right", r"\big", r"\Big", r"\bigg", r"\Bigg", r"\bigl", r"\bigr",
                          r"\Bigl", r"\Bigr", r"\displaystyle", r"\limits"):
                if i < len(s) and s[i] == ".":  # \left. / \right.
                    i += 1
                elif s[i : i + 2] in (r"\{", r"\}"):
                    out.append(s[i + 1])
                    i += 2
            elif name in (r"\begin", r"\end"):
                _, i = _group(s, i)  # drop environment names (aligned, array, ...)
            elif name == "\\\\":
                out.append("\n")
            elif name in _SYMBOLS:
                out.append(_SYMBOLS[name])
                # keep a space after a word-like command that runs into a letter or digit ("\log n")
                if name[1:].isalpha() and _SYMBOLS[name].isalpha() and i < len(s) and s[i] == " ":
                    out.append(" ")
                    i += 1
            else:
                out.append(name[1:])  # unknown command: keep its name, never drop content
        elif c in "^_":
            arg, i = _group(s, i + 1)
            arg = latex_to_unicode(arg)
            out.append(_script(arg, _SUP if c == "^" else _SUB, c))
        elif c in "{}":
            i += 1
        elif c == "&":
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


_MATH_DELIMS = re.compile(r"\$\$?|\\\(|\\\)|\\\[|\\\]")


def clean_line(raw: str) -> str:
    """One reply line -> plain Unicode text: drop bullet markers, math delimiters and LaTeX."""
    t = re.sub(r"^[-*•]\s+", "", raw.strip())  # "- " bullets; never "2)" (that is the student's numbering)
    t = _MATH_DELIMS.sub("", t)
    if "\\" in t or "^" in t or "_" in t:
        t = latex_to_unicode(t)
    # a hyphen is a minus, unless it joins two words ("non-zero")
    t = re.sub(r"(?<=([a-zA-Z]{2}))-(?=[a-zA-Z]{2})|-", lambda m: "-" if m.group(1) else "−", t)
    t = re.sub(r"\s+-\s+", " − ", t)
    t = re.sub(r"[ \t]+", " ", t).strip()
    return unicodedata.normalize("NFC", t)


_PREAMBLE = re.compile(
    r"^(here (is|are)|sure|the (handwritten )?(text|maths?|transcription)|transcription:|```)", re.IGNORECASE
)


def parse_structured(text: str) -> tuple[list[str], list[bool]] | None:
    """A reply in LINES_SCHEMA form -> (lines, unsure). None when the reply is not that JSON."""
    try:
        items = json.loads(text)["lines"]
    except (ValueError, KeyError, TypeError):
        return None
    lines: list[str] = []
    unsure: list[bool] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        for part in parse_reply(str(it.get("text", ""))):
            lines.append(part)
            unsure.append(bool(it.get("unsure")))
    return lines, unsure


def parse_reply(text: str) -> list[str]:
    """The model's reply -> transcribed lines, in order. Removes fences, chatter and math delimiters only."""
    text = text.replace("\r\n", "\n")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # Despite the prefill the model sometimes writes a first draft, closes a think block, then answers again
    # in full: the answer is what follows the last </think>.
    if "</think>" in text:
        head, _, tail = text.rpartition("</think>")
        text = tail if tail.strip() else head
    text = text.replace("<think>", "")
    text = re.sub(r"^```[a-zA-Z]*\s*$", "", text, flags=re.MULTILINE)
    # Display maths split over several lines ($$\n...\n$$) or \\ line breaks: one line each.
    text = text.replace("\\\\", "\n")
    lines: list[str] = []
    for raw in text.split("\n"):
        if not raw.strip() or re.fullmatch(r"\s*(\$\$|\\\[|\\\]|```)\s*", raw):
            continue
        if not lines and _PREAMBLE.match(raw.strip()) and raw.strip().endswith(":"):
            continue  # "Here is the transcription:"
        if re.fullmatch(r"\s*\\(begin|end)\{[a-z*]+\}\s*", raw):
            continue
        t = clean_line(raw)
        if t:
            lines.append(t)
    # The model numbered its output "1. ", "2. ", ...: that numbering is ours, not the student's.
    if len(lines) >= 2 and all(re.match(rf"{k}\.\s", t) for k, t in enumerate(lines, 1)):
        lines = [re.sub(r"^\d+\.\s+", "", t) for t in lines]
    return lines


# ---------------------------------------------------------------- flags (code heuristics)

_PAIRS = {"(": ")", "[": "]", "{": "}", "⌈": "⌉", "⌊": "⌋"}
_ALLOWED = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 "
    "+-−=<>()[]{}.,:;!?/'\"|*^_%&~"
    "≤≥≠≈≡·×÷±⌈⌉⌊⌋∀∃∈∉⊆⊂∴∵⇒→⇔←↦∞Σ∂√½⅓¼¾…⋯ℕℝℤℚℂΘθΩωαβγδΔελμπσφ"
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿᵏⁱᵃᵇᶜᵈᵉᶠᵍʰʲˡᵐᵒᵖʳˢᵗᵘᵛʷˣʸᶻ₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕₖₗₘₙₒₚₛₜᵢⱼᵣᵤᵥₓ"
)
_CALL = re.compile(r"(?<![A-Za-z])([A-Za-z])\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
DOUBT = "[?]"


def unbalanced(text: str) -> str | None:
    text = re.sub(r"^\s*\(?[0-9ivx]{1,4}\)\s", " ", text)  # the student's own numbering: "2) ...", "iii) ..."
    text = re.sub(r"^\s*[a-z]\)\s", " ", text)  # "d) ..."
    stack: list[str] = []
    for ch in text:
        if ch in _PAIRS:
            stack.append(_PAIRS[ch])
        elif ch in _PAIRS.values():
            if not stack or stack.pop() != ch:
                return "brackets do not match"
    return "a bracket is not closed" if stack else None


def odd_characters(text: str) -> list[str]:
    return sorted({ch for ch in text if ch not in _ALLOWED})


def _calls(text: str) -> list[tuple[str, str]]:
    return [(f, a.replace(" ", "")) for f, a in _CALL.findall(text)]


def neighbour_mismatch(lines: list[str], i: int, window: int = 6) -> str | None:
    """`T(n)` on this line where the lines just above use `T(n+1)` (and never `T(n)`): a likely misread."""
    here = _calls(lines[i])
    above = [c for j in range(max(0, i - window), i) for c in _calls(lines[j])]
    for f, a in here:
        if not a or (f, a) in above:
            continue
        longer = [b for g, b in above if g == f and b.startswith(a) and re.fullmatch(r"[+−-]\w+", b[len(a):])]
        if longer and not any(g == f and b == longer[0] for g, b in here):
            return f"{f}({a}) here, but the lines above use {f}({longer[0]})"
    return None


def flag_lines(lines: list[str], doubt: list[bool] | None = None) -> list[str | None]:
    """One flag (or None) per line. Several reasons are joined with '; '."""
    doubt = doubt or [False] * len(lines)
    lengths = [len(t) for t in lines]
    med = statistics.median(lengths) if lengths else 0
    flags: list[str | None] = []
    for i, t in enumerate(lines):
        why: list[str] = []
        if doubt[i] or DOUBT in t:
            why.append("the reader was not sure what is written here")
        b = unbalanced(t)
        if b:
            why.append(b)
        odd = odd_characters(t.replace(DOUBT, ""))
        if odd:
            why.append("unexpected character " + " ".join(odd))
        m = neighbour_mismatch(lines, i)
        if m:
            why.append(m)
        if i > 0 and t == lines[i - 1]:
            why.append("same as the line above: the reader may have repeated it")
        if len(lines) >= 4 and med and (len(t) < max(3, med / 5) or len(t) > max(90, 3 * med)):
            why.append("much shorter than the other lines" if len(t) < med else "much longer than the other lines")
        flags.append("; ".join(why) if why else None)
    return flags


def collapse_loops(lines: list[str], keep: int = 2) -> tuple[list[str], bool]:
    """A small model sometimes repeats one line until the token cap. Keep at most `keep` copies in a row."""
    out: list[str] = []
    looped = False
    for t in lines:
        if len(out) >= keep and all(o == t for o in out[-keep:]):
            looped = True
            continue
        out.append(t)
    return out, looped


# ---------------------------------------------------------------- the agent


def _ask(png: bytes, prompt: str, num_predict: int, keep_alive: int | str, structured: bool) -> llm.LLMReply:
    messages = [
        # Images go on the user turn directly: llm.chat's `images=` would attach them to the last message,
        # which here is the assistant prefill.
        {"role": "user", "content": prompt, "images": [base64.b64encode(png).decode()]},
        {"role": "assistant", "content": THINK_PREFILL},
    ]
    return llm.chat(
        config.VISION_MODEL,
        messages,
        role="vision",
        options={"num_predict": num_predict},
        keep_alive=keep_alive,
        format=LINES_SCHEMA if structured else None,
    )


def read_images(
    images: list[bytes],
    *,
    prompt: str | None = None,
    width: int | None = None,
    max_height: int | None = None,
    strips: int | None = None,
    grey: bool | None = None,
    num_predict: int | None = None,
) -> Transcription:
    """Transcribe one proof from one or more page images (PNG or JPEG bytes), in order."""
    start = time.perf_counter()
    opt = {**DEFAULTS}
    for k, v in (("width", width), ("max_height", max_height), ("strips", strips), ("grey", grey),
                 ("num_predict", num_predict)):
        if v is not None:
            opt[k] = v
    prompt = prompt or DEFAULT_PROMPT
    text_prompt = PROMPTS.get(prompt, prompt)  # a name from PROMPTS, or the prompt text itself
    structured = prompt == "json"

    if not images:
        return _fallback([1], start)
    texts: list[str] = []
    unsure: list[bool] = []
    pages: list[int] = []
    loop_pages: set[int] = set()
    failed: list[int] = []
    # Work out every call first so only the last one unloads the model (keep_alive 0).
    jobs: list[tuple[int, bytes]] = []
    for p, data in enumerate(images, 1):
        try:
            im = preprocess(data, width=opt["width"], max_height=opt["max_height"], grey=opt["grey"])
            for part in split_strips(im, opt["strips"]):
                jobs.append((p, to_png(part)))
        except Exception:  # not an image, truncated upload, ...
            failed.append(p)
    for k, (p, png) in enumerate(jobs):
        if p in failed:
            continue
        try:
            reply = _ask(png, text_prompt, opt["num_predict"], 0 if k == len(jobs) - 1 else "2m", structured)
        except Exception:  # model server down, timeout, ...
            failed.append(p)
            continue
        parsed = parse_structured(reply.text) if structured else None
        got, doubt = parsed if parsed is not None else (parse_reply(reply.text), [])
        kept, looped = collapse_loops(got)
        if looped:
            loop_pages.add(p)
        texts += kept
        # the model's own doubt, per line (dropped if a loop was collapsed: the positions moved)
        unsure += doubt if len(doubt) == len(kept) else [False] * len(kept)
        pages += [p] * len(kept)

    if not texts:
        return _fallback(sorted(set(failed)) or [1], start)

    flags = flag_lines(texts, unsure)
    lines: list[Line] = []
    for t, p, f in zip(texts, pages, flags):
        unreadable = t.strip() in (DOUBT, "[unreadable]", "[illegible]")
        lines.append(Line(n=0, text=t, flag=f, page=p, unreadable=unreadable))
    for p in sorted(loop_pages):
        last = max(i for i, ln in enumerate(lines) if ln.page == p)
        lines[last].flag = "; ".join(x for x in (lines[last].flag, "the reader got stuck repeating itself near "
                                                 "here: check nothing is missing below") if x)
    source = "model"
    for p in sorted(set(failed)):  # keep what was read; one flagged empty line stands in for each failed page
        at = next((i for i, ln in enumerate(lines) if (ln.page or 0) > p), len(lines))
        lines.insert(at, Line(n=0, text="", flag=FALLBACK_FLAG, page=p, unreadable=True))
        source = "fallback"
    for n, ln in enumerate(lines, 1):
        ln.n = n
    return Transcription(lines=lines, seconds=round(time.perf_counter() - start, 2), source=source)


def _fallback(pages: list[int], start: float) -> Transcription:
    lines = [Line(n=i, text="", flag=FALLBACK_FLAG, page=p, unreadable=True) for i, p in enumerate(pages, 1)]
    return Transcription(lines=lines, seconds=round(time.perf_counter() - start, 2), source="fallback")
