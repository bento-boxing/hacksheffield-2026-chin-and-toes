"""Escalation to the TA: triggers, email draft, hand-over, TA override. Spec: docs/backend-plan.md, part 5.

Pure functions: no HTTP, no storage, nothing is sent. Part 6 decides when to call them, stores the result, and
enforces the human checkpoints (the draft is written only when the student opens the offer; nothing is "sent"
before the student has opened the draft; no override without a TA note).
"""

import email.policy
import logging
import os
import re
from email.message import EmailMessage
from email.utils import parseaddr
from urllib.parse import quote

from . import checker, config, llm
from .schemas import CheckResult, EmailDraft, Escalation, EscalationTrigger, Status, StepResult, TAView

log = logging.getLogger("margin.escalation")

# Statuses that never escalate on their own: only a dispute brings them to a TA.
_QUIET = ("verified", "assumption", "note", "unreadable")
# Statuses on which margin could not settle the step at all.
_UNSETTLED = ("not_justified", "translation_failed")

HINTS_IN_LADDER = 3
_WORKING_HEADING = "My working as I wrote it"
MAX_WORKING_LINES = 25  # longer proofs: only a window around the escalated line goes into the email


# ---------------------------------------------------------------- triggers


def should_escalate(step: StepResult, *, hints_shown: int, still_stuck: bool, disputed: bool) -> EscalationTrigger | None:
    """The escalation rules, in code. Returns which trigger fired, or None.

    A trigger only creates an *offer*; the draft is written when the student opens it (part 6).
    Precedence when several hold: a dispute (it carries the student's own words), then hints used up and still
    stuck (the student is actively asking), then a step margin could not settle.
    """
    if disputed:
        return "student_dispute"
    if step.status in _QUIET:
        return None
    if hints_shown >= HINTS_IN_LADDER and still_stuck:
        return "hints_exhausted"
    if step.status in _UNSETTLED:
        return "not_justified_after_retries"
    return None


# ---------------------------------------------------------------- reason_for (part 1), with a stand-in


_TACTIC_REASON = {
    "norm_num": "Arithmetic.",
    "ring": "Algebra: both sides expand to the same thing.",
    "omega": "Integer arithmetic.",
    "linarith": "Follows from the lines above by combining inequalities.",
    "nlinarith": "Follows from the lines above by combining inequalities.",
    "hypothesis": "Uses an earlier line, and its conditions hold.",
    "log": "Log rules.",
    "simp": "Follows by simplifying, using the lines above.",
    "decide": "Checked by direct computation.",
    "positivity": "The expression is positive.",
    "field_simp": "Algebra with fractions.",
    "cancel": "Cancelling a factor that is not zero.",
}


def _lines_phrase(steps: list[int]) -> str:
    steps = sorted(set(steps))
    if len(steps) == 1:
        return f"line {steps[0]}, which has a problem"
    return "lines " + ", ".join(map(str, steps[:-1])) + f" and {steps[-1]}, which have a problem"


def _local_reason_for(
    status: Status,
    *,
    tactic: str | None = None,
    depends_on: list[int] | None = None,
    passes_with: str | None = None,
    counterexample: str | None = None,
    inconsistent: bool = False,
) -> str:
    """Stand-in for `checker.reason_for` until part 1 lands, with the wording of plan part 1, stage 6."""
    if status == "verified":
        if depends_on:
            return f"A valid step, but it rests on {_lines_phrase(depends_on)}."
        return _TACTIC_REASON.get(tactic or "", "Follows from the lines above.")
    if status == "false":
        if inconsistent:
            return "This assumption cannot hold: it contradicts the lines above."
        return f"This does not hold: {counterexample}." if counterexample else "This does not hold."
    if status == "missing_condition":
        text = f"This only holds when {pretty_condition(passes_with or '')}."
        return text + (f" For example it fails at {counterexample}." if counterexample else "")
    return {
        "not_justified": "We could not confirm this follows from the lines above. Add a step explaining why.",
        "assumption": "This is your assumption. It is taken as given.",
        "note": "No claim to check on this line.",
        "unreadable": "This line could not be read.",
        "translation_failed": "We could not turn this line into something we can check. "
        "That is our limitation, not a mistake of yours.",
    }[status]


