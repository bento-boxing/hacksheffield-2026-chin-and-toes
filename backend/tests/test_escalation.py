"""Part 5: escalation triggers, the TA email, the hand-over, the TA view and the override.

Inputs are built by hand from the demo's expected table (fixtures/transcriptions/demo_q1iii_tidy.json) and the
mock, because the checker (part 1) is built in parallel.
"""

import email
import email.policy
import itertools
import json
import time
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from margin import checker, config, escalation, llm
from margin.escalation import (
    apply_override,
    draft_email,
    handoff,
    polish_problems,
    should_escalate,
    ta_view,
    template_email,
)
from margin.schemas import CheckResult, Escalation, StepDetail, StepResult

FIXTURE = config.FIXTURES_DIR / "transcriptions" / "demo_q1iii_tidy.json"
TITLE = "FC2 Week 3, Q1 iii"
CEX = "n = 2: left side is 1, right side is 0"
LEAN5 = "(T ((n + 1 + 2) / 3) : ℝ) ≤ 2 * Real.logb 2 ↑((n + 1 + 2) / 3)"
MESSAGE = "I think k ≥ 2 here because n ≥ 2, so ⌈(n+1)/3⌉ ≥ 1."
HINTS = [
    "Check the range of k for which you are allowed to use the induction hypothesis.",
    "The hypothesis needs k ≥ 2. What is k = ⌈(n+1)/3⌉ when n = 2?",
    "When n = 2 you get k = 1, and T(1) = 1 is bigger than 2 log₂ 1 = 0. Which values of n does your inductive "
    "step really cover, and what is left over?",
]
STATUSES = ["verified", "false", "missing_condition", "not_justified", "unreadable", "translation_failed",
            "assumption", "note"]


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def demo_proof(*, hints5: int = 0) -> CheckResult:
    """The demo's expected result: step 5 missing_condition (n >= 3), step 6 verified resting on 5."""
    fx = _fixture()
    mock = {s["step"]: s for s in json.loads((config.REPO_DIR / "frontend/mocks/week3_proof.json").read_text())["steps"]}
    tactics = {1: "norm_num", 3: "hypothesis", 4: "omega", 6: "log", 7: "log", 8: "linarith"}
    steps = []
    for exp, line in zip(fx["expected"], fx["lines"]):
        n = exp["step"]
        s = StepResult(step=n, student_line=line, readback=mock[n]["readback"], status=exp["status"], reason="",
                       depends_on=exp.get("depends_on", []), detail=StepDetail(tactic=tactics.get(n)))
        if n == 5:
            s.passes_with = exp["passes_with"]
            s.counterexample = CEX
            s.hints = HINTS[:hints5]
            s.detail = StepDetail(lean=LEAN5, tactic="hypothesis", mistake_type="hypothesis_out_of_range",
                                  lean_message="error: MARGIN:none\nunsolved goals\nn : ℕ\nhn : 2 ≤ n\n⊢ ...")
        s.reason = escalation.reason_for(s.status, tactic=s.detail.tactic, depends_on=s.depends_on,
                                         passes_with=s.passes_with, counterexample=s.counterexample)
        steps.append(s)
    return CheckResult(steps=steps, reaches_claim=True, proved_under=list(fx["expected_summary"]["proved_under"]))


def with_status(proof: CheckResult, step: int, status: str) -> CheckResult:
    out = proof.model_copy(deep=True)
    s = out.steps[step - 1]
    s.status = status
    s.passes_with = s.counterexample = None
    s.depends_on = []
    s.reason = escalation.reason_for(status)
    if status == "translation_failed":
        s.detail.lean = None
    out.proved_under = [p.passes_with for p in out.steps if p.status == "missing_condition"]
    return out


def step(status: str, **kw) -> StepResult:
    return StepResult(step=1, student_line="x", readback="x", status=status, reason="r", **kw)


# ---------------------------------------------------------------- triggers


def expected_trigger(status, hints_shown, still_stuck, disputed):
    """The rule of plan part 5, item 1, written out independently of the implementation."""
    if disputed:
        return "student_dispute"
    if status in ("verified", "assumption", "note", "unreadable"):
        return None
    if hints_shown >= 3 and still_stuck:
        return "hints_exhausted"
    if status in ("not_justified", "translation_failed"):
        return "not_justified_after_retries"
    return None


