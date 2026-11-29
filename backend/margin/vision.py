"""Vision agent: photos of handwriting -> numbered lines. Spec: docs/backend-plan.md, part 3.

Pipeline, per uploaded image (one model call per image, or per strip when `strips` > 1):
  preprocess (Pillow: orientation, greyscale + autocontrast, resize) -> vision model -> parse the reply
  (strip LaTeX into plain Unicode maths) -> code heuristics add flags -> numbered `Line`s.

The reader transcribes verbatim and never corrects maths. Doubt is never resolved here: a doubtful line gets a
`flag` with the reason, and the student settles it at the confirm step.

Models (config.VISION_MODEL; per-model settings in MODELS), measured on the 10-proof private test set:
  - glm-ocr (RECOMMENDED): a 0.9B OCR model, fixed prompt "Text Recognition:", 1200 px wide. 89% of characters,
    63% of lines exact (pooled). Never "corrected" a student's mistake in the pages read; its misreads are mostly
    character-level (T as π on a page, LHS as 2HS, O as 0, ceilings as [ ]), which `misread_hints` flags.
  - qwen3.5:4b: general 4B model with the LaTeX prompt. 89% / 63%, but its misreads change the maths plausibly
    (≥ read as =, ceilings as floors, brackets moved) and it needs 1 GB more memory.
  - qwen3-vl:2b (the first reader; still config's default until switched): 78% / 30%, and it silently corrects
    or drops maths. Notes on it follow.

Thinking: the `qwen3-vl:2b` tag is Qwen3-VL-2B-*Thinking* (Ollama renderer "qwen3-vl-thinking"). It ignores
`"think": false` and the `/no_think` soft switch and writes a long <think> block before every answer. Ending the
conversation with an assistant turn that already holds an empty think block (`THINK_PREFILL`) makes Ollama
continue after it, so the model answers straight away (measured: 164 -> 10 output tokens on a one-line reply).
It still sometimes writes a draft, a stray "</think>" and the answer again; `parse_reply` keeps the last part.

Speed: for qwen3-vl:2b Ollama resizes every image to about 1,100-1,200 prompt tokens whatever its pixel size;
over the 15 test pages a read took a mean of 45 s (median 43 s; 95 s for a page that looped until
`num_predict`). glm-ocr and qwen3.5:4b spend tokens in proportion to the image area (glm-ocr: ~1,330 per
megapixel), so glm-ocr is about 10 s for a short page at 800 px, about 25 s at 1200 px, and up to ~100 s for a
full A4 page at 1200 px. glm-ocr runs with a 4,096-token context, so its images are capped at `max_pixels`.
"""

from __future__ import annotations

import base64
import io
import json
import logging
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
# OCR-specialised models take a fixed task prompt and ignore free-form instructions.
PROMPTS["ocr_text"] = "Text Recognition:"
PROMPTS["ocr_formula"] = "Formula Recognition:"
DEFAULT_PROMPT = "unicode"  # best of latex / unicode / json on the three-proof comparison

# Settings for a model that is not in MODELS. Keyword arguments to read_images override any of them.
DEFAULTS = {
    "prompt": DEFAULT_PROMPT,  # a key of PROMPTS (or the prompt text itself)
    "prefill": False,  # end with an assistant turn holding an empty <think> block (for thinking-only models)
    "markdown": False,  # the model writes Markdown (**bold**), which the parser strips; never for other models,
    #                     where "x ** 2" is a power
    "width": 800,  # resize so the image is at most this wide (px)
    "max_height": 1400,  # and at most this tall; a tall page is scaled down further
    "max_pixels": 0,  # and at most this many pixels in all (0 = no limit)
    "strips": 1,  # 1 = whole page in one call; n > 1 = cut into n horizontal strips at blank rows
    "grey": True,  # greyscale + autocontrast (coloured ink becomes dark grey)
    "num_predict": 1200,  # hard cap on reply tokens per call (a 20-line page is ~600)
}

# Per-model settings, chosen by the evaluation on the private test set (see the reports on branch feat/vision).
# Looked up by exact name, then by the name before the ":" (so "glm-ocr:latest" and "glm-ocr:q8_0" match
# "glm-ocr", and any qwen3-vl tag gets the qwen3-vl entry), ignoring case and surrounding spaces.
MODELS: dict[str, dict] = {
    # Qwen3-VL-2B-Thinking: ignores "think": false, so the empty think block is prefilled.
    "qwen3-vl:2b": {"prompt": "unicode", "prefill": True},
    # GLM-OCR (0.9B, F16): an OCR model with a fixed task prompt; not a thinking model. Writes LaTeX in $ ... $
    # and Markdown bold. 1200 px wide read better overall than 800 (its image tokens grow with the area, ~1,330
    # per megapixel, so ~2x the time); strips were worse. Its context is 4,096 tokens: 2.1 MP is ~2,800 image
    # tokens, which leaves room for the prompt and a full 1,200-token reply (a 1200x1750 page).
    "glm-ocr": {"prompt": "ocr_text", "markdown": True, "width": 1200, "max_height": 2000,
                "max_pixels": 2_100_000},
    # Qwen3.5-4B: hybrid thinking model that honours "think": false (llm.chat always sends it): no prefill
    # (measured: the prefill changes nothing). Asked for LaTeX, which usually keeps fraction grouping; but on
    # some pages it answers in plain Unicode anyway and loses it ("(n+1)+0/3" for ((n+1)+0)/3).
    "qwen3.5:4b": {"prompt": "latex"},
}