def reason_for(status: Status, **kw) -> str:
    """The student-facing reason. Uses part 1's `checker.reason_for` once it exists, else the local stand-in."""
    try:
        return checker.reason_for(status, **kw)
    except NotImplementedError:
        return _local_reason_for(status, **kw)


def pretty_condition(passes_with: str) -> str:
    """`n >= 3` -> `n ≥ 3`, `x != 0` -> `x ≠ 0` (the grammar of StepResult.passes_with, for people)."""
    return passes_with.replace(">=", "≥").replace("<=", "≤").replace("!=", "≠")


# ---------------------------------------------------------------- the email


def _find(proof: CheckResult, step: int) -> StepResult:
    for s in proof.steps:
        if s.step == step:
            return s
    raise KeyError(f"no step {step} in this proof")


def _verdict(s: StepResult) -> str:
    """What margin concluded, in plain words, third person."""
    if s.detail.overridden_by == "ta":
        return "a TA has already accepted this line."
    if s.status == "verified":
        if s.depends_on:
            return f"it accepted the line, but says it rests on {_lines_phrase(s.depends_on)}."
        return "it accepted the line."
    if s.status == "false":
        if s.detail.inconsistent:
            return "it thinks this assumption cannot hold, because it contradicts the lines above."
        return "it thinks the line is wrong."
    if s.status == "missing_condition":
        return f"the line only holds when {pretty_condition(s.passes_with or '')}."
    return {
        "not_justified": "it could not confirm that the line follows from the lines above (it did not find it "
        "wrong either).",
        "translation_failed": "it could not turn the line into something it can check, so the line has not been "
        "checked. That is a limitation of the tool, not a verdict on the line.",
        "unreadable": "it could not read the line.",
        "assumption": "it treated the line as an assumption, taken as given.",
        "note": "it treated the line as a note, with nothing to check.",
    }[s.status]


def _canned_reason(s: StepResult) -> str:
    return reason_for(
        s.status,
        tactic=s.detail.tactic,
        depends_on=list(s.depends_on),
        passes_with=s.passes_with,
        counterexample=s.counterexample,
        inconsistent=s.detail.inconsistent,
    )


# Lean that must never reach an email (readbacks are model-written, so they are checked too).
_LEAN = re.compile(
    r"\b(Real|Nat|Int|Finset)\.\w|:=|\bsorry\b|(^|\n)\s*(theorem|lemma|example)\b|#(eval|check|print|reduce)\b"
    r"|↑|: ?[ℕℝℤ]\b|\bfun\b[^\n]*=>|\bMARGIN:|⊢"
)


def _looks_like_lean(text: str) -> bool:
    return bool(_LEAN.search(text))


def _indent(text: str, by: str = "    ") -> str:
    return "\n".join(by + line if line.strip() else line for line in text.strip().splitlines())


def _working(proof: CheckResult, step: int) -> tuple[list[StepResult], str]:
    steps = proof.steps
    if len(steps) > MAX_WORKING_LINES:
        idx = next(i for i, s in enumerate(steps) if s.step == step)
        steps = steps[max(0, idx - 8) : idx + 3]
    width = len(str(max(s.step for s in steps)))
    rows = []
    for s in steps:
        mark = "→ " if s.step == step else "  "
        rows.append(f"  {mark}{s.step:>{width}}. {s.student_line}")
    return steps, "\n".join(rows)


def _question(proof_title: str, claim: str, context: str) -> str:
    title = proof_title.strip()
    claim = claim.strip().rstrip(".")
    context = context.strip().rstrip(".")
    if claim and context:
        what = f"{claim}, where {context}"
    else:
        what = claim or context
    if title and what:
        return f"I'm working on {title}: {what}."
    if title:
        return f"I'm working on {title}."
    if what:
        return f"I'm working on a proof of {what}."
    return ""


