"""Lean agent (part 2). Pure-code tests use recorded/fake model replies; `lean` and `model` tests are marked."""

import json
import os
import shutil
from pathlib import Path

import pytest

from margin import config, lean_agent, llm
from margin.lean_agent import (
    expand_chains,
    formalise,
    golden_lookup,
    last_expression,
    lean_to_text,
    parse_reply,
    presort,
    variables_from_binders,
)
from margin.schemas import Line, ProofSpec

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "transcriptions"
GOLDEN = Path(__file__).resolve().parent / "data" / "golden"
RECORDED = Path(__file__).resolve().parent / "data" / "recorded"


def load(pid):
    d = json.loads((FIX / f"{pid}.json").read_text(encoding="utf-8"))
    return [Line(n=i + 1, text=t) for i, t in enumerate(d["lines"])], d["context"], d["claim"]


# ------------------------------------------------------------------ chain expansion


def test_chain_takes_last_expression_of_previous_line():
    out = expand_chains(["T(k+1) = T(k) + (3(k+1)−2)", "≥ ½(3k²−k) + 3k+1", "= ½(3k²−k+6k+2)"])
    assert out == ["T(k+1) = T(k) + (3(k+1)−2)", "T(k) + (3(k+1)−2) ≥ ½(3k²−k) + 3k+1",
                   "½(3k²−k) + 3k+1 = ½(3k²−k+6k+2)"]


def test_chain_ignores_brackets_labels_and_prose():
    assert last_expression("T(1) = (1² + 1)/2 = 2/2 = 1 (RHS)") == "1"
    assert last_expression("Assume T(k) = 2ᵏ − 1 for some k ≥ 1") == "2ᵏ − 1"
    assert last_expression("So T(n+1) ≤ 2 log₂(n+1), which completes the induction.") == "2 log₂(n+1)"
    assert last_expression("f(a = b)") is None  # relation only inside brackets
    assert last_expression("(n+1)/3 ≤ n, so") is None
    assert last_expression("hence if true for k, then true for k+1.") is None


def test_chain_skips_connective_and_side_remark_lines():
    lines = ["T(n+1) = T(⌈(n+1)/3⌉) + 1", "(n+1)/3 ≤ n, so", "≥ ½ log(⌈(n+1)/3⌉) + 1",
             "since a ≥ b → log a ≥ log b", "≥ ½ log((n+1)/3) + 1"]
    out = expand_chains(lines)
    assert out[2] == "T(⌈(n+1)/3⌉) + 1 ≥ ½ log(⌈(n+1)/3⌉) + 1"
    assert out[4] == "½ log(⌈(n+1)/3⌉) + 1 ≥ ½ log((n+1)/3) + 1"


def test_chain_keeps_count_and_first_line():
    lines = ["= 3", "x = 2", "", "≤ 4"]
    out = expand_chains(lines)
    assert len(out) == 4 and out[0] == "= 3" and out[3] == "2 ≤ 4"


def test_chain_multi_relation_line_is_kept_whole():
    out = expand_chains(["r(k+1) = 3r(k) + 2", "= 3(3ᵏ − 1) + 2", "= 3ᵏ⁺¹ − 3 + 2 = 3ᵏ⁺¹ − 1"])
    assert out[2] == "3(3ᵏ − 1) + 2 = 3ᵏ⁺¹ − 3 + 2 = 3ᵏ⁺¹ − 1"


# ------------------------------------------------------------------ sorting lines


def test_presort_notes_unreadable_and_restated_claim():
    lines, _, claim = load("fc2_sgt_w3_q2")
    kinds = presort(lines, expand_chains([l.text for l in lines]), claim)
    assert kinds == {12: "note"}  # "hence if true for k, then true for k+1." has no relation
    lines = [Line(n=1, text="iii) T(n) ≤ 2 log₂ n   ∀n ≥ 2"), Line(n=2, text="Q.E.D."),
             Line(n=3, text="T(2) = 2", unreadable=True), Line(n=4, text="Assume T(k) ≤ 2 log₂ k"),
             Line(n=5, text="∴ 126 × 10 × 3 × 2 = 7560 words.")]
    kinds = presort(lines, [l.text for l in lines], "T(n) ≤ 2 log₂ n for all n ≥ 2")
    assert kinds == {1: "note", 2: "note", 3: "unreadable"}
    # a claim with no relation (a number) never turns a line into a note
    assert presort(lines[4:], [lines[4].text], "7560") == {}


# ------------------------------------------------------------------ code-side readbacks and variables