@pytest.mark.parametrize(
    "status,hints_shown,still_stuck,disputed",
    list(itertools.product(STATUSES, [0, 1, 2, 3, 4], [False, True], [False, True])),
)
def test_trigger_grid(status, hints_shown, still_stuck, disputed):
    got = should_escalate(step(status), hints_shown=hints_shown, still_stuck=still_stuck, disputed=disputed)
    assert got == expected_trigger(status, hints_shown, still_stuck, disputed)


def test_trigger_examples():
    # the demo step: nothing until the student has used all three hints and says they are stuck
    s5 = demo_proof().steps[4]
    assert should_escalate(s5, hints_shown=0, still_stuck=False, disputed=False) is None
    assert should_escalate(s5, hints_shown=2, still_stuck=True, disputed=False) is None
    assert should_escalate(s5, hints_shown=3, still_stuck=False, disputed=False) is None
    assert should_escalate(s5, hints_shown=3, still_stuck=True, disputed=False) == "hints_exhausted"
    assert should_escalate(s5, hints_shown=0, still_stuck=False, disputed=True) == "student_dispute"
    # a step margin could not settle offers escalation straight away
    assert should_escalate(step("not_justified"), hints_shown=0, still_stuck=False, disputed=False) == \
        "not_justified_after_retries"
    assert should_escalate(step("translation_failed"), hints_shown=0, still_stuck=False, disputed=False) == \
        "not_justified_after_retries"
    # verified (even resting on a problem line), assumption, note, unreadable: only by dispute
    for st in ("verified", "assumption", "note", "unreadable"):
        assert should_escalate(step(st, depends_on=[5]), hints_shown=3, still_stuck=True, disputed=False) is None
        assert should_escalate(step(st), hints_shown=0, still_stuck=False, disputed=True) == "student_dispute"
    # a false step is for the hints first
    assert should_escalate(step("false"), hints_shown=0, still_stuck=False, disputed=False) is None


def test_override_resumes_without_escalation():
    fixed = apply_override(demo_proof(hints5=3), 5, "n = 2 is covered by the base case on line 1.")
    assert should_escalate(fixed.steps[4], hints_shown=3, still_stuck=True, disputed=False) is None


# ---------------------------------------------------------------- the email

LEAN_MARKERS = ("Real.logb", ":=", "↑", "sorry", "MARGIN", "unsolved goals", "⊢", ": ℝ")


def assert_clean(text: str):
    for bad in LEAN_MARKERS:
        assert bad not in text, bad
    assert ">=" not in text and "!=" not in text  # the passes_with grammar is shown as ≥ / ≠


def test_template_email_dispute():
    proof = demo_proof()
    d = draft_email(Escalation(step=5, trigger="student_dispute", student_message=MESSAGE), proof, TITLE,
                    claim="T(n) ≤ 2 log₂ n for all n ≥ 2", context="T(1) = 1, T(n) = T(⌈n/3⌉) + 1")
    assert d.source == "template"
    assert d.subject == "Is line 5 of my proof correct? (FC2 Week 3, Q1 iii)"
    b = d.body
    assert "FC2 Week 3, Q1 iii: T(n) ≤ 2 log₂ n for all n ≥ 2, where T(1) = 1, T(n) = T(⌈n/3⌉) + 1." in b
    assert "    By the induction hypothesis, T(k) ≤ 2 log₂ k." in b
    assert "the line only holds when n ≥ 3." in b
    assert CEX in b
    assert MESSAGE in b
    assert "only goes through when n ≥ 3" in b
    assert "Could you tell me whether line 5 is correct as I wrote it?" in b
    assert "→ 5. By the induction hypothesis" in b
    for line in _fixture()["lines"]:
        assert line in b
    assert_clean(b)
    # the canned reason repeats the verdict and counterexample, so it is not printed twice
    assert "Its reason" not in b


def test_template_email_hints_exhausted_lists_the_hints():
    d = draft_email(Escalation(step=5, trigger="hints_exhausted"), demo_proof(hints5=3), TITLE)
    assert d.subject == "Stuck on line 5 of my proof (FC2 Week 3, Q1 iii)"
    assert "all 3 of margin's hints for this line and I'm still stuck" in d.body
    for h in HINTS:
        assert h in d.body
    assert "My question" not in d.body
    assert_clean(d.body)


