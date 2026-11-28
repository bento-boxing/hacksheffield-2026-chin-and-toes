"""Validators for model-written Lean. Nothing a model wrote reaches Lean without passing these.

Created with the foundation so the Lean agent and the checker share one implementation.
Owner from here on: part 1 (checker), which may tighten these and adds the safe Python evaluator.
Each validator returns None when the text is acceptable, or a short reason when it is not.
"""

import re

# Things that have no place in a proposition or a binder list. Lean can run arbitrary code at
# elaboration time, so commands, tactic blocks, definitions and IO are all refused.
_BANNED = re.compile(
    r"#|:=|\bby\b|\bsorry\b|\bimport\b|\bopen\b|\brun_cmd\b|\bmacro\b|\belab\b|\bsyntax\b|\bunsafe\b"
    r"|\bIO\b|\bdef\b|\btheorem\b|\blemma\b|\bexample\b|\binstance\b|\baxiom\b|\bset_option\b|\bnotation\b"
    r"|\battribute\b|\bnamespace\b|\bsection\b|\bend\b|\bdo\b|\bfrom\b|--|/-"
)
_PAIRS = {")": "(", "]": "[", "}": "{", "⌉": "⌈", "⌋": "⌊"}


def _common(text: str, limit: int) -> str | None:
    if not text or not text.strip():
        return "empty"
    if len(text) > limit:
        return "too long"
    if "\n" in text or "\r" in text:
        return "must be a single line"
    m = _BANNED.search(text)
    if m:
        return f"not allowed here: {m.group(0)!r}"
    stack: list[str] = []
    for ch in text:
        if ch in _PAIRS.values():
            stack.append(ch)
        elif ch in _PAIRS:
            if not stack or stack.pop() != _PAIRS[ch]:
                return "unbalanced brackets"
    if stack:
        return "unbalanced brackets"
    return None


def validate_lean_prop(text: str) -> str | None:
    """A single Lean proposition, e.g. "T (n + 1) = T ((n + 1 + 2) / 3) + 1"."""
    return _common(text, 600)


def validate_binders(text: str) -> str | None:
    """A binder list: one or more "(name : type)" groups and nothing else."""
    problem = _common(text, 1500)
    if problem:
        return problem
    if not text.lstrip().startswith("("):
        return "binders must be bracketed groups like (n : ℕ)"
    return None