def test_readback_from_lean():
    f = ["T"]
    assert lean_to_text("∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k", f) == \
        "for all k with 2 ≤ k, k ≤ n: T(k) ≤ 2·log₂ k"
    assert lean_to_text("T (n + 1) = T ((n + 1 + 2) / 3) + 1", f) == "T(n + 1) = T(⌈(n + 1)/3⌉) + 1"
    assert lean_to_text("T k ≥ (3 * (k : ℝ) ^ 2 - k) / 2", f) == "T(k) ≥ (3·k² - k) / 2"


def test_variables_from_binders():
    vs = variables_from_binders("(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1) "
                                "(n : ℕ) (hn : 2 ≤ n) (x : ℝ) (hx : x > 0)")
    assert [(v.name, v.type, v.min) for v in vs] == [("n", "nat", 2), ("x", "real", None)]


# ------------------------------------------------------------------ parsing the model's reply


def test_parse_reply_full_truncated_and_garbage():
    full = '{"binders": "(n : ℕ)", "goal": "n = n", "steps": [{"n": 1, "kind": "claim", "lean": "n = n"}]}'
    assert parse_reply(full)["steps"][0]["lean"] == "n = n"
    cut = ('{"binders": "(T : ℕ → ℝ) (k : ℕ)", "goal": "T k = 1", "steps": [{"n": 1, "kind": "claim", '
           '"lean": "T 1 = 1"}, {"n": 2, "kind": "assumption", "lean": "T k = (k')
    d = parse_reply(cut)
    assert d["binders"] == "(T : ℕ → ℝ) (k : ℕ)" and [s["n"] for s in d["steps"]] == [1]
    assert parse_reply("I cannot do that") is None
    assert parse_reply("[1, 2]") is None


# ------------------------------------------------------------------ the pipeline with a fake model and fake Lean


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, model, messages, **kw):
        self.calls.append({"role": kw.get("role"), "messages": messages, "kw": kw})
        if not self.replies:
            raise llm.LLMError("no more replies")
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return llm.LLMReply(text=r if isinstance(r, str) else json.dumps(r, ensure_ascii=False), seconds=1.0,
                            prompt_tokens=100, output_tokens=50)


def fake_compiler(bad):
    """compile_check stand-in: a statement is bad if it contains any string in `bad`."""
    def check(binders, statements, trace=None):
        if any(b in binders for b in bad):
            return "bad binders", {k: "binders failed" for k in statements}
        return None, {k: "unknown identifier" for k, s in statements.items() if any(b in s for b in bad)}
    return check


HANOI_REPLY = {
    "binders": "(T : ℕ → ℝ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 1 ≤ m → T (m + 1) = 2 * T m + 1) (k : ℕ) (hk : 1 ≤ k)",
    "goal": "T (k + 1) = 2 ^ (k + 1) - 1",
    "steps": [
        {"n": 1, "kind": "claim", "lean": "T 1 = 1"},
        {"n": 2, "kind": "claim", "lean": "(2 : ℝ) ^ 1 - 1 = 1"},
        {"n": 3, "kind": "assumption", "lean": "T k = 2 ^ k - 1"},
        {"n": 4, "kind": "claim", "lean": "T (k + 1) = 2 * T k + 1"},
        {"n": 5, "kind": "claim", "lean": "2 * T k + 1 = 2 * (2 ^ k - 1) + 1"},
        {"n": 6, "kind": "claim", "lean": "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - BAD"},
        {"n": 7, "kind": "claim", "lean": "2 * 2 ^ k - 1 = 2 ^ (k + 1) - 1"},
    ],
}


def test_formalise_happy_path_numbering_and_sources(monkeypatch):
    lines, ctx, claim = load("fc2_notes_w3_hanoi")
    reply = json.loads(json.dumps(HANOI_REPLY))
    reply["steps"][5]["lean"] = "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1"
    fake = FakeModel([reply])
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "compile_check", fake_compiler([]))
    spec = formalise(lines, ctx, claim)
    assert [s.step for s in spec.steps] == list(range(1, 9))
    assert [s.student_line for s in spec.steps] == [l.text for l in lines]
    assert spec.source == "model" and spec.attempts == 1 and len(fake.calls) == 1
    assert spec.steps[2].kind == "assumption" and spec.steps[7].kind == "note" and spec.steps[7].lean is None
    assert spec.steps[4].readback == "2·T(k) + 1 = 2·(2^k - 1) + 1"
    assert [(v.name, v.min) for v in spec.variables] == [("k", 1)]
    # Q.E.D. was never sent; the chain line was sent expanded
    sent = fake.calls[0]["messages"][-1]["content"]
    assert "Q.E.D." not in sent and "5: 2T(k) + 1 = 2(2ᵏ − 1) + 1" in sent
    assert fake.calls[0]["kw"]["format"] == lean_agent.FORMALISE_SCHEMA
    assert fake.calls[0]["kw"]["options"]["num_predict"] == lean_agent.num_predict_for(7)