_SUBJECT = {
    "student_dispute": "Is line {n} of my proof correct?",
    "hints_exhausted": "Stuck on line {n} of my proof",
    "not_justified_after_retries": "Question about line {n} of my proof",
}

_ASK = {
    "student_dispute": "Could you tell me whether line {n} is correct as I wrote it?",
    "hints_exhausted": "Could you point me in the right direction on line {n}? I'd rather not have the full "
    "answer, just where I'm going wrong.",
    "not_justified_after_retries": "Could you tell me whether line {n} follows from the lines above as I wrote "
    "it, and if not, what kind of justification it needs?",
}


def template_email(
    escalation: Escalation,
    proof: CheckResult,
    proof_title: str = "",
    *,
    claim: str = "",
    context: str = "",
    student_name: str = "",
) -> EmailDraft:
    """The deterministic draft. Every fact in it comes from `proof`, the escalation or the caller's arguments."""
    s = _find(proof, escalation.step)
    n = s.step
    trigger = escalation.trigger
    message = escalation.student_message.strip()

    subject = _SUBJECT[trigger].format(n=n)
    if proof_title.strip():
        subject += f" ({proof_title.strip()})"

    parts: list[str] = ["Hi,"]
    intro = _question(proof_title, claim, context)
    parts.append(
        (intro + "\n\n" if intro else "")
        + f"I checked my proof with margin, a tool that checks proofs line by line, and I'd like your opinion "
        f"on line {n}:\n\n{_indent(s.student_line)}"
    )

    facts: list[str] = []
    if s.readback.strip() and not _looks_like_lean(s.readback) and s.readback.strip() != s.student_line.strip():
        facts.append(f"- It read the line as: {s.readback.strip()}")
    facts.append(f"- Its verdict: {_verdict(s)}")
    reason = pretty_condition(s.reason.strip())
    if reason and reason != pretty_condition(_canned_reason(s)) and not _looks_like_lean(reason):
        facts.append(f"- Its reason: {reason}")
    if s.counterexample:
        label = "A case where it says the line fails" if s.status == "missing_condition" else "Its counterexample"
        facts.append(f"- {label}: {s.counterexample.strip()}")
    if proof.proved_under:
        conds = " and ".join(pretty_condition(c) for c in proof.proved_under)
        facts.append(f"- Overall, it says my proof only goes through when {conds}.")
    parts.append("What margin said:\n" + "\n".join(facts))

    if trigger == "hints_exhausted":
        para = f"I've worked through all {HINTS_IN_LADDER} of margin's hints for this line and I'm still stuck."
        if s.hints:
            para += " The hints were:\n" + "\n".join(f"  {i}. {h.strip()}" for i, h in enumerate(s.hints, 1))
        if message:
            para += "\n\nMy question:\n" + _indent(message)
    elif trigger == "student_dispute":
        if message:
            para = "I think this line may be right after all. My reasoning:\n\n" + _indent(message)
        else:
            para = "I'm not convinced margin is right about this line, but I can't say exactly why."
    else:
        if s.status in _UNSETTLED:
            para = "margin couldn't settle this line on its own, so I'd like a person to look at it."
        else:
            para = "I'd like a person to look at this line as well."
        if message:
            para += "\n\nMy question:\n" + _indent(message)
    parts.append(para)

    parts.append(_ASK[trigger].format(n=n))

    _, rows = _working(proof, n)
    shown = "" if len(proof.steps) <= MAX_WORKING_LINES else " (the lines around it)"
    parts.append(f"{_WORKING_HEADING}{shown}, line {n} marked:\n{rows}")

    parts.append("Thanks," + (f"\n{student_name.strip()}" if student_name.strip() else ""))
    return EmailDraft(subject=subject, body="\n\n".join(parts) + "\n", source="template")