log = logging.getLogger(__name__)


def _base(name: str) -> str:
    return name.split(":", 1)[0]


def model_settings(model: str | None = None) -> dict:
    """The settings for `model` (default: config.VISION_MODEL): its MODELS entry over DEFAULTS.

    Exact name first, then the name before the ":"; case and surrounding spaces are ignored. A model with no
    entry gets DEFAULTS, and a warning is logged."""
    name = (model or config.VISION_MODEL).strip().lower()
    table = {k.lower(): v for k, v in MODELS.items()}
    entry = table.get(name)
    if entry is None:
        matches = [v for k, v in table.items() if _base(k) == _base(name)]
        entry = matches[0] if matches else None
    if entry is None:
        log.warning("vision model %r has no settings in vision.MODELS; using the defaults", name)
    return {**DEFAULTS, **(entry or {})}

# ---------------------------------------------------------------- preprocessing


def preprocess(data: bytes, *, width: int = 800, max_height: int = 1400, grey: bool = True,
               max_pixels: int = 0) -> Image.Image:
    """Decode, fix the camera orientation, optionally greyscale + autocontrast, and shrink to fit."""
    return prepare(load(data), width=width, max_height=max_height, grey=grey, max_pixels=max_pixels)


def load(data: bytes) -> Image.Image:
    """Decode to RGB, upright (EXIF orientation), transparency flattened onto white."""
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    return im.convert("RGB")


def prepare(im: Image.Image, *, width: int = 800, max_height: int = 1400, grey: bool = True,
            max_pixels: int = 0) -> Image.Image:
    """Greyscale + autocontrast (optional) and shrink to fit `width` x `max_height` and `max_pixels`."""
    if grey:
        g = ImageOps.grayscale(im)
        g = ImageOps.autocontrast(g, cutoff=1)
        im = g.convert("RGB")
    scale = min(1.0, width / im.width, max_height / im.height)
    if max_pixels and im.width * im.height * scale * scale > max_pixels:
        scale = (max_pixels / (im.width * im.height)) ** 0.5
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
#
# Rule: verbatim must survive the conversion. Extra brackets never change the maths; missing ones do. So a
# fraction's numerator and denominator are bracketed unless each is a bare number or a single letter, and the
# whole fraction is bracketed unless it stands alone (between spaces, relations or brackets). A super- or
# subscript is written in Unicode only if every character has a Unicode form; otherwise ^(...) / _(...) in full.
# Anything the converter does not understand is kept visibly (\name) and the line is flagged.

