"""A student's slip kept by the Lean agent, cheaply (bug of 29 Nov, 10:18): the repair call names what the model
changed, the first Lean run waits for the repair when one is certain, the re-formalisation keeps the faithfulness
guard, and the progress messages say how many lines are in Lean and what happens next."""

import json

import pytest

from margin import lean_agent, lean_runner, llm
from margin.lean_agent import faithfulness_problem, formalise
from margin.lean_runner import LeanMessage, LeanRun
from margin.schemas import Line, ProofSpec, StepSpec
from margin.supervisor import (FINISHED, Decision, _student_decision, reformalise_progress, translated_message)
from margin import store
from tests.conftest import make_supervisor
from tests.fakes import LINES, FakeParts

CONTEXT = "T(1) = 1, T(n+1) = T(n) + 2n + 1"
CLAIM = "T(n) = n² for all n ≥ 1"
SLIP = ["Base: T(1) = 1 = 1²", "Assume T(k) = k² for some k ≥ 1", "Now, T(k+1) = T(k) + 2k + 1",
        "= k² + 2k = (k+1)²", "Q.E.D"]
BINDERS = "(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 1 ≤ m → T (m + 1) = T m + 2 * m + 1) (k : ℕ) (hk : 1 ≤ k)"
# The model's first reply in the real run: line 4 has the "+ 1" the student dropped put back.
CORRECTED_4 = "T k + 2 * k + 1 = k ^ 2 + 2 * k + 1 ∧ k ^ 2 + 2 * k + 1 = ((k : ℕ) + 1) ^ 2"
FAITHFUL_4 = "T k + 2 * k + 1 = k ^ 2 + 2 * k ∧ k ^ 2 + 2 * k = (k + 1) ^ 2"
FIRST = {"binders": BINDERS, "goal": "T (k + 1) = ((k : ℕ) + 1) ^ 2", "steps": [
    {"n": 1, "kind": "claim", "lean": "T 1 = 1 ∧ (1 : ℕ) = 1 ^ 2"},
    {"n": 2, "kind": "assumption", "lean": "T k = k ^ 2"},
    {"n": 3, "kind": "claim", "lean": "T (k + 1) = T k + 2 * k + 1"},
    {"n": 4, "kind": "claim", "lean": CORRECTED_4}]}


class FakeModel:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, model, messages, **kw):
        self.calls.append({"role": kw.get("role"), "messages": messages, "kw": kw})
        if not self.replies:
            raise llm.LLMError("no more replies")
        r = self.replies.pop(0)
        return llm.LLMReply(text=json.dumps(r, ensure_ascii=False), seconds=1.0, prompt_tokens=10, output_tokens=5)


class FakeLean:
    """run_lean stand-in that counts runs; an error on every `example` row containing one of `bad`."""

    def __init__(self, bad=(), broken=False):
        self.bad, self.broken, self.runs = bad, broken, []

    def __call__(self, src, timeout=180):
        self.runs.append(src)
        if self.broken:
            raise FileNotFoundError("lake")
        msgs = [LeanMessage("error", i + 1, 0, "unknown identifier") for i, row in enumerate(src.split("\n"))
                if row.startswith("example") and any(b in row for b in self.bad)]
        return LeanRun(exit_code=1 if msgs else 0, messages=msgs)


def run(monkeypatch, replies, *, lines=SLIP, warm=True, bad=(), broken=False):
    monkeypatch.setattr(lean_runner, "ANSWERED", warm)
    fake, lean = FakeModel(replies), FakeLean(bad, broken)
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "run_lean", lean)
    trace: list = []
    spec = formalise([Line(n=i + 1, text=t) for i, t in enumerate(lines)], CONTEXT, CLAIM, trace=trace)
    return spec, fake, lean, trace


def repair(*steps):
    return {"binders": BINDERS, "steps": [{"n": n, "lean": s} for n, s in steps]}


# ------------------------------------------------------------------ the problem says what was changed


def test_the_problem_names_the_side_and_the_number_the_model_added():
    p = faithfulness_problem("T(k) + 2k + 1 = k² + 2k = (k+1)²", CORRECTED_4)
    assert "where the line has `k² + 2k`, the statement has `k ^ 2 + 2 * k + 1`" in p
    assert "adds the number 1" in p and "even if it is wrong" in p and "State exactly what is written" in p