def test_formalise_repairs_only_failures_then_gives_up(monkeypatch):
    lines, ctx, claim = load("fc2_notes_w3_hanoi")
    still_bad = {"binders": HANOI_REPLY["binders"], "steps": [{"n": 6, "lean": "still BAD"}]}
    fake = FakeModel([HANOI_REPLY, still_bad, still_bad])
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "compile_check", fake_compiler(["BAD"]))
    spec = formalise(lines, ctx, claim)
    assert spec.attempts == 3 and [c["role"] for c in fake.calls] == ["lean", "lean_repair", "lean_repair"]
    repair_msg = fake.calls[1]["messages"][-1]["content"]
    assert "line 6" in repair_msg and "line 5" not in repair_msg  # only the failing statement
    assert spec.steps[5].lean is None and spec.steps[5].kind == "claim"  # -> translation_failed, not blamed
    assert spec.steps[5].readback == "2(2ᵏ − 1) + 1 = 2·2ᵏ − 1"  # the expanded line: nothing was checked
    assert all(s.lean for s in spec.steps if s.step in (1, 2, 3, 4, 5, 7))


def test_formalise_repair_succeeds(monkeypatch):
    lines, ctx, claim = load("fc2_notes_w3_hanoi")
    fixed = {"binders": HANOI_REPLY["binders"], "steps": [{"n": 6, "lean": "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1"}]}
    fake = FakeModel([HANOI_REPLY, fixed])
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "compile_check", fake_compiler(["BAD"]))
    spec = formalise(lines, ctx, claim)
    assert spec.attempts == 2 and spec.steps[5].lean == "(2 * (2 ^ k - 1) + 1 : ℝ) = 2 * 2 ^ k - 1"


def test_fallback_when_model_unreachable_or_unusable(monkeypatch):
    lines, ctx, claim = load("fc2_notes_w3_hanoi")
    for reply in (llm.LLMError("down"), "not json at all", {"binders": "", "goal": "", "steps": []}):
        monkeypatch.setattr(llm, "chat", FakeModel([reply]))
        spec = formalise(lines, ctx, claim)
        assert spec.source == "fallback" and len(spec.steps) == 8
        assert all(s.lean is None for s in spec.steps)
        assert spec.steps[7].kind == "note"


def test_golden_store_matches_after_collapsing_whitespace(monkeypatch):
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    spaced = [Line(n=l.n, text="  " + l.text.replace(" ", "   ") + " ") for l in lines]
    monkeypatch.setattr(config, "GOLDEN", True)
    monkeypatch.setattr(llm, "chat", FakeModel([]))  # any model call would raise
    spec = formalise(spaced, ctx, claim, golden_dir=GOLDEN)
    assert spec.source == "golden" and spec.attempts == 0 and len(spec.steps) == 13
    assert golden_lookup(lines[:-1], GOLDEN) is None


def test_golden_off_calls_model(monkeypatch):
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    monkeypatch.setattr(config, "GOLDEN", False)
    monkeypatch.setattr(llm, "chat", FakeModel([llm.LLMError("down")]))
    assert formalise(lines, ctx, claim, golden_dir=GOLDEN).source == "fallback"


def test_only_steps_reformalises_just_those(monkeypatch):
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    prev = golden_lookup(lines, GOLDEN).model_copy(update={"source": "model", "attempts": 1})
    steps = [s.model_copy(update={"lean": None}) if s.step == 7 else s for s in prev.steps]
    prev = prev.model_copy(update={"steps": steps})
    new7 = "(3 * (k : ℝ) ^ 2 - k) / 2 + 3 * k + 1 = (3 * (k : ℝ) ^ 2 - k + 6 * k + 2) / 2"
    fake = FakeModel([{"binders": prev.binders, "goal": prev.goal, "steps": [
        {"n": 7, "kind": "claim", "lean": new7}, {"n": 8, "kind": "claim", "lean": "1 = 1"}]}])
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "compile_check", fake_compiler([]))
    spec = formalise(lines, ctx, claim, only_steps=[7], previous=prev)
    assert spec.steps[6].lean == new7 and spec.attempts == 2 and len(fake.calls) == 1
    assert spec.steps[7].lean == prev.steps[7].lean  # step 8 kept although the model also sent one
    assert "Translate only lines 7" in fake.calls[0]["messages"][-1]["content"]