def email_mode() -> str:
    """`MARGIN_TA_EMAIL_MODE`: "template" (default) or "model". Read at call time (not yet in config.py)."""
    return os.environ.get("MARGIN_TA_EMAIL_MODE", "template").strip().lower() or "template"


def draft_email(
    escalation: Escalation,
    proof: CheckResult,
    proof_title: str = "",
    *,
    claim: str = "",
    context: str = "",
    student_name: str = "",
    mode: str | None = None,
) -> EmailDraft:
    """Draft the email to the TA. The student reviews and edits it; nothing is sent from here.

    The template is the default and always the fallback. With mode "model" (or MARGIN_TA_EMAIL_MODE=model) one
    model call may polish its wording; the polish is kept only if it passes `polish_problems`.
    """
    draft = template_email(escalation, proof, proof_title, claim=claim, context=context, student_name=student_name)
    if (mode or email_mode()) != "model":
        return draft
    polished = _polish(draft, escalation, proof, proof_title=proof_title, claim=claim, context=context,
                       student_name=student_name)
    return polished or draft


# ---------------------------------------------------------------- optional model polish

_POLISH_SYSTEM = (
    "You edit emails that a university student will send to their teaching assistant about a maths proof. "
    "Improve the wording so it reads naturally, politely and briefly, in the student's voice (first person). "
    "Rules: keep every quoted line of the proof, every number and every formula exactly as written; keep the "
    "student's own words exactly; do not add any maths, facts, claims or advice; do not mention Lean or any "
    "code; do not add a sign-off or a signature (they are added later). "
    "Reply with the email body only, no subject line and no commentary."
)

_MATH_CHARS = set("=≤≥<>≠⌈⌉⌊⌋√²³₂₃₁₀+−-*/^·×÷∑Σ∞∈∀∃")


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _math_runs(text: str) -> list[str]:
    """Maximal runs of maths-looking tokens (numbers, operators, single-letter variables, T(k), log₂ ...)."""
    runs: list[str] = []
    cur: list[str] = []

    def flush():
        if any(ch.isdigit() or ch in _MATH_CHARS for tok in cur for ch in tok):
            runs.append(" ".join(cur))
        cur.clear()

    for raw in text.split():
        core = raw.rstrip(".,;:!?")  # sentence punctuation ends an expression
        tok = core.strip("\"'“”‘’")
        is_math = bool(tok) and (
            any(ch.isdigit() or ch in _MATH_CHARS for ch in tok)
            or (len(tok) == 1 and tok.isalpha() and tok.islower() and tok != "a")
        )
        if not is_math:
            flush()
            continue
        cur.append(tok)
        if core != raw:
            flush()
    flush()
    return runs


def _unwrap(tok: str) -> str:
    """Drop unbalanced outer brackets: "(FC2" -> "FC2", "T(k))" -> "T(k)"."""
    for o, c in ("()", "[]"):
        while tok.startswith(o) and tok.count(o) > tok.count(c):
            tok = tok[1:]
        while tok.endswith(c) and tok.count(c) > tok.count(o):
            tok = tok[:-1]
    return tok


def _corpus(escalation: Escalation, proof: CheckResult, *extra: str) -> str:
    bits = list(extra) + [escalation.student_message]
    for s in proof.steps:
        bits += [s.student_line, s.readback, s.reason, s.counterexample or "", s.passes_with or "",
                 pretty_condition(s.passes_with or ""), *s.hints]
    bits += proof.proved_under + [pretty_condition(c) for c in proof.proved_under]
    return "\n".join(bits)