def test_template_email_not_justified_and_translation_failed():
    proof = with_status(demo_proof(), 7, "not_justified")
    d = draft_email(Escalation(step=7, trigger="not_justified_after_retries"), proof, TITLE)
    assert d.subject == "Question about line 7 of my proof (FC2 Week 3, Q1 iii)"
    assert "could not confirm that the line follows from the lines above" in d.body
    assert "what kind of justification it needs" in d.body
    assert_clean(d.body)

    proof = with_status(demo_proof(), 4, "translation_failed")
    d = draft_email(Escalation(step=4, trigger="not_justified_after_retries", student_message="Is k ≤ n obvious?"),
                    proof, TITLE)
    assert "has not been checked. That is a limitation of the tool" in d.body
    assert "My question:\n    Is k ≤ n obvious?" in d.body
    assert_clean(d.body)


def test_template_email_specific_reason_and_dependent_step():
    proof = demo_proof()
    proof.steps[4].reason = "The induction hypothesis only covers 2 ≤ k ≤ n, but k = ⌈(n+1)/3⌉ is 1 when n = 2."
    d = draft_email(Escalation(step=5, trigger="student_dispute"), proof)
    assert "- Its reason: The induction hypothesis only covers" in d.body
    assert "I'm not convinced margin is right" in d.body
    # a reason in the passes_with grammar is shown as ≥, and "for example" is not mistaken for Lean
    proof.steps[4].reason = "Only valid for n >= 3. For example it fails at n = 2."
    d = draft_email(Escalation(step=5, trigger="student_dispute"), proof)
    assert "- Its reason: Only valid for n ≥ 3. For example it fails at n = 2." in d.body
    assert_clean(d.body)
    assert d.subject == "Is line 5 of my proof correct?"
    d6 = draft_email(Escalation(step=6, trigger="student_dispute"), proof)
    assert "it accepted the line, but says it rests on line 5, which has a problem." in d6.body


def test_template_drops_a_lean_readback():
    proof = demo_proof()
    proof.steps[4].readback = LEAN5
    d = draft_email(Escalation(step=5, trigger="student_dispute"), proof, TITLE)
    assert "read the line as" not in d.body
    plain = demo_proof()  # with an ordinary readback (whatever the mock holds) the line is included
    assert f"- It read the line as: {plain.steps[4].readback}" in draft_email(
        Escalation(step=5, trigger="student_dispute"), plain).body
    assert_clean(d.body)


def test_template_without_title_or_claim():
    d = draft_email(Escalation(step=5, trigger="hints_exhausted"), demo_proof(), student_name="Sam")
    assert d.body.startswith("Hi,\n\nI checked my proof with margin")
    assert d.body.rstrip().endswith("Thanks,\nSam")


def test_long_proof_shows_a_window():
    proof = demo_proof()
    extra = [proof.steps[0].model_copy(update={"step": 8 + i, "student_line": f"line number {8 + i}"})
             for i in range(1, 30)]
    proof.steps += extra
    d = draft_email(Escalation(step=20, trigger="student_dispute"), proof)
    assert "(the lines around it)" in d.body
    assert "→ 20. line number 20" in d.body and "line number 12" in d.body and "line number 30" not in d.body


def test_unknown_step():
    with pytest.raises(KeyError):
        draft_email(Escalation(step=99, trigger="student_dispute"), demo_proof())
    with pytest.raises(KeyError):
        ta_view(demo_proof(), 99)


# ---------------------------------------------------------------- optional polish (model faked)


def demo_draft():
    esc = Escalation(step=5, trigger="student_dispute", student_message=MESSAGE)
    proof = demo_proof()
    return esc, proof, template_email(esc, proof, TITLE)


def test_template_passes_its_own_polish_check():
    for trig, hints in (("student_dispute", 0), ("hints_exhausted", 3), ("not_justified_after_retries", 0)):
        esc = Escalation(step=5, trigger=trig, student_message=MESSAGE)
        proof = demo_proof(hints5=hints)
        d = template_email(esc, proof, TITLE)
        assert polish_problems(d.body, d, esc, proof, TITLE) == []