def test_guard_rejection_goes_to_repair(monkeypatch):
    """A model statement the guard refuses is handled like an elaboration failure (no Lean run for it)."""
    runs = []
    monkeypatch.setattr(lean_agent, "run_lean", lambda src, timeout=180: runs.append(src) or
                        type("R", (), {"errors": [], "timed_out": False, "exit_code": 0, "raw": "", "seconds": 0})())
    b_err, errs = lean_agent.compile_check("(n : ℕ)", {"1": "n = n := by simp", "2": "n + 0 = n"})
    assert b_err is None and errs["1"].startswith("guard:") and "2" not in errs
    assert "by simp" not in runs[0] and "example (n : ℕ) : n + 0 = n := sorry" in runs[0]


def test_types_pass_makes_polynomial_proofs_real():
    f = ["T"]
    assert lean_agent.realify_binders("(T : ℕ → ℕ) (hT1 : T 1 = 1) (k : ℕ)") == "(T : ℕ → ℝ) (hT1 : T 1 = 1) (k : ℕ)"
    assert lean_agent.realify("(3 * k ^ 2 - k) / 2 + 1 = (3 * k ^ 2 + 2) / 2", f) == \
        "((3 * k ^ 2 - k) / 2 + 1 : ℝ) = (3 * k ^ 2 + 2) / 2"
    assert lean_agent.realify("T 1 = 1 ∧ 1 ≥ (3 - 1) / 2", f) == "T 1 = 1 ∧ (1 : ℝ) ≥ (3 - 1) / 2"
    assert lean_agent.realify("(2 : ℝ) ^ 1 - 1 = 1", f) == "(2 : ℝ) ^ 1 - 1 = 1"
    assert lean_agent.wants_reals("T(1) = 1, T(n) = T(n−1) + n", ["= ½(k+1)"])
    assert not lean_agent.wants_reals("T(1) = 1, T(n) = T(⌈n/3⌉) + 1", [])


def test_lint_catches_tautologies_only():
    assert lean_agent.lint("((3 * 1 ^ 2 - 1) / 2 : ℝ) = (3 * 1 ^ 2 - 1) / 2") is not None
    assert lean_agent.lint("T 1 = 1 ∧ (2 : ℝ) = 2") is not None
    assert lean_agent.lint("(2 : ℝ) ^ n ≤ 2 ^ n") is None  # a student may write this
    assert lean_agent.lint("T 1 = 1 ∧ (3 : ℝ) - 1 = 2") is None


def test_rounding_and_put_k_in_code():
    assert lean_agent.fix_rounding("∀ m : ℕ, 2 ≤ m → T m = T (⌈m / 3⌉) + 1") == "∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1"
    assert lean_agent.fix_rounding("T (⌈(n + 1) / 3⌉) + 1") == "T ((n + 1 + 2) / 3) + 1"
    assert lean_agent.fix_rounding("U (⌊m / 2⌋)") == "U (m / 2)"
    out = lean_agent.substitute_definitions(
        {4: "k = (n + 1 + 2) / 3 ∧ k ≤ n", 5: "(T k : ℝ) ≤ 2 * Real.logb 2 k", 6: "∀ k : ℕ, k ≤ n → T k ≤ 1"},
        {"T", "n", "hn"})
    assert out[4] == "((n + 1 + 2) / 3 : ℕ) ≤ n"
    assert out[5] == "(T ((n + 1 + 2) / 3 : ℕ) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)"
    assert out[6] == "∀ k : ℕ, k ≤ n → T k ≤ 1"  # a ∀ that binds k is left alone