def test_the_problem_names_a_number_the_model_left_out():
    p = faithfulness_problem("2(2ᵏ − 1) + 1 = 2·2ᵏ − 2 + 1", "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1")
    assert "where the line has `2·2ᵏ − 2 + 1`, the statement has `2 * 2 ^ k - 1`" in p
    assert "leaves out the number 2, which the line has" in p


def test_the_problem_falls_back_to_numbers_when_the_chains_do_not_line_up():
    p = faithfulness_problem("x + 3 = 5", "x + 3 = 5 ∧ x = 2")
    assert p is not None and "does not use the same numbers as the line: it adds the number 2" in p


def test_the_guard_is_exactly_as_strict_as_before():
    """Detection is unchanged: the same lines pass, the same lines fail (only the wording of a failure is new)."""
    f = faithfulness_problem
    assert f("T(k) + 2k + 1 = k² + 2k = (k+1)²", FAITHFUL_4) is None
    assert f("T(k) + 2k + 1 = k² + 2k = (k+1)²", "T k + 2 * k + 1 = k ^ 2 + 2 * k + 1") is not None
    assert f("Base: S(1) = 1 = 1².", "S 1 = 1 ∧ (1 : ℕ) = 1 ^ 2") is None
    assert f("Assume T(k) = k² for some k ≥ 1", "T k = k ^ 2") is None
    assert f("S(k) + (2(k+1) − 1) = k² + 2k + 1", "S k + 2 * (k + 1) - 1 = k ^ 2 + 2 * (k + 1) - 1") is not None


# ------------------------------------------------------------------ one repair, one Lean run


def test_an_unfaithful_line_is_fixed_by_one_repair_and_one_lean_run(monkeypatch):
    spec, fake, lean, trace = run(monkeypatch, [FIRST, repair((4, FAITHFUL_4))])
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"]
    assert len(lean.runs) == 1  # Lean ran once, after the repair, on every statement
    assert all(f"{s} := sorry" in lean.runs[0] for s in ("T k = k ^ 2", "T (k + 1) = T k + 2 * k + 1"))
    assert "k ^ 2 + 2 * k + 1" not in lean.runs[0]  # the corrected line never reached Lean
    line4 = spec.steps[3].lean
    assert line4 is not None and "k ^ 2 + 2 * k + 1" not in line4 and "2 * k" in line4
    assert all(s.lean for s in spec.steps[:4]) and spec.attempts == 2


def test_the_unfaithful_line_is_translated_again_on_its_own_with_the_problem_named(monkeypatch):
    """What made the supervisor's retry work (the full prompt, only line 4) plus what the first reply changed, in
    the student's notation and without the rejected Lean, so the model is not steered back to it."""
    _, fake, _, _ = run(monkeypatch, [FIRST, repair((4, FAITHFUL_4))])
    call = fake.calls[1]
    assert call["kw"]["format"] == lean_agent.FORMALISE_SCHEMA
    assert call["messages"][0]["content"] == lean_agent._read("lean_system.md")
    user = call["messages"][-1]["content"]
    assert "\n4: T(k) + 2k + 1 = k² + 2k = (k+1)²" in user and "\n3: " not in user and "\n2: " not in user
    assert "Translate only lines 4." in user and "The binders are fixed: (T : ℕ → ℝ)" in user
    assert ("Line 4 may have a mistake in it. Translate all of it exactly as written, every relation and every "
            "term, keeping the mistake: an earlier translation added the number 1, which the line does not have.") \
        in user
    assert "k ^ 2 + 2 * k + 1" not in user and "`k² + 2k`" not in user  # no Lean, no fragment (both measured)


def test_with_bad_binders_the_repair_call_names_the_unfaithful_difference(monkeypatch):
    first = json.loads(json.dumps(FIRST))
    first["binders"] += " (h : False)"
    _, fake, _, _ = run(monkeypatch, [first, repair((4, FAITHFUL_4))])
    system, user = (m["content"] for m in fake.calls[1]["messages"])
    assert fake.calls[1]["kw"]["format"] == lean_agent.REPAIR_SCHEMA
    assert "did not say what the student's line says" in system and "keeping any mistake" in system
    assert "where the line has `k² + 2k`, the statement has `k ^ 2 + 2 * k + 1`" in user
    assert "adds the number 1" in user and "even if it is wrong" in user


def test_a_line_still_unfaithful_after_its_fresh_translation_costs_no_further_call(monkeypatch):
    spec, fake, lean, trace = run(monkeypatch, [FIRST, repair((4, "T k + 2 * k + 1 = k ^ 2 + 2 * k + 1")),
                                               repair((4, FAITHFUL_4))])
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"] and len(lean.runs) == 1
    assert spec.steps[3].lean is None and all(s.lean for s in spec.steps[:3])