def test_polish_check_rejects_additions():
    esc, proof, d = demo_draft()
    b = d.body
    assert any("new number: 12" in p for p in polish_problems(b + "\nIt also fails at n = 12.\n", d, esc, proof))
    # 7 is in the data (a line number), but n = 7 is not
    assert any("new expression: n = 7" in p for p in polish_problems(b + "\nIt fails at n = 7.\n", d, esc, proof))
    # every number exists somewhere in the proof data, but this expression does not
    assert any("new expression" in p for p in polish_problems(b + "\nSo T(1) = 3.\n", d, esc, proof))
    assert any("Lean" in p for p in polish_problems(b + "\n" + LEAN5 + "\n", d, esc, proof))
    assert any("dropped" in p for p in polish_problems(b.replace(CEX, "a small case"), d, esc, proof))
    assert any("dropped" in p for p in polish_problems(b.replace(MESSAGE, "I disagree."), d, esc, proof))
    # the live qwen3:8b polish once dropped the student's request; that must be rejected
    ask = "Could you tell me whether line 5 is correct as I wrote it?"
    assert any("dropped: Could you tell me" in p for p in polish_problems(b.replace(ask, ""), d, esc, proof))
    assert polish_problems("", d, esc, proof) == ["empty"]
    # respacing and rewording the prose are fine
    ok = b.replace("I'd like your opinion on", "could you look at").replace("n ≥ 3.", "n≥3.")
    assert polish_problems(ok, d, esc, proof) == []


def test_polish_used_only_when_it_passes(monkeypatch):
    esc, proof, d = demo_draft()
    calls = []

    sent = []

    def fake_chat(model, messages, **kw):
        calls.append(kw.get("role"))
        sent.append(messages[-1]["content"])
        return llm.LLMReply(text=edit(messages[-1]["content"]), seconds=0.1)

    monkeypatch.setattr(llm, "chat", fake_chat)

    def edit(prose):
        return prose.replace("Hi,", "Hello,")

    out = draft_email(esc, proof, TITLE, mode="model")
    assert out.source == "model" and out.body.startswith("Hello,") and out.subject == d.subject
    # only the prose went to the model; the working and sign-off come back unchanged, once
    assert "My working" not in sent[0] and "→ 5." not in sent[0]
    assert out.body == d.body.replace("Hi,", "Hello,", 1) and out.body.count("→ 5.") == 1

    def edit(prose):  # noqa: F811
        return prose + "\n\nThe fix is to start at n = 4."

    assert draft_email(esc, proof, TITLE, mode="model") == d

    def edit(prose):  # noqa: F811
        return prose + "\n\nBest wishes,\n[Your Name]"

    assert draft_email(esc, proof, TITLE, mode="model") == d
    assert calls == ["ta", "ta", "ta"]
    # the default mode never calls the model
    monkeypatch.delenv("MARGIN_TA_EMAIL_MODE", raising=False)
    assert draft_email(esc, proof, TITLE) == d and len(calls) == 3
    monkeypatch.setenv("MARGIN_TA_EMAIL_MODE", "model")

    def edit(prose):  # noqa: F811
        return prose.replace("Hi,", "Hello,")

    assert draft_email(esc, proof, TITLE).source == "model"


def test_polish_falls_back_when_model_fails(monkeypatch):
    esc, proof, d = demo_draft()

    def broken(*a, **kw):
        raise llm.LLMError("could not reach the model server")

    monkeypatch.setattr(llm, "chat", broken)
    assert draft_email(esc, proof, TITLE, mode="model") == d


# ---------------------------------------------------------------- hand-over


def test_handoff_mailto_and_eml(monkeypatch):
    monkeypatch.setattr(config, "TA_EMAIL", "")
    _, proof, d = demo_draft()
    link, eml = handoff(d, "ta.fc2@example.ac.uk")

    parts = urlsplit(link)
    assert parts.scheme == "mailto" and unquote(parts.path) == "ta.fc2@example.ac.uk"
    assert " " not in link and "\n" not in link and "+" not in link
    q = parse_qs(parts.query, strict_parsing=True)
    assert q["subject"] == [d.subject]
    assert q["body"] == [d.body.replace("\n", "\r\n")]

    msg = email.message_from_bytes(eml.encode("utf-8"), policy=email.policy.default)
    assert msg["To"] == "ta.fc2@example.ac.uk"
    assert msg["Subject"] == d.subject
    assert msg["X-Unsent"] == "1"
    assert msg.get_content_type() == "text/plain"
    assert msg.get_content().replace("\r\n", "\n") == d.body
    assert "\r\n" in eml and "\n" not in eml.replace("\r\n", "")


def test_handoff_to_defaults_to_config_and_may_be_empty(monkeypatch):
    _, _, d = demo_draft()
    monkeypatch.setattr(config, "TA_EMAIL", "")
    link, eml = handoff(d)
    assert link.startswith("mailto:?subject=")
    assert "To:" not in eml
    monkeypatch.setattr(config, "TA_EMAIL", "ta@example.ac.uk")
    link, eml = handoff(d)
    assert link.startswith("mailto:ta@example.ac.uk?subject=") and "To: ta@example.ac.uk" in eml