_SUP = dict(zip("0123456789+-−=()nkiabcdefghjlmoprstuvwxyz", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿᵏⁱᵃᵇᶜᵈᵉᶠᵍʰʲˡᵐᵒᵖʳˢᵗᵘᵛʷˣʸᶻ"))
_SUB = dict(zip("0123456789+-−=()aehklmnopstijruvx", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₕₖₗₘₙₒₚₛₜᵢⱼᵣᵤᵥₓ"))

_SYMBOLS = {
    r"\leqslant": "≤", r"\geqslant": "≥", r"\leq": "≤", r"\geq": "≥", r"\le": "≤", r"\ge": "≥",
    r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\sim": "~", r"\equiv": "≡", r"\ll": "≪", r"\gg": "≫",
    r"\cdot": "·", r"\cdots": "⋯", r"\ldots": "…", r"\dots": "…", r"\times": "×", r"\div": "÷", r"\pm": "±",
    r"\mp": "∓", r"\ast": "*", r"\star": "⋆", r"\circ": "∘", r"\prime": "′",
    r"\lceil": "⌈", r"\rceil": "⌉", r"\lfloor": "⌊", r"\rfloor": "⌋", r"\langle": "⟨", r"\rangle": "⟩",
    r"\lvert": "|", r"\rvert": "|", r"\vert": "|", r"\mid": "|", r"\lVert": "‖", r"\rVert": "‖", r"\Vert": "‖",
    r"\forall": "∀", r"\exists": "∃", r"\in": "∈", r"\notin": "∉", r"\subseteq": "⊆", r"\subset": "⊂",
    r"\cup": "∪", r"\cap": "∩", r"\emptyset": "∅", r"\varnothing": "∅", r"\setminus": "∖",
    r"\neg": "¬", r"\lnot": "¬", r"\land": "∧", r"\wedge": "∧", r"\lor": "∨", r"\vee": "∨",
    r"\therefore": "∴", r"\because": "∵", r"\implies": "⇒", r"\Rightarrow": "⇒", r"\rightarrow": "→",
    r"\to": "→", r"\Leftrightarrow": "⇔", r"\iff": "⇔", r"\leftarrow": "←", r"\Leftarrow": "⇐", r"\mapsto": "↦",
    r"\angle": "∠", r"\triangle": "△", r"\square": "□",
    r"\infty": "∞", r"\sum": "Σ", r"\prod": "Π", r"\partial": "∂", r"\int": "∫",
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\Gamma": "Γ", r"\delta": "δ", r"\Delta": "Δ",
    r"\epsilon": "ε", r"\varepsilon": "ε", r"\zeta": "ζ", r"\eta": "η", r"\theta": "θ", r"\Theta": "Θ",
    r"\kappa": "κ", r"\lambda": "λ", r"\Lambda": "Λ", r"\mu": "μ", r"\nu": "ν", r"\xi": "ξ", r"\pi": "π",
    r"\Pi": "Π", r"\rho": "ρ", r"\sigma": "σ", r"\Sigma": "Σ", r"\tau": "τ", r"\phi": "φ", r"\varphi": "φ",
    r"\Phi": "Φ", r"\chi": "χ", r"\psi": "ψ", r"\Psi": "Ψ", r"\omega": "ω", r"\Omega": "Ω",
    r"\log": "log", r"\ln": "ln", r"\exp": "exp", r"\sin": "sin", r"\cos": "cos", r"\tan": "tan",
    r"\max": "max", r"\min": "min", r"\lim": "lim", r"\gcd": "gcd", r"\deg": "deg",
    r"\bmod": " mod ", r"\mod": " mod ", r"\colon": ":", r"\choose": " choose ",
    r"\quad": " ", r"\qquad": " ", r"\,": " ", r"\;": " ", r"\:": " ", r"\!": "", r"\ ": " ",
    r"\{": "{", r"\}": "}", r"\%": "%", r"\&": "&", r"\#": "#", r"\_": "_", r"\|": "‖",
    r"\checkmark": "", r"\hfill": "", r"\noindent": "",
}
# Commands whose argument is kept as it is (only the font or the box changes).
_PLAIN = {r"\text", r"\mathrm", r"\textrm", r"\mathit", r"\textit", r"\operatorname", r"\mathbf", r"\textbf",
          r"\boxed", r"\underline", r"\overline", r"\mbox", r"\mathcal", r"\mathsf", r"\mathscr", r"\mathfrak",
          r"\mathtt", r"\texttt", r"\emph", r"\textsf", r"\bm", r"\boldsymbol"}
_ACCENTS = {r"\hat": "̂", r"\widehat": "̂", r"\bar": "̄", r"\tilde": "̃",
            r"\widetilde": "̃", r"\vec": "⃗", r"\dot": "̇", r"\ddot": "̈"}
_SIZERS = {r"\left", r"\right", r"\big", r"\Big", r"\bigg", r"\Bigg", r"\bigl", r"\bigr", r"\Bigl", r"\Bigr",
           r"\biggl", r"\biggr", r"\displaystyle", r"\textstyle", r"\limits", r"\nolimits"}
_DROP_ARG = {r"\begin", r"\end", r"\hspace", r"\vspace", r"\tag", r"\label"}
_BLACKBOARD = {"N": "ℕ", "R": "ℝ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ"}

# A fraction "stands alone" unless the nearest non-space character on either side binds to it: a letter or digit
# written next to it (2 log₂ (n+3)/3, 1/3 n), a closing or opening bracket, a script, a root or another "/".
# + − = ≤ etc. bind more loosely than "/", so "(k²+k)/2 + k+1" needs no extra brackets.
_SCRIPTS = set("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿᵏⁱᵃᵇᶜᵈᵉᶠᵍʰʲˡᵐᵒᵖʳˢᵗᵘᵛʷˣʸᶻ₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕₖₗₘₙₒₚₛₜᵢⱼᵣᵤᵥₓ")
_BINDS_LEFT = set(")]⌉⌋/√∛∜½!'′") | _SCRIPTS  # just before the fraction
_BINDS_RIGHT = set("([⌈⌊/√∛∜½^_") | _SCRIPTS  # just after it


def _binds(ch: str, side: set[str]) -> bool:
    return bool(ch) and (ch.isalnum() or ch in side)


# A bare number, or one letter with Unicode sub/superscripts (c₂, 2ⁿ is not: that is a number and a script).
_BARE = re.compile(r"\d+(?:\.\d+)?|[A-Za-zα-ωΑ-Ω][₀₁₂₃₄₅₆₇₈₉ₐₑₕₖₗₘₙₒₚₛₜᵢⱼᵣᵤᵥₓ]*[²³]?|½")
INCOMPLETE = "incomplete LaTeX"


def _group(s: str, i: int, notes: list[str]) -> tuple[str, int]:
    """Read one TeX argument at s[i:]: a {...} group (nesting-aware), a command, or one character."""
    while i < len(s) and s[i] == " ":
        i += 1
    if i >= len(s):
        notes.append(INCOMPLETE)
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
        notes.append(INCOMPLETE)
        return s[i + 1 :], len(s)
    if s[i] == "\\":
        m = re.match(r"\\[A-Za-z]+", s[i:])
        if m:
            return m.group(0), i + len(m.group(0))
    return s[i], i + 1


def _script_arg(s: str, i: int, notes: list[str]) -> tuple[str, int]:
    """The argument of ^ or _: a {...} group, a (...) group (to its matching bracket), a signed number,
    a sign and one symbol, or one character."""
    if i < len(s) and s[i] == "(":
        depth, j = 0, i
        while j < len(s):
            if s[j] == "(":
                depth += 1
            elif s[j] == ")":
                depth -= 1
                if depth == 0:
                    return s[i + 1 : j], j + 1
            j += 1
        notes.append(INCOMPLETE)
        return s[i + 1 :], len(s)
    m = re.match(r"[+\-−]?(?:\d+(?:\.\d+)?|[A-Za-z])", s[i:]) if i < len(s) and s[i] in "+-−0123456789" else None
    if m:
        return m.group(0), i + len(m.group(0))
    return _group(s, i, notes)


def _script(text: str, table: dict[str, str], marker: str) -> str:
    """Raise/lower `text` in Unicode only if every character has a form; else write marker(...) in full."""
    text = text.strip()
    if text and all(c in table for c in text):
        return "".join(table[c] for c in text)
    if not text:
        return marker  # nothing to raise (incomplete; noted by the caller), so invent nothing
    if len(text) == 1:
        return marker + text
    return f"{marker}({text})"


def _part(t: str) -> str:
    """A numerator or denominator: bracketed unless it is a bare number or a single letter."""
    t = t.strip()
    return t if _BARE.fullmatch(t) or not t or _one_group(t) else f"({t})"


def _one_group(t: str) -> bool:
    """Is `t` a single bracketed group, "(...)" whose opening bracket closes at the very end?"""
    if not (t.startswith("(") and t.endswith(")")):
        return False
    depth = 0
    for k, ch in enumerate(t):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and k < len(t) - 1:
            return False
    return depth == 0


def _convert(s: str, notes: list[str]) -> str:
    out: list[str] = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            m = re.match(r"\\([A-Za-z]+|.)", s[i:])
            name = "\\" + (m.group(1) if m else "")
            i += len(name)
            if name in (r"\frac", r"\dfrac", r"\tfrac", r"\cfrac"):
                a, i = _group(s, i, notes)
                b, i = _group(s, i, notes)
                a, b = _convert(a, notes).strip(), _convert(b, notes).strip()
                rest = _convert(s[i:], [])  # what the rest of the line turns into
                nxt = rest[:1]
                left_free = not _binds("".join(out).rstrip()[-1:], _BINDS_LEFT)
                right_free = not _binds(rest.lstrip()[:1], _BINDS_RIGHT)
                if (a, b) == ("1", "2") and left_free and (nxt in ("", " ", "(", "[", ")", "]")):
                    out.append("½")
                elif not a or not b:
                    out.append(f"{_part(a)}/{_part(b)}")  # incomplete: noted by _group, nothing invented
                else:
                    frac = f"{_part(a)}/{_part(b)}"
                    out.append(frac if left_free and right_free else f"({frac})")
            elif name in (r"\binom", r"\dbinom", r"\tbinom"):
                a, i = _group(s, i, notes)
                b, i = _group(s, i, notes)
                out.append(f"({_convert(a, notes).strip()} choose {_convert(b, notes).strip()})")
            elif name == r"\sqrt":
                index = ""
                j = i
                while j < len(s) and s[j] == " ":
                    j += 1
                if j < len(s) and s[j] == "[":
                    k = s.find("]", j)
                    if k < 0:
                        notes.append(INCOMPLETE)
                        k = len(s)
                    index, i = _convert(s[j + 1 : k], notes).strip(), k + 1
                a, i = _group(s, i, notes)
                a = _convert(a, notes).strip()
                root = "√" if not index else {"3": "∛", "4": "∜"}.get(index, _script(index, _SUP, "^") + "√")
                rooted = root + (a if _BARE.fullmatch(a) or _one_group(a) else f"({a})")
                # √x followed by a script: (√x)², never the ambiguous √x²
                out.append(f"({rooted})" if s[i : i + 1] in ("^", "_") else rooted)
            elif name in _PLAIN:
                a, i = _group(s, i, notes)
                out.append(_convert(a, notes))
            elif name in _ACCENTS:
                a, i = _group(s, i, notes)
                a = _convert(a, notes).strip()
                out.append(a + _ACCENTS[name] if len(a) == 1 else f"{name}{{{a}}}")
                if len(a) != 1:
                    notes.append(f"could not convert {name}")
            elif name in (r"\mathbb", r"\Bbb"):
                a, i = _group(s, i, notes)
                out.append(_BLACKBOARD.get(a.strip(), a))
            elif name == r"\pmod":
                a, i = _group(s, i, notes)
                out.append(f" (mod {_convert(a, notes).strip()})")
            elif name == r"\not":
                nxt_cmd, i = _group(s, i, notes)
                neg = {"=": "≠", r"\equiv": "≢", r"\in": "∉", r"\mid": "∤", "<": "≮", ">": "≯", r"\le": "≰",
                       r"\leq": "≰", r"\ge": "≱", r"\geq": "≱", r"\subset": "⊄", r"\subseteq": "⊈"}
                if nxt_cmd in neg:
                    out.append(neg[nxt_cmd])
                else:
                    out.append(r"\not" + nxt_cmd)
                    notes.append(r"could not convert \not")
            elif name in _SIZERS:
                if i < len(s) and s[i] == ".":  # \left. / \right.
                    i += 1
                elif s[i : i + 2] in (r"\{", r"\}", r"\|"):
                    out.append({"{": "{", "}": "}", "|": "‖"}[s[i + 1]])
                    i += 2
            elif name in _DROP_ARG:
                _, i = _group(s, i, notes)  # environment names (aligned, array, ...), spacing, labels
            elif name == "\\\\":
                out.append("\n")
            elif name in _SYMBOLS:
                out.append(_SYMBOLS[name])
                # keep a space after a word-like command that runs into a letter or digit ("\log n")
                if name[1:].isalpha() and _SYMBOLS[name].isalpha() and i < len(s) and s[i] == " ":
                    out.append(" ")
                    i += 1
            else:
                # Unknown: keep it visibly, with its argument, and flag the line. Never drop content.
                notes.append(f"could not convert {name}")
                arg = ""
                if i < len(s) and s[i] == "{":
                    a, i = _group(s, i, notes)
                    arg = "{" + _convert(a, notes) + "}"
                out.append(name + arg)
        elif c in "^_":
            arg, i = _script_arg(s, i + 1, notes)
            arg = _convert(arg, notes)
            out.append(_script(arg, _SUP if c == "^" else _SUB, c))
        elif c == "{" and re.search(r"\\(choose|atop)\b", s[i:]):
            a, j = _group(s, i, notes)
            if r"\choose" in a and "{" not in a:  # {n \choose k}: keep the binomial's grouping
                out.append("(" + _convert(a, notes).strip() + ")")
                i = j
            else:
                i += 1
        elif c in "{}&":
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def latex_to_unicode(s: str) -> str:
    """Turn the LaTeX a vision model likes to write into the plain Unicode maths of `Line.text`."""
    return _convert(s, [])


_MATH_DELIMS = re.compile(r"\$\$?|\\\(|\\\)|\\\[|\\\]")


# Markdown bold: "**" not touching a letter, digit or bracket on the outside, and hugging text on the inside.
# So "**Base:**" is bold, but "x ** 2", "a**2 + b**2" and "2**(n+1)" are powers and stay as written.
_BOLD = re.compile(r"(?<![\w)\]}])\*\*(?=\S)(.+?)(?<=\S)\*\*(?![\w(\[{])")


def convert_line(raw: str, markdown: bool = False) -> tuple[str, list[str]]:
    """One reply line -> (plain Unicode text, notes). Notes say what the converter could not handle.
    `markdown`: the model writes Markdown, so **bold** markers are removed (only then)."""
    notes: list[str] = []
    t = _MATH_DELIMS.sub("", raw.strip())
    if markdown:
        t = _BOLD.sub(r"\1", t)
    # alignment markers from an aligned/align environment ("x &= 1", "&\le 2")
    t = re.sub(r"&\s*(?=[=<>≤≥≠]|\\(?:le|ge|leq|geq|neq|ne|approx|equiv|lt|gt)\b)", "", t)
    if "\\" in t or "^" in t or "_" in t:
        t = _convert(t, notes)
    # a hyphen is a minus, unless it joins two words ("non-zero")
    t = re.sub(r"(?<=([a-zA-Z]{2}))-(?=[a-zA-Z]{2})|-", lambda m: "-" if m.group(1) else "−", t)
    t = re.sub(r"\s+-\s+", " − ", t)
    t = re.sub(r"[ \t]+", " ", t).strip()
    return unicodedata.normalize("NFC", t), sorted(set(notes))


def clean_line(raw: str) -> str:
    """One reply line -> plain Unicode text (math delimiters and LaTeX removed)."""
    return convert_line(raw)[0]


_PREAMBLE = re.compile(
    r"^(here (is|are)|sure|the (handwritten )?(text|maths?|transcription)|transcription:|```)", re.IGNORECASE
)
_REFUSAL = re.compile(
    r"^\W*(i'?m sorry|i am sorry|sorry[,.!]|i cannot|i can'?t|i'?m unable|i am unable|i'?m not able|"
    r"i am not able|unfortunately|the image (is|appears) (blank|empty|unclear|too blurry))",
    re.IGNORECASE,
)


def is_refusal(text: str) -> bool:
    """A reply that declines instead of transcribing ("I'm sorry, but I can't read ...")."""
    lines = [ln for ln in strip_thinking(text).split("\n") if ln.strip()]
    return bool(lines) and len(lines) <= 3 and bool(_REFUSAL.match(lines[0].strip()))


def strip_thinking(text: str) -> str:
    """Remove reasoning the model wrote despite the prefill."""
    text = text.replace("\r\n", "\n")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # A draft, a stray "</think>", then the whole answer again: the answer is what follows the last </think>
    # (ignoring closing tags with nothing after them).
    text = re.sub(r"(\s*</think>\s*)+$", "\n", text)
    if "</think>" in text:
        head, _, tail = text.rpartition("</think>")
        text = tail if tail.strip() else head
    # A think block that is opened and never closed (cut off at the token cap) is reasoning, not lines.
    if "<think>" in text:
        text = text.split("<think>", 1)[0]
    return text


def parse_structured(text: str) -> tuple[list[str], list[bool]] | None:
    """A reply in LINES_SCHEMA form -> (lines, unsure). None when the reply is not that JSON."""
    got = parse_structured_detailed(text)
    if got is None:
        return None
    return [t for t, _, _ in got], [u for _, _, u in got]


def parse_structured_detailed(text: str) -> list[tuple[str, list[str], bool]] | None:
    try:
        items = json.loads(text)["lines"]
    except (ValueError, KeyError, TypeError):
        return None
    out: list[tuple[str, list[str], bool]] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        for t, notes in parse_reply_detailed(str(it.get("text", ""))):
            out.append((t, notes, bool(it.get("unsure"))))
    return out


def parse_reply(text: str, markdown: bool = False) -> list[str]:
    """The model's reply -> transcribed lines, in order. Removes fences, chatter and math delimiters only."""
    return [t for t, _ in parse_reply_detailed(text, markdown)]


def parse_reply_detailed(text: str, markdown: bool = False) -> list[tuple[str, list[str]]]:
    """Like `parse_reply`, with the converter's notes for each line."""
    text = strip_thinking(text)
    text = re.sub(r"^```[a-zA-Z]*\s*$", "", text, flags=re.MULTILINE)
    # Display maths split over several lines ($$\n...\n$$) or \\ line breaks: one line each.
    text = text.replace("\\\\", "\n")
    raws: list[str] = []
    for raw in text.split("\n"):
        if not raw.strip() or re.fullmatch(r"\s*(\$\$|\\\[|\\\]|```)\s*", raw):
            continue
        if not raws and _PREAMBLE.match(raw.strip()) and raw.strip().endswith(":"):
            continue  # "Here is the transcription:"
        if re.fullmatch(r"\s*\\(begin|end)\{[a-z*]+\}\s*", raw):
            continue
        raws.append(raw.strip())
    # Bullets ("- ", "* ", "• ") are the model's list markup only when every line has one; otherwise a
    # leading "- " is the student's minus sign.
    if len(raws) >= 2 and all(re.match(r"[-*•]\s", r) for r in raws):
        raws = [r[1:].lstrip() for r in raws]
    lines: list[tuple[str, list[str]]] = []
    for raw in raws:
        t, notes = convert_line(raw, markdown)
        if t:
            lines.append((t, notes))
    # The model numbered its output "1. ", "2. ", ...: that numbering is ours, not the student's.
    if len(lines) >= 2 and all(re.match(rf"{k}\.\s", t) for k, (t, _) in enumerate(lines, 1)):
        lines = [(re.sub(r"^\d+\.\s+", "", t), n) for t, n in lines]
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
STOPPED_EARLY = "the reader stopped early: lines may be missing below"
LOOP_FLAG = "the reader got stuck repeating itself near here: check nothing is missing below"
COLOUR_FLAG = "this page has writing in another colour ({}); check this line and the lines below are yours"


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


# ---- typical OCR misreads (seen from glm-ocr on the test set). Each hint asks the student what to check.

_FUNC = re.compile(r"(?<![A-Za-zα-ωΑ-Ω])([A-Za-zα-ωΑ-Ω])\s?\(")
# Greek letters that are normal as functions or operators in first-year proofs.
_GREEK_OK = set("ΘΩωΣΠΔφ")
_RELATIONS = set("=<>≤≥≠≈≡")
_SCRIPT_CHARS = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿᵏ"


def context_functions(context: str) -> set[str]:
    """Symbols the question applies like functions ("T(1) = 1, T(n) = ..." -> {"T"})."""
    return {m.group(1) for m in _FUNC.finditer(context or "")}


def _is_greek(ch: str) -> bool:
    return "α" <= ch <= "ω" or "Α" <= ch <= "Ω"


def misread_hints(lines: list[str], i: int, context_funcs: set[str] | None = None,
                  med_len: float = 0.0) -> list[str]:
    """Questions for the student about likely misreads on line i. Cheap pattern checks, no model.
    `med_len`: the median length of the other lines."""
    t = lines[i]
    hints: list[str] = []
    # A function-like symbol the question never uses (glm-ocr read every T on a page as π).
    for sym in dict.fromkeys(m.group(1) for m in _FUNC.finditer(t)):
        latin_upper = "A" <= sym <= "Z"
        if not (_is_greek(sym) or latin_upper) or sym in _GREEK_OK or sym == "O":
            continue
        if context_funcs:
            if sym not in context_funcs:
                known = "/".join(sorted(f for f in context_funcs if "A" <= f <= "Z" or _is_greek(f))) or "a symbol from the question"
                hints.append(f"Is this {sym} meant to be {known}? The question does not use {sym}")
        elif _is_greek(sym):
            others = [m.group(1) for ln in lines for m in _FUNC.finditer(ln) if "A" <= m.group(1) <= "Z"]
            guess = max(set(others), key=others.count) if others else "a letter such as T"
            hints.append(f"Is this {sym} meant to be {guess}?")
    # O(n²) read as 0 (n²): a 0 applied to a bracket of maths right after a relation.
    for m in re.finditer(r"[=<>≤≥≠]\s*0\s?\(([^()]{1,15})\)", t):
        if not re.search(r"[A-Za-z]{3,}", m.group(1)):
            hints.append("Is this 0 meant to be the letter O (big-O)?")
            break
    # c₁2ⁿ⁻¹ read as c₁, 2ⁿ⁻¹: a comma between a subscripted symbol and a power.
    m = re.search(r"([A-Za-z][₀₁₂₃₄₅₆₇₈₉]+),\s*\d+[" + _SCRIPT_CHARS + "]", t)
    if m:
        hints.append(f"Is there really a comma after {m.group(1)}?")
    # 3·1² read as 3.1²: a decimal point between a digit and a digit carrying a power.
    m = re.search(r"(\d)\.(\d+)[" + _SCRIPT_CHARS + "]", t)
    if m:
        hints.append(f"Is the . in {m.group(0)} a multiplication dot (·)?")
    # ℝ⁺ read as ℝᵗ: a number set raised to a letter.
    m = re.search(r"([ℝℕℤℚℂ])([ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ])", t)
    if m:
        hints.append(f"Is {m.group(0)} meant to be {m.group(1)}⁺?")
    # ⌈(n+1)/3⌉ read as [(n+1)/3]: square brackets around a fraction.
    if re.search(r"\[[^\[\]]*/[^\[\]]*\]", t):
        hints.append("Are these [ ] meant to be a ceiling ⌈ ⌉ or a floor ⌊ ⌋?")
    # LHS read as 2HS, nHS, ∠HS, LMS.
    m = re.search(r"(?<![A-Za-z])([A-Za-z0-9∠])\s?([HM])\s?S\b", t)
    if m and (m.group(1) + m.group(2)) not in ("LH", "RH"):
        hints.append(f"Is {m.group(0).replace(' ', '')} meant to be LHS or RHS?")
    elif "∠" in t:
        hints.append("Is ∠ meant to be the letter L?")
    # ∀n read as ln n: "ln" where the rest of the proof uses log.
    if re.search(r"(?<![A-Za-z])ln\b", t) and any("log" in ln for ln in lines) and not any(
            re.search(r"(?<![A-Za-z])ln\b", ln) for j, ln in enumerate(lines) if j != i):
        hints.append("Is this ln meant to be log, or ∀?")
    # Two rows merged into one: a long line whose last chain of relations has two or more, with no word,
    # comma or colon between them (a ≥ b ≥ c written across what were two rows).
    chains = re.split(r"[,:;→⇒]|(?<![A-Za-z])[A-Za-z]{3,}(?![A-Za-z])", t)
    if (med_len and len(t) >= 45 and len(t) >= 1.8 * med_len
            and any(sum(ch in _RELATIONS for ch in c) >= 2 for c in chains)):
        hints.append("Is this one line, or two lines run together?")
    return hints


def flag_lines(lines: list[str], doubt: list[bool] | None = None, context: str = "") -> list[str | None]:
    """One flag (or None) per line. Several reasons are joined with '; '."""
    doubt = doubt or [False] * len(lines)
    funcs = context_functions(context)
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
        odd = [c for c in odd_characters(t.replace(DOUBT, "")) if c != "∠"]  # ∠ gets its own question below
        if odd:
            why.append("unexpected character " + " ".join(odd))
        others = lengths[:i] + lengths[i + 1:]
        why += misread_hints(lines, i, funcs, statistics.median(others) if others else 0)
        m = neighbour_mismatch(lines, i)
        if m:
            why.append(m)
        if i > 0 and t == lines[i - 1]:
            why.append("same as the line above: the reader may have repeated it")
        if len(lines) >= 4 and med and (len(t) < max(3, med / 5) or len(t) > max(90, 3 * med)):
            why.append("much shorter than the other lines" if len(t) < med else "much longer than the other lines")
        flags.append("; ".join(why) if why else None)
    return flags


def _add_flag(line: Line, reason: str) -> None:
    line.flag = "; ".join(x for x in (line.flag, reason) if x)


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


# ---------------------------------------------------------------- marker ink

# Pillow HSV, all channels 0-255. Ink "strongly coloured" = saturated and not too dark to tell.
_SAT_MIN, _VAL_MIN = 90, 70
# A page "has writing in another colour" when coloured ink is at least this share of all ink and covers at
# least this share of the page (a single green tick does not count). Set from the test set; see the report.
COLOUR_SHARE_MIN = 0.12
COLOUR_AREA_MIN = 0.002
COLOUR_PIXELS_MIN = 60  # at the 400-px analysis width; a tiny or blank image never trips it


def coloured_ink(im: Image.Image) -> dict[str, float]:
    """How much of the ink is strongly coloured, by colour: {"green": share, "purple": share, ...} plus "area"
    (coloured pixels / all pixels). Black and grey ink, and paper, are not coloured."""
    small = im.convert("RGB")
    if small.width > 400:
        small = small.resize((400, max(1, round(small.height * 400 / small.width))), Image.BILINEAR)
    hsv = small.convert("HSV")
    grey = ImageOps.autocontrast(ImageOps.grayscale(small), cutoff=1)
    counts = {"green": 0, "purple": 0, "red": 0, "blue": 0}
    dark = 0
    hb, gb = hsv.tobytes(), grey.tobytes()
    for k, g in enumerate(gb):
        h, s, v = hb[3 * k], hb[3 * k + 1], hb[3 * k + 2]
        if s >= _SAT_MIN and v >= _VAL_MIN:
            deg = h * 360 / 255
            if 70 <= deg < 175:
                counts["green"] += 1
            elif 175 <= deg < 250:
                counts["blue"] += 1
            elif 250 <= deg < 330:
                counts["purple"] += 1
            else:
                counts["red"] += 1
        elif g < 120:
            dark += 1
    total_col = sum(counts.values())
    ink = total_col + dark
    out = {k: (n / ink if ink else 0.0) for k, n in counts.items()}
    out["area"] = total_col / (small.width * small.height)
    out["pixels"] = total_col
    return out


def colour_note(im: Image.Image) -> str | None:
    """The colours of a page's substantial coloured ink ("green", "green and purple"), or None."""
    c = coloured_ink(im)
    if c["area"] < COLOUR_AREA_MIN or c["pixels"] < COLOUR_PIXELS_MIN:
        return None
    names = [k for k in ("green", "purple", "blue", "red") if c[k] >= COLOUR_SHARE_MIN]
    return " and ".join(names) or None


# ---------------------------------------------------------------- the agent


def _ask(png: bytes, prompt: str, num_predict: int, keep_alive: int | str, structured: bool,
         model: str | None = None, prefill: bool = True) -> llm.LLMReply:
    messages = [
        # Images go on the user turn directly: llm.chat's `images=` would attach them to the last message,
        # which may be the assistant prefill.
        {"role": "user", "content": prompt, "images": [base64.b64encode(png).decode()]},
    ]
    if prefill:
        messages.append({"role": "assistant", "content": THINK_PREFILL})
    return llm.chat(
        model or config.VISION_MODEL,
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
    prefill: bool | None = None,
    max_pixels: int | None = None,
    markdown: bool | None = None,
    model: str | None = None,
    context: str = "",
) -> Transcription:
    """Transcribe one proof from one or more page images (PNG or JPEG bytes), in order.

    The model is `model` or config.VISION_MODEL; its settings come from `model_settings`, and any keyword
    argument given here overrides them. `context` (optional): the question's definitions and claim, as text; the
    flags use it to spot symbols the page should not have (a π where the question defines T)."""
    start = time.perf_counter()
    model = (model or config.VISION_MODEL).strip()
    opt = model_settings(model)
    for k, v in (("width", width), ("max_height", max_height), ("strips", strips), ("grey", grey),
                 ("num_predict", num_predict), ("prompt", prompt), ("prefill", prefill),
                 ("max_pixels", max_pixels), ("markdown", markdown)):
        if v is not None:
            opt[k] = v
    prompt = opt["prompt"]
    text_prompt = PROMPTS.get(prompt, prompt)  # a name from PROMPTS, or the prompt text itself
    structured = prompt == "json"

    if not images:
        return _fallback([1], start)
    failed: set[int] = set()
    colour: dict[int, str] = {}
    # Work out every call first so only the last one unloads the model (keep_alive 0).
    jobs: list[tuple[int, bytes]] = []
    for p, data in enumerate(images, 1):
        try:
            rgb = load(data)
            note = colour_note(rgb)  # before greyscaling, which would hide the colour
            if note:
                colour[p] = note
            im = prepare(rgb, width=opt["width"], max_height=opt["max_height"], grey=opt["grey"],
                         max_pixels=opt["max_pixels"])
            for part in split_strips(im, opt["strips"]):
                jobs.append((p, to_png(part)))
        except Exception:  # not an image, truncated upload, ...
            failed.add(p)

    # (text, page, notes, unsure) per line, plus the extra flags each page's lines get
    rows: list[tuple[str, int, list[str], bool]] = []
    loop_pages: set[int] = set()
    stopped_pages: set[int] = set()
    for k, (p, png) in enumerate(jobs):
        if p in failed:
            continue
        try:
            reply = _ask(png, text_prompt, opt["num_predict"], 0 if k == len(jobs) - 1 else "2m", structured,
                         model=model, prefill=opt["prefill"])
        except Exception:  # model server down, timeout, ...
            failed.add(p)
            continue
        if is_refusal(reply.text):
            failed.add(p)
            continue
        got = parse_structured_detailed(reply.text) if structured else None
        if got is None:
            got = [(t, n, False) for t, n in parse_reply_detailed(reply.text, opt["markdown"])]
        if reply.output_tokens and reply.output_tokens >= opt["num_predict"] and got:
            got = got[:-1]  # cut off at the token cap: the last line is incomplete
            stopped_pages.add(p)
        kept, looped = collapse_loops([t for t, _, _ in got])
        if looped:
            loop_pages.add(p)
            got = [(t, [], False) for t in kept]  # positions moved; the loop flag covers this page
        rows += [(t, p, n, u) for t, n, u in got]
    for p in range(1, len(images) + 1):
        if p not in failed and not any(r[1] == p for r in rows):
            failed.add(p)  # the model answered, but with nothing: as good as a failure

    if not rows:
        return _fallback(sorted(failed) or [1], start)

    texts = [r[0] for r in rows]
    flags = flag_lines(texts, [r[3] for r in rows], context=context)
    lines: list[Line] = []
    for (t, p, notes, _), f in zip(rows, flags):
        unreadable = t.strip() in (DOUBT, "[unreadable]", "[illegible]")
        ln = Line(n=0, text=t, flag=f, page=p, unreadable=unreadable)
        for note in notes:
            _add_flag(ln, "the reader wrote something we could not convert" if note != INCOMPLETE
                      else "the reader's line is incomplete")
        lines.append(ln)
    for p in sorted(loop_pages | stopped_pages):
        last = max((i for i, ln in enumerate(lines) if ln.page == p), default=None)
        if last is not None:
            _add_flag(lines[last], LOOP_FLAG if p in loop_pages else STOPPED_EARLY)
    for p, note in sorted(colour.items()):
        first = next((ln for ln in lines if ln.page == p), None)
        if first is not None:
            _add_flag(first, COLOUR_FLAG.format(note))
    source = "model"
    for p in sorted(failed):  # keep what was read; one flagged empty line stands in for each failed page
        at = next((i for i, ln in enumerate(lines) if (ln.page or 0) > p), len(lines))
        lines.insert(at, Line(n=0, text="", flag=FALLBACK_FLAG, page=p, unreadable=True))
        source = "fallback"
    for n, ln in enumerate(lines, 1):
        ln.n = n
    return Transcription(lines=lines, seconds=round(time.perf_counter() - start, 2), source=source)


def _fallback(pages: list[int], start: float) -> Transcription:
    lines = [Line(n=i, text="", flag=FALLBACK_FLAG, page=p, unreadable=True) for i, p in enumerate(pages, 1)]
    return Transcription(lines=lines, seconds=round(time.perf_counter() - start, 2), source="fallback")