def test_a_repair_that_changes_nothing_still_gets_its_lean_run(monkeypatch):
    spec, fake, lean, trace = run(monkeypatch, [FIRST, repair((4, CORRECTED_4))])
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"]
    assert "repair_no_change" in [e["event"] for e in trace]
    assert len(lean.runs) == 1  # the check put off before the repair happens now
    assert spec.steps[3].lean is None  # still unfaithful: never reaches the checker
    assert all(s.lean for s in spec.steps[:3])


def test_a_lean_error_found_after_the_repair_gets_the_second_repair(monkeypatch):
    first = json.loads(json.dumps(FIRST))
    first["steps"][2]["lean"] = "T (k + 1) = T k + 2 * k + BAD 1"  # also an elaboration error on line 3
    fixed3 = "T (k + 1) = T k + 2 * k + 1"
    spec, fake, lean, _ = run(monkeypatch, [first, repair((4, FAITHFUL_4)), repair((3, fixed3))], bad=["BAD"])
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair", "lean_repair"]
    assert len(lean.runs) == 2
    assert "line 3" in fake.calls[2]["messages"][-1]["content"]
    assert spec.steps[2].lean is not None and spec.steps[3].lean is not None


def test_without_a_warm_lean_the_compile_check_comes_first(monkeypatch):
    """Lean not known to work yet (no warm-up in this process): the old order, so a broken Lean never costs a
    model call."""
    spec, fake, lean, trace = run(monkeypatch, [FIRST, repair((4, FAITHFUL_4))], warm=False)
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"] and len(lean.runs) == 2
    assert "lean_deferred" not in [e["event"] for e in trace]
    spec, fake, lean, _ = run(monkeypatch, [FIRST, repair((4, FAITHFUL_4))], warm=False, broken=True)
    assert spec.source == "fallback" and len(fake.calls) == 1


def test_a_faithful_first_reply_needs_no_repair_and_one_lean_run(monkeypatch):
    first = json.loads(json.dumps(FIRST))
    first["steps"][3]["lean"] = FAITHFUL_4
    spec, fake, lean, trace = run(monkeypatch, [first])
    assert len(fake.calls) == 1 and len(lean.runs) == 1 and spec.steps[3].lean is not None
    assert "lean_deferred" not in [e["event"] for e in trace]


def test_lean_runner_marks_lean_as_answered(monkeypatch, tmp_path):
    import subprocess

    from margin import config

    monkeypatch.setattr(config, "LEAN_DIR", tmp_path)
    monkeypatch.setattr(config, "LOCK_DIR", tmp_path / "locks")  # never wait on a real Lean run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    lean_runner.run_lean("example : True := trivial")
    assert lean_runner.ANSWERED is True


def test_lean_runner_does_not_mark_a_failed_run(monkeypatch, tmp_path):
    import subprocess

    from margin import config

    monkeypatch.setattr(config, "LEAN_DIR", tmp_path)
    monkeypatch.setattr(config, "LOCK_DIR", tmp_path / "locks")  # never wait on a real Lean run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "lake: not found"))
    lean_runner.run_lean("example : True := trivial")
    assert lean_runner.ANSWERED is False


# ------------------------------------------------------------------ the supervisor's retry keeps the guard


def _previous() -> ProofSpec:
    steps = [StepSpec(step=i + 1, student_line=t, readback=t, kind=k, lean=lean) for i, (t, k, lean) in enumerate(
        zip(SLIP, ["claim", "assumption", "claim", "claim", "note"],
            ["T 1 = 1", "T k = k ^ 2", "T (k + 1) = T k + 2 * k + 1", None, None]))]
    return ProofSpec(binders=BINDERS.replace("ℕ → ℕ", "ℕ → ℝ"), steps=steps, source="model", attempts=2)


def test_reformalise_never_accepts_a_corrected_line(monkeypatch):
    monkeypatch.setattr(lean_runner, "ANSWERED", True)
    fake, lean = FakeModel([{"binders": BINDERS, "goal": "", "steps": [{"n": 4, "kind": "claim",
                                                                        "lean": CORRECTED_4}]}]), FakeLean()
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "run_lean", lean)
    trace: list = []
    spec = formalise([Line(n=i + 1, text=t) for i, t in enumerate(SLIP)], CONTEXT, CLAIM, only_steps=[4],
                     previous=_previous(), trace=trace)
    assert spec.steps[3].lean is None and {"event": "unfaithful", "lines": [4]} in trace
    assert lean.runs == []  # nothing left to compile