def parse_eml(eml: str):
    return email.message_from_bytes(eml.encode("utf-8"), policy=email.policy.default)


def test_handoff_accepts_a_display_name():
    _, _, d = demo_draft()
    for to in ("TA Name <ta@uni.ac.uk>", '"Dr. X, TA" <ta@uni.ac.uk>', "  ta@uni.ac.uk "):
        link, eml = handoff(d, to)
        assert link.startswith("mailto:ta@uni.ac.uk?subject=")
        assert parse_eml(eml)["To"] == "ta@uni.ac.uk"
    for bad in ("TA Name <ta@uni.ac.uk>\r\nBcc: x@y.z", "TA Name <no-at-sign>", "a@b, c@d"):
        with pytest.raises(ValueError):
            handoff(d, bad)


def test_eml_keeps_lines_short_with_a_very_long_message():
    proof = demo_proof()
    long_msg = ("I think k ≥ 2 here because n ≥ 2, so ⌈(n+1)/3⌉ ≥ 1, " * 40).strip()
    assert len(long_msg) > 1500 and "\n" not in long_msg
    d = draft_email(Escalation(step=5, trigger="student_dispute", student_message=long_msg), proof, TITLE)
    for draft in (d, demo_draft()[2]):
        _, eml = handoff(draft, "ta@uni.ac.uk")
        assert max(len(line.encode("utf-8")) for line in eml.split("\r\n")) <= 998
        msg = parse_eml(eml)
        assert msg["Subject"] == draft.subject
        assert msg.get_content().replace("\r\n", "\n") == draft.body
    # an ordinary draft stays readable; the long one is re-encoded by the library
    assert parse_eml(handoff(demo_draft()[2])[1])["Content-Transfer-Encoding"] == "8bit"
    assert parse_eml(handoff(d)[1])["Content-Transfer-Encoding"] in ("quoted-printable", "base64")
    unicode_subject = d.model_copy(update={"subject": "Is line 5 right? T(k) ≤ 2 log₂ k, ⌈(n+1)/3⌉ " * 3})
    msg = parse_eml(handoff(unicode_subject)[1])
    assert msg["Subject"] == _norm(unicode_subject.subject)


def _norm(s):
    return " ".join(s.split())


def test_handoff_refuses_header_injection():
    _, _, d = demo_draft()
    for bad in ("ta@example.ac.uk\r\nBcc: x@y.z", "not an address", "a@b.c>"):
        with pytest.raises(ValueError):
            handoff(d, bad)
    d2 = d.model_copy(update={"subject": "Line 5\r\nBcc: x@y.z"})
    _, eml = handoff(d2)
    assert "\r\nBcc:" not in eml


# ---------------------------------------------------------------- TA view


def test_ta_view_demo_step():
    proof = demo_proof(hints5=2)
    v = ta_view(proof, 5)
    s = proof.steps[4]
    assert (v.step, v.status, v.passes_with, v.counterexample) == (5, "missing_condition", "n >= 3", CEX)
    assert v.student_line == s.student_line and v.readback == s.readback and v.reason == s.reason
    assert v.lean == LEAN5 and v.tactic == "hypothesis" and v.lean_message.startswith("error: MARGIN:none")
    assert v.hints_revealed == HINTS[:2]
    assert ta_view(proof, 6).depends_on == [5]


# ---------------------------------------------------------------- override


def test_override_demo_step():
    before = demo_proof(hints5=3)
    snapshot = before.model_dump()
    after = apply_override(before, 5, "  n = 2 is the base case,\n so the step is only needed for n ≥ 3. ")
    assert before.model_dump() == snapshot  # the input is untouched

    s5 = after.steps[4]
    assert s5.status == "verified"
    assert s5.reason == "Accepted by your TA: n = 2 is the base case, so the step is only needed for n ≥ 3."
    assert s5.detail.overridden_by == "ta"
    assert s5.hints == [] and s5.counterexample is None and s5.passes_with is None and s5.depends_on == []
    assert s5.detail.mistake_type is None
    assert s5.detail.lean == LEAN5  # the internal record stays for the TA view

    s6 = after.steps[5]
    assert s6.status == "verified" and s6.depends_on == []
    assert s6.reason == escalation.reason_for("verified", tactic="log") == "Log rules."
    assert after.proved_under == []
    assert after.reaches_claim is True
    for i in (0, 1, 2, 3, 6, 7):
        assert after.steps[i] == before.steps[i]