def polish_problems(
    text: str, template: EmailDraft, escalation: Escalation, proof: CheckResult, *extra: str
) -> list[str]:
    """Why a model-polished body must be rejected (empty list = acceptable)."""
    problems = []
    body = text.strip()
    if not body:
        return ["empty"]
    if len(body) > 2 * len(template.body) + 200:
        problems.append("much longer than the template")
    if _looks_like_lean(body):
        problems.append("contains Lean")
    if re.search(r"\[[^\]\n]*(name|your|insert)[^\]\n]*\]", body, flags=re.I):
        problems.append("contains a placeholder")
    s = _find(proof, escalation.step)
    flat = _norm_ws(body)
    if f"line {s.step}" not in flat.lower():
        problems.append(f"does not name line {s.step}")
    # the line, the evidence, the student's own words and what they are asking for must all survive
    must_keep = [s.student_line, s.counterexample or "", escalation.student_message,
                 _ASK[escalation.trigger].format(n=s.step)]
    shown, _ = _working(proof, s.step)
    must_keep += [w.student_line for w in shown]
    for keep in must_keep:
        if keep.strip() and _norm_ws(keep) not in flat:
            problems.append(f"changed or dropped: {keep.strip()[:60]}")
    corpus = _corpus(escalation, proof, template.body, template.subject, *extra)
    numbers = set(re.findall(r"\d+(?:\.\d+)?", corpus))
    for num in re.findall(r"\d+(?:\.\d+)?", body):
        if num not in numbers:
            problems.append(f"new number: {num}")
    flat_corpus = _squash(corpus)
    for run in _math_runs(body):
        if _unwrap(_squash(run)) not in flat_corpus:
            problems.append(f"new expression: {run}")
    return problems


def _polish(
    draft: EmailDraft,
    escalation: Escalation,
    proof: CheckResult,
    *,
    proof_title: str,
    claim: str,
    context: str,
    student_name: str,
) -> EmailDraft | None:
    # Only the prose goes to the model (it writes 8 tokens/s); the student's working and the sign-off are
    # re-attached unchanged.
    head, sep, tail = draft.body.partition(_WORKING_HEADING)
    messages = [
        {"role": "system", "content": _POLISH_SYSTEM},
        {"role": "user", "content": head.strip()},
    ]
    try:
        reply = llm.chat(config.TEXT_MODEL, messages, role="ta", options={"num_predict": 500})
    except Exception as e:  # model down, timeout, bad reply: the template stands
        log.warning("TA email polish failed, keeping the template: %r", e)
        return None
    text = re.sub(r"<think>.*?</think>", "", reply.text, flags=re.S).strip()
    text = re.sub(r"^```\w*\n|\n```$", "", text).strip()
    text = re.sub(r"^subject:.*\n+", "", text, flags=re.I).strip()
    if sep:
        text = text + "\n\n" + sep + tail.rstrip("\n")
    problems = polish_problems(text, draft, escalation, proof, proof_title, claim, context, student_name)
    if problems:
        log.info("TA email polish rejected (%.1f s): %s", reply.seconds, "; ".join(problems))
        return None
    log.info("TA email polish accepted (%.1f s)", reply.seconds)
    return EmailDraft(subject=draft.subject, body=text + "\n", source="model")


# ---------------------------------------------------------------- hand-over


def handoff(draft: EmailDraft, to: str = "") -> tuple[str, str]:
    """Turn a reviewed draft into (mailto link, .eml text) for the student's own mail app.

    Nothing is sent: both open in the student's mail client, so this works with Wi-Fi off. `to` defaults to
    `config.TA_EMAIL`, which may be empty (the student fills it in). The .eml carries `X-Unsent: 1`, so mail
    clients that honour it (Outlook) open it as a draft ready to send.
    """
    to = _bare_address(to or config.TA_EMAIL or "")
    subject = _norm_ws(draft.subject)  # a header: never let a newline through
    body = draft.body.replace("\r\n", "\n")

    # RFC 6068: percent-encode everything (UTF-8); spaces as %20, line breaks as %0D%0A.
    link = "mailto:" + quote(to, safe="@") + "?subject=" + quote(subject, safe="") + "&body=" + quote(
        body.replace("\n", "\r\n"), safe=""
    )

    # The library picks the transfer encoding: readable 8bit while every line fits RFC 5322's 998 characters,
    # quoted-printable or base64 otherwise. Headers are written with the usual 78-character folding.
    headers_policy = email.policy.default.clone(linesep="\r\n")
    msg = EmailMessage(policy=headers_policy.clone(max_line_length=998))
    if to:
        msg["To"] = to
    msg["Subject"] = subject
    msg["X-Unsent"] = "1"
    msg.set_content(body)
    eml = msg.as_bytes(policy=headers_policy).decode("utf-8")
    return link, eml