def test_reformalise_accepts_a_faithful_line(monkeypatch):
    fake = FakeModel([{"binders": BINDERS, "goal": "", "steps": [{"n": 4, "kind": "claim", "lean": FAITHFUL_4}]}])
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "run_lean", FakeLean())
    spec = formalise([Line(n=i + 1, text=t) for i, t in enumerate(SLIP)], CONTEXT, CLAIM, only_steps=[4],
                     previous=_previous())
    assert spec.steps[3].lean is not None and "k ^ 2 + 2 * k + 1" not in spec.steps[3].lean


# ------------------------------------------------------------------ progress sentences


def _spec(leans: dict[int, str | None], notes=()) -> ProofSpec:
    return ProofSpec(binders="(n : ℕ)", steps=[
        StepSpec(step=n, student_line="x", readback="x", kind="note" if n in notes else "claim", lean=lean)
        for n, lean in leans.items()])


def test_translated_message_counts_lines_still_without_lean():
    assert translated_message(_spec({1: "a", 2: "b", 3: None}, notes=[3])) == FINISHED["formalise"] \
        == "Lines turned into Lean."
    assert translated_message(_spec({1: "a", 2: "b", 3: "c", 4: None, 5: None}, notes=[5])) == \
        "Lines turned into Lean, except line 4."
    assert translated_message(_spec({1: None, 2: "b", 3: None})) == "Lines turned into Lean, except lines 1 and 3."
    assert translated_message(_spec({1: None, 2: None})) == "None of the lines could be turned into Lean."
    assert translated_message(None) == FINISHED["formalise"]


def _session(sup, spec, **flags):
    s = sup.create_session(lines=SLIP, context=CONTEXT, claim=CLAIM)

    def put(x):
        x.spec = spec
        for k, v in flags.items():
            setattr(x, k, v)

    return store.mutate(s.id, put)


def test_the_retry_decision_says_what_happens_next():
    sup = make_supervisor(FakeParts())
    s = _session(sup, _spec({1: "a", 2: "b", 3: "c", 4: None, 5: None}, notes=[5]))
    assert _student_decision(Decision("reformalise", "", "lean"), s) == "Translating line 4 again."
    assert reformalise_progress(s) == "Turning line 4 into Lean again..."
    bad = _session(sup, _spec({1: "a", 2: "b"}), guard_problems={0: "binders"})
    assert _student_decision(Decision("reformalise", "", "lean"), bad) == "Translating the proof again."
    assert reformalise_progress(bad) == "Turning your lines into Lean again..."


def test_the_check_decision_is_honest_about_lines_without_lean():
    sup = make_supervisor(FakeParts())
    still = _session(sup, _spec({1: "a", 2: None, 3: "c", 4: None}), reformalised=True)
    assert _student_decision(Decision("check", "", "checker"), still) == \
        "Lines 2 and 4 could not be turned into Lean. Checking the other lines."
    done = _session(sup, _spec({1: "a", 2: "b"}))
    assert _student_decision(Decision("check", "", "checker"), done) == "Every line is ready."


def test_the_progress_stream_of_a_retry(monkeypatch):
    """The whole sequence the student sees when line 4 needs the supervisor's retry, and the retry works."""
    parts = FakeParts()
    parts.untranslated_first = [7]
    sup = make_supervisor(parts)
    s = sup.create_session(lines=LINES, context=CONTEXT, claim=CLAIM)
    sup.confirm_lines(s.id, [{"text": t} for t in LINES])
    sup.wait(s.id, timeout=10)
    msgs = [(e["agent"], e["phase"], e["message"]) for e in sup.events.since(s.id, 0)
            if e["agent"] in ("lean", "supervisor") and e["phase"] in ("start", "end", "decision")]
    lean_ends = [m for a, p, m in msgs if a == "lean" and p == "end"]
    assert lean_ends == ["Lines turned into Lean, except line 7.", "Lines turned into Lean."]
    decided = [m for a, p, m in msgs if a == "supervisor"]
    assert "Translating line 7 again." in decided and "Every line is ready." in decided
    assert not any("could not" in m for m in decided)
    assert ("lean", "start", "Turning line 7 into Lean again...") in msgs