def test_override_keeps_other_dependencies_and_conditions():
    proof = demo_proof()
    proof.steps[2] = proof.steps[2].model_copy(update={"status": "missing_condition", "passes_with": "n > 0",
                                                       "reason": "x"})
    proof.steps[7].depends_on = [3, 5]
    proof.steps[7].reason = escalation.reason_for("verified", depends_on=[3, 5])
    proof.steps[6].depends_on = [5]
    proof.steps[6].detail.overridden_by = "ta"
    proof.steps[6].reason = "Accepted by your TA: fine."
    proof.proved_under = ["n > 0", "n >= 3"]

    after = apply_override(proof, 5, "ok")
    assert after.steps[7].depends_on == [3]
    # whichever reason_for runs (the stand-in or part 1's), the reason is rebuilt: 3 is named, 5 is not
    r8 = after.steps[7].reason
    assert r8 == escalation.reason_for("verified", tactic="linarith", depends_on=[3])
    assert "3" in r8 and "5" not in r8
    assert after.steps[6].depends_on == [] and after.steps[6].reason == "Accepted by your TA: fine."
    assert after.proved_under == ["n > 0"]


def test_override_clears_a_dependency_chain():
    proof = demo_proof()
    proof.steps[6].depends_on = [6]  # 6 rests on 5, 7 rests on 6
    proof.steps[6].reason = escalation.reason_for("verified", depends_on=[6])
    proof.steps[7].depends_on = [3, 7]  # 8 rests on 7 and on a step that stays a problem
    proof.steps[2] = proof.steps[2].model_copy(update={"status": "not_justified", "reason": "x"})
    after = apply_override(proof, 5, "fine")
    assert [s.depends_on for s in after.steps[5:]] == [[], [], [3]]
    assert after.steps[6].reason == escalation.reason_for("verified", tactic="log") and "6" not in \
        after.steps[6].reason
    assert after.steps[7].reason == escalation.reason_for("verified", tactic="linarith", depends_on=[3])
    assert "7" not in after.steps[7].reason


def test_override_of_an_inconsistent_assumption():
    proof = demo_proof()
    s2 = proof.steps[1]
    s2.status, s2.detail.inconsistent = "false", True
    s2.reason = escalation.reason_for("false", inconsistent=True)
    proof.steps[2].depends_on = [2]
    after = apply_override(proof, 2, "The hypothesis is fine as stated.")
    assert after.steps[1].status == "verified" and after.steps[1].detail.inconsistent is False
    assert after.steps[2].depends_on == []


def test_override_needs_a_note_and_a_step():
    with pytest.raises(ValueError):
        apply_override(demo_proof(), 5, "   ")
    with pytest.raises(KeyError):
        apply_override(demo_proof(), 42, "fine")


def test_override_uses_the_real_reason_for_when_it_exists(monkeypatch):
    seen = []

    def real(status, **kw):
        seen.append((status, kw["tactic"], kw["depends_on"]))
        return "REAL"

    proof = demo_proof()
    monkeypatch.setattr(checker, "reason_for", real)
    after = apply_override(proof, 5, "fine")
    assert after.steps[5].reason == "REAL" and seen == [("verified", "log", [])]


def test_stand_in_reason_wording():
    r = escalation._local_reason_for
    assert r("missing_condition", passes_with="n >= 3", counterexample=CEX) == \
        f"This only holds when n ≥ 3. For example it fails at {CEX}."
    assert r("verified", depends_on=[5]) == "A valid step, but it rests on line 5, which has a problem."
    assert r("false", counterexample="x = 0: left side is 0, right side is 1") == \
        "This does not hold: x = 0: left side is 0, right side is 1."
    assert r("false", inconsistent=True) == "This assumption cannot hold: it contradicts the lines above."
    assert r("verified", tactic="ring") == "Algebra: both sides expand to the same thing."
    for st in STATUSES:
        assert r(st)


# ---------------------------------------------------------------- live model (optional polish)


@pytest.mark.model
def test_live_polish():
    if not config.MODEL_URL:
        pytest.skip("MODEL_URL not set")
    esc, proof, d = demo_draft()
    t = time.perf_counter()
    out = draft_email(esc, proof, TITLE, mode="model")
    print(f"\n[{out.source}, {time.perf_counter() - t:.1f} s]\n{out.body}")
    # whichever path won, the result must be clean and carry the evidence
    assert_clean(out.body)
    assert CEX in out.body and MESSAGE in out.body
    assert "Could you tell me whether line 5 is correct as I wrote it?" in out.body
