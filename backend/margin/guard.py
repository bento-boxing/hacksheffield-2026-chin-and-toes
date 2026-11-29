"""Validators for model-written Lean. Nothing a model wrote reaches Lean without passing these.

Created with the foundation so the Lean agent and the checker share one implementation.
Owner from here on: part 1 (checker), which may tighten these and adds the safe Python evaluator.
Each validator returns None when the text is acceptable, or a short reason when it is not.
"""

import re

# Things that have no place in a proposition or a binder list. Lean can run arbitrary code at
# elaboration time, so commands, tactic blocks, definitions and IO are all refused.
_BANNED = re.compile(
    r"#|:=|\bby\b|\bsorry\b|\bimport\b|\bopen\b|\brun_cmd\b|\bmacro\b|\belab\b|\bsyntax\b|(?i:unsafe)"
    r"|\bIO\b|\bdef\b|\btheorem\b|\blemma\b|\bexample\b|\binstance\b|\baxiom\b|\bset_option\b|\bnotation\b"
    r"|\battribute\b|\bnamespace\b|\bsection\b|\bend\b|\bdo\b|\bfrom\b|--|/-"
    # added by the checker: quotations/antiquotations, attributes, goal markers, term-level tactics and
    # escape hatches that could run code or smuggle a proof in
    r"|`|\$|@\[|⊢|\bmatch\b|\bwhere\b|\blet\b|\bhave\b|\bshow\b|\bderiving\b|\bnative_decide\b"
    r"|\bdecide\b|\bofReduceBool\b|\bLean\.|\bdbg_trace\b|\bpanic\b|\bmargin_\w*|\bstep\d+\b|\bmargin_goal\b"
    # added after the prover review (a model reply ran a shell command through `run_meta`): commands and
    # elaborators that run code, the `_root_` escape, IO monads under other names, string literals (a
    # proposition never needs one), and a match alternative, which could end the statement and let a command
    # follow it on the same line
    r"|\brun_meta\b|\brun_elab\b|\brun_tac\b|\b_root_\b|\w+%|\bBaseIO\b|\bEIO\b|\bElab\b|\bMeta\."
    r"|\bsimproc\b|\balias\b|\birreducible_def\b|\bunseal\b|\bunif_hint\b|\bcompile_def\b"
    r"|\bcount_heartbeats\b|\bsleep\b|\"|\|[^|]*=>"
    # commands that change the context of everything after them
    r"|\bvariable\b|\binclude\b|\bomit\b|\buniverse\b|\binfix[lr]?\b|\bprefix\b|\bpostfix\b"
    r"|\bmacro_rules\b|\belab_rules\b|\bdeclare_syntax_cat\b|\binitialize\b|\bbuiltin_initialize\b"
    r"|\bnoncomputable\b|\bprivate\b|\bprotected\b|\bscoped\b|\blocal\b|\babbrev\b|\bstructure\b"
    r"|\binductive\b|\bclass\b|\bopaque\b|\bmutual\b|\bexport\b|\bcalc\b|\bsuffices\b"
)
MAX_NESTING = 30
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
            if len(stack) > MAX_NESTING:
                return "nested too deeply"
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
    """A binder list: "(name : type)" groups and nothing else. Empty is fine (a question about numbers)."""
    if text is not None and not text.strip():
        return None
    problem = _common(text, 1500)
    if problem:
        return problem
    if not text.lstrip().startswith("("):
        return "binders must be bracketed groups like (n : ℕ)"
    # every top-level piece must be a bracketed group "(names : type)" or "[instance]"/"{names : type}"
    depth, start, groups = 0, None, []
    for i, ch in enumerate(text):
        if ch in "([{" and depth == 0:
            start = i
        if ch in "([{⌈⌊":
            depth += 1
        elif ch in ")]}⌉⌋":
            depth -= 1
            if depth == 0 and ch in ")]}":
                groups.append(text[start:i + 1])
        elif depth == 0 and not ch.isspace():
            return "binders must be bracketed groups like (n : ℕ)"
    for g in groups:
        if g[0] in "({" and " : " not in g and ":" not in g:
            return "each binder group needs a type"
    return None