def _bare_address(to: str) -> str:
    """"TA Name <ta@uni.ac.uk>" or "ta@uni.ac.uk" -> "ta@uni.ac.uk"; "" stays "". Anything else: ValueError."""
    to = to.strip()
    if not to:
        return ""
    if "\r" in to or "\n" in to:
        raise ValueError("not an email address")
    _, addr = parseaddr(to)
    if "@" not in addr or any(c in addr for c in " \t<>\",;"):
        raise ValueError("not an email address")
    return addr


# ---------------------------------------------------------------- TA side


def ta_view(proof: CheckResult, step: int) -> TAView:
    """Everything the TA needs to judge one step, internal detail included."""
    s = _find(proof, step)
    return TAView(
        step=s.step,
        student_line=s.student_line,
        readback=s.readback,
        status=s.status,
        reason=s.reason,
        counterexample=s.counterexample,
        passes_with=s.passes_with,
        depends_on=list(s.depends_on),
        lean=s.detail.lean,
        lean_message=s.detail.lean_message,
        tactic=s.detail.tactic,
        hints_revealed=list(s.hints),
    )


def apply_override(proof: CheckResult, step: int, note: str) -> CheckResult:
    """A TA accepts a step: return a copy of `proof` with that step verified and marked as overridden.

    - the step: `verified`, reason "Accepted by your TA: <note>", `detail.overridden_by = "ta"`, revealed hints
      cleared, and its own counterexample, passes_with, depends_on and mistake type cleared (the TA has judged
      the step as a whole; leaving them would contradict the verdict);
    - every other step that listed it in `depends_on` loses it, and so, repeatedly, does every step that listed
      a step which is now plainly verified (a chain 5 <- 6 <- 7 is cleared by accepting 5); their reasons are
      rebuilt with `reason_for` (unless a TA accepted that step too, whose reason is the TA's);
    - `proved_under` is recomputed from the remaining missing_condition steps.
    Does not run Lean, so `reaches_claim` is left as the checker found it. The input is not modified.
    """
    note = _norm_ws(note or "")
    if not note:
        raise ValueError("a TA override needs a note")
    out = proof.model_copy(deep=True)
    target = _find(out, step)

    target.status = "verified"
    target.reason = f"Accepted by your TA: {note}"
    target.counterexample = None
    target.passes_with = None
    target.depends_on = []
    target.hints = []
    target.detail.overridden_by = "ta"
    target.detail.mistake_type = None
    target.detail.inconsistent = False

    # A step stops being a problem once it is plainly verified (no depends_on of its own). Drop such steps from
    # every depends_on until nothing changes, so a chain 5 <- 6 <- 7 is cleared by accepting 5.
    rebuilt: set[int] = set()
    while True:
        clean = {s.step for s in out.steps if s.status == "verified" and not s.depends_on}
        progress = False
        for s in out.steps:
            kept = [k for k in s.depends_on if k not in clean]
            if kept != s.depends_on:
                s.depends_on = kept
                rebuilt.add(s.step)
                progress = True
        if not progress:
            break
    for s in out.steps:
        if s.step in rebuilt and s.detail.overridden_by != "ta":
            s.reason = _canned_reason(s)

    seen: list[str] = []
    for s in out.steps:
        if s.status == "missing_condition" and s.passes_with and s.passes_with not in seen:
            seen.append(s.passes_with)
    out.proved_under = seen
    return out