def test_recorded_reply_demo(monkeypatch):
    """The real qwen3:8b reply for the demo proof (recorded). Raw, its binders do not elaborate (⌈m / 3⌉), line 4
    uses an unbound k, line 5 is called an assumption and line 8 a note. Code fixes all four."""
    rec = json.loads((RECORDED / "demo_q1iii_tidy.json").read_text(encoding="utf-8"))
    lines, ctx, claim = load("demo_q1iii_tidy")
    monkeypatch.setattr(llm, "chat", FakeModel([rec["reply"]]))
    monkeypatch.setattr(lean_agent, "compile_check", fake_compiler(["⌈", "⌉"]))
    trace = []
    spec = formalise(lines, ctx, claim, trace=trace)
    assert spec.attempts == 1 and spec.source == "model"
    assert "T ((m + 2) / 3)" in spec.binders
    assert [s.kind for s in spec.steps] == ["claim", "assumption"] + ["claim"] * 6
    assert spec.steps[1].lean == "∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k"
    assert spec.steps[3].lean == "((n + 1 + 2) / 3 : ℕ) ≤ n"
    assert spec.steps[4].lean == "(T ((n + 1 + 2) / 3 : ℕ) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)"
    assert spec.steps[7].lean == spec.goal == "(T (n + 1) : ℝ) ≤ 2 * Real.logb 2 ((n : ℝ) + 1)"
    assert spec.steps[4].readback == "T(⌈(n + 1)/3⌉) ≤ 2·log₂ ⌈(n + 1)/3⌉"


def test_recorded_reply_sgt_w3_q2(monkeypatch):
    """The real qwen3:8b reply for fc2_sgt_w3_q2 (recorded), through the whole pipeline with Lean faked."""
    rec = json.loads((RECORDED / "fc2_sgt_w3_q2.json").read_text(encoding="utf-8"))
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    monkeypatch.setattr(llm, "chat", FakeModel([rec["reply"]]))
    monkeypatch.setattr(lean_agent, "compile_check", fake_compiler([]))
    spec = formalise(lines, ctx, claim)
    assert spec.binders.startswith("(T : ℕ → ℝ)")  # the model wrote ℕ → ℕ; the type pass fixed it
    assert spec.steps[6].lean == "((3 * k ^ 2 - k) / 2 + 3 * k + 1 : ℝ) = (3 * k ^ 2 - k + 6 * k + 2) / 2"
    assert [s.kind for s in spec.steps] == ["claim"] * 3 + ["assumption"] + ["claim"] * 7 + ["note"] * 2


# ------------------------------------------------------------------ Lean and model


@pytest.mark.lean
def test_compile_check_in_lean():
    if not shutil.which("lake"):
        pytest.skip("no lake")
    b = "(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1) (n : ℕ) (hn : 2 ≤ n)"
    b_err, errs = lean_agent.compile_check(b, {
        "ok": "(T ((n + 1 + 2) / 3) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)",
        "ih": "∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k",
        "unbound": "T k = 1",  # k is not bound: an error because autoImplicit is off
        "syntax": "T (n + 1) == ",
    })
    assert b_err is None and set(errs) == {"unbound", "syntax"}
    b_err, _ = lean_agent.compile_check("(T : ℕ → Foo)", {"x": "True"})
    assert b_err is not None


@pytest.mark.lean
def test_golden_standin_elaborates():
    if not shutil.which("lake"):
        pytest.skip("no lake")
    spec = ProofSpec.model_validate(json.loads((GOLDEN / "sgt_w3_q2.json").read_text())["spec"])
    stmts = {str(s.step): s.lean for s in spec.steps if s.lean}
    stmts["goal"] = spec.goal
    assert lean_agent.compile_check(spec.binders, stmts) == (None, {})


def _model_available():
    return bool(config.MODEL_URL) and shutil.which("lake")


@pytest.mark.model
@pytest.mark.lean
def test_model_formalises_sgt_w3_q2():
    if not _model_available():
        pytest.skip("no model or no lake")
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    trace = []
    spec = formalise(lines, ctx, claim, trace=trace)
    assert spec.source == "model" and spec.attempts <= 3
    assert len(spec.steps) == 13 and [s.step for s in spec.steps] == list(range(1, 14))
    claims = [s for s in spec.steps if s.kind in ("claim", "assumption")]
    assert sum(1 for s in claims if s.lean) >= len(claims) - 1
    assert spec.steps[3].kind == "assumption"


@pytest.mark.model
@pytest.mark.lean
def test_model_formalises_demo():
    if not _model_available():
        pytest.skip("no model or no lake")
    lines, ctx, claim = load("demo_q1iii_tidy")
    spec = formalise(lines, ctx, claim)
    assert spec.source == "model" and all(s.lean for s in spec.steps)
    assert [s.kind for s in spec.steps] == ["claim", "assumption"] + ["claim"] * 6
    assert spec.steps[1].lean == "∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k"
    assert spec.steps[4].lean == "(T ((n + 1 + 2) / 3 : ℕ) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)"
