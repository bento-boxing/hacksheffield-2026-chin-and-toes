"""Lean agent (part 2). Pure-code tests use recorded/fake model replies and a fake Lean (so the real guard, lint and
binder checks run); `lean` and `model` tests are marked."""

import json
import re
import shutil
from pathlib import Path

import pytest

from margin import config, lean_agent, llm
from margin.lean_agent import (
    check_binders,
    expand_chains,
    fix_rounding,
    formalise,
    golden_lookup,
    last_expression,
    lean_to_text,
    lint,
    parse_reply,
    presort,
    restates_claim,
    states_goal,
    substitute_definitions,
    variables_from_binders,
)
from margin.lean_runner import LeanMessage, LeanRun
from margin.schemas import Line, ProofSpec

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "transcriptions"
GOLDEN = Path(__file__).resolve().parent / "data" / "golden"
RECORDED = Path(__file__).resolve().parent / "data" / "recorded"
DEMO_BINDERS = "(T : ℕ → ℕ) (hT1 : T 1 = 1) (hT : ∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1) (n : ℕ) (hn : 2 ≤ n)"
DEMO_GOAL = "(T (n + 1) : ℝ) ≤ 2 * Real.logb 2 ((n : ℝ) + 1)"


def load(pid):
    d = json.loads((FIX / f"{pid}.json").read_text(encoding="utf-8"))
    return [Line(n=i + 1, text=t) for i, t in enumerate(d["lines"])], d["context"], d["claim"]


def recorded(pid):
    return json.loads((RECORDED / f"{pid}.json").read_text(encoding="utf-8"))["reply"]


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


def fake_lean(bad=()):
    """run_lean stand-in: an error on every generated line that contains one of `bad`."""
    def run(src, timeout=180):
        msgs = [LeanMessage("error", i + 1, 0, "unknown identifier")
                for i, row in enumerate(src.split("\n")) if row.startswith("example") and any(b in row for b in bad)]
        return LeanRun(exit_code=1 if msgs else 0, messages=msgs)
    return run


@pytest.fixture
def no_lean(monkeypatch):
    monkeypatch.setattr(lean_agent, "run_lean", fake_lean())


def run_with(monkeypatch, pid, replies, lines=None, bad=()):
    ls, ctx, claim = load(pid)
    fake = FakeModel(replies)
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "run_lean", fake_lean(bad))
    trace = []
    spec = formalise(lines or ls, ctx, claim, trace=trace)
    return spec, fake, trace


LEAN_SYNTAX = re.compile(r"Real\.|Nat\.|Finset|\bfun\b|=>|→|↦|∃|¬|↑|: ℝ|: ℕ|\*|\^\s|\bsorry\b")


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


def test_chain_skips_connective_and_implication_lines():
    lines = ["T(n+1) = T(⌈(n+1)/3⌉) + 1", "(n+1)/3 ≤ n, so", "≥ ½ log(⌈(n+1)/3⌉) + 1",
             "since a ≥ b → log a ≥ log b", "≥ ½ log((n+1)/3) + 1"]
    out = expand_chains(lines)
    assert out[2] == "T(⌈(n+1)/3⌉) + 1 ≥ ½ log(⌈(n+1)/3⌉) + 1"
    assert out[4] == "½ log(⌈(n+1)/3⌉) + 1 ≥ ½ log((n+1)/3) + 1"


def test_chain_keeps_count_and_first_line():
    out = expand_chains(["= 3", "x = 2", "", "≤ 4"])
    assert len(out) == 4 and out[0] == "= 3" and out[3] == "2 ≤ 4"


def test_chain_multi_relation_line_is_kept_whole():
    out = expand_chains(["r(k+1) = 3r(k) + 2", "= 3(3ᵏ − 1) + 2", "= 3ᵏ⁺¹ − 3 + 2 = 3ᵏ⁺¹ − 1"])
    assert out[2] == "3(3ᵏ − 1) + 2 = 3ᵏ⁺¹ − 3 + 2 = 3ᵏ⁺¹ − 1"


def test_item4_chain_after_reasons_and_remarks():
    out = expand_chains(["T(n+1) ≤ 2 log₂((n+3)/3) + 1.",
                         "2 log₂((n+3)/3) + 1 = 2 log₂(√2 (n+3)/3), because √2 > 1", "≤ 2 log₂(n+1)"])
    assert out[2] == "2 log₂(√2 (n+3)/3) ≤ 2 log₂(n+1)"
    assert expand_chains(["a = b", "Since n ≥ 2, n² ≥ 2n", "≥ n + 2"])[2] == "2n ≥ n + 2"
    out = expand_chains(["T(k+1) = 2T(k) + 1", "= 2(2ᵏ − 1) + 1 (by IH, since k ≥ 1)", "= 2ᵏ⁺¹ − 1"])
    assert out[2] == "2(2ᵏ − 1) + 1 = 2ᵏ⁺¹ − 1"
    assert expand_chains(["a = b (by line 3)", "= c"])[1] == "b = c"
    assert expand_chains(["√2 (n+3) ≤ 3(n+1)", "< 4n"])[1] == "3(n+1) < 4n"  # a bracket of maths is not a remark


def test_all_fixture_lines_keep_their_count():
    for f in FIX.glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        out = expand_chains(d["lines"])
        assert len(out) == len(d["lines"])
        for orig, line in zip(d["lines"], out):  # the left side added by expansion has balanced brackets
            added = line[: len(line) - len(orig.strip())]
            assert line.endswith(orig.strip()) and added.count("(") == added.count(")"), (f.name, line)


# ------------------------------------------------------------------ sorting lines


def test_presort_notes_unreadable_and_restated_claim():
    lines, _, claim = load("fc2_sgt_w3_q2")
    assert presort(lines, expand_chains([l.text for l in lines]), claim) == {12: "note"}
    lines = [Line(n=1, text="iii) T(n) ≤ 2 log₂ n   ∀n ≥ 2"), Line(n=2, text="Q.E.D."),
             Line(n=3, text="T(2) = 2", unreadable=True), Line(n=4, text="Assume T(k) ≤ 2 log₂ k"),
             Line(n=5, text="∴ 126 × 10 × 3 × 2 = 7560 words.")]
    assert presort(lines, [l.text for l in lines], "T(n) ≤ 2 log₂ n for all n ≥ 2") == \
        {1: "note", 2: "note", 3: "unreadable"}
    assert presort(lines[4:], [lines[4].text], "7560") == {}  # a claim with no relation never makes a note


def test_item5_restated_claim_needs_nothing_mathematical_around_it():
    c = "T(n) = 2ⁿ − 1 for all n ≥ 1"
    assert restates_claim("Hence T(n) = 2ⁿ − 1 for all n ≥ 1.", c)
    assert restates_claim("iii) T(n) ≤ 2 log₂ n   ∀n ≥ 2", "T(n) ≤ 2 log₂ n for all n ≥ 2")
    assert not restates_claim("T(k+1) = 2ᵏ⁺¹ − 1, so T(n) = 2ⁿ − 1 + 1", c)
    assert not restates_claim("So T(n) = 2ⁿ − 1 + n", c)
    assert not restates_claim("T(n) ≥ ½(3n²−n) + 1", "T(n) ≥ ½(3n²−n) for all n ≥ 1")
    assert not restates_claim("Hence T(n) = 2ⁿ − 1 ⇒ T(n+1) = 2ⁿ⁺¹ − 1", c)
    assert not restates_claim("2T(n) = 2ⁿ − 1", c)
    lines, _, claim = load("fc2_notes_w3_hanoi")
    lines[6] = Line(n=7, text="T(k+1) = 2ᵏ⁺¹ − 1, so T(n) = 2ⁿ − 1 + 1")
    assert 7 not in presort(lines, expand_chains([l.text for l in lines]), claim)


# ------------------------------------------------------------------ readbacks and variables


def test_readback_from_lean():
    assert lean_to_text("∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k", binders=DEMO_BINDERS) == \
        "for all k with 2 ≤ k, k ≤ n: T(k) ≤ 2·log₂ k"
    assert lean_to_text("T (n + 1) = T ((n + 1 + 2) / 3) + 1", binders=DEMO_BINDERS) == "T(n + 1) = T(⌈(n + 1)/3⌉) + 1"
    assert lean_to_text("T k ≥ (3 * (k : ℝ) ^ 2 - k) / 2", binders="(T : ℕ → ℝ) (k : ℕ)") == "T(k) ≥ (3·k² - k) / 2"


def test_item7_readback_shows_a_ceiling_only_where_lean_has_one():
    b = DEMO_BINDERS
    assert lean_to_text("Real.logb 2 ((n + 2) / 3) ≤ 1", binders=b) == "log₂ ((n + 2) / 3) ≤ 1"  # real division
    assert lean_to_text("Real.logb 2 ((n + 1 + 2) / 3 : ℕ) ≤ 1", binders=b) == "log₂ ⌈(n + 1)/3⌉ ≤ 1"
    real_t = "(T : ℕ → ℝ) (k : ℕ)"
    assert "⌈" not in lean_to_text("T 1 = ((1 ^ 2 + 1) / 2)", binders=real_t)


def test_item14_readback_never_shows_lean_and_marks_floor_division():
    b = DEMO_BINDERS
    for s in ["∃ c : ℝ, c > 0 ∧ c * 2 ^ n ≤ 2 ^ n", "¬ (n = 0)", "Real.exp n ≥ 1 + n", "(n.factorial : ℝ) ≥ 1",
              "Finset.sum (Finset.range n) (fun i => i) = n", "n ≠ 0 → n / n = 1", "n % 2 = 1"]:
        assert lean_to_text(s, binders=b) is None, s
        assert lean_agent.readback_for("claim", s, "the student's line", b) == "the student's line"
    assert lean_to_text("(n + 3) / 3 ≤ n", binders=b) == "⌊(n + 3)/3⌋ ≤ n"
    assert lean_to_text("n * 2 / 3 ≤ n", binders=b) == "⌊n·2/3⌋ ≤ n"
    assert lean_to_text("((n : ℝ) + 3) / 3 ≤ n", binders=b) == "(n + 3) / 3 ≤ n"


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


def hanoi_reply(**changes):
    r = json.loads(json.dumps(HANOI_REPLY))
    for n, lean in changes.items():
        r["steps"][int(n[1:]) - 1]["lean"] = lean
    return r


def test_formalise_happy_path_numbering_and_sources(monkeypatch):
    spec, fake, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [hanoi_reply(l6="2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1")])
    lines, _, _ = load("fc2_notes_w3_hanoi")
    assert [s.step for s in spec.steps] == list(range(1, 9))
    assert [s.student_line for s in spec.steps] == [l.text for l in lines]
    assert spec.source == "model" and spec.attempts == 1 and len(fake.calls) == 1
    assert spec.steps[2].kind == "assumption" and spec.steps[7].kind == "note" and spec.steps[7].lean is None
    assert spec.steps[4].readback == "2·T(k) + 1 = 2·(2^k - 1) + 1"
    assert [(v.name, v.min) for v in spec.variables] == [("k", 1)]
    sent = fake.calls[0]["messages"][-1]["content"]
    assert "Q.E.D." not in sent and "5: 2T(k) + 1 = 2(2ᵏ − 1) + 1" in sent
    assert fake.calls[0]["kw"]["format"] == lean_agent.FORMALISE_SCHEMA
    assert fake.calls[0]["kw"]["options"]["num_predict"] == lean_agent.num_predict_for(7)


def test_formalise_repairs_only_failures_then_gives_up(monkeypatch):
    still_bad = {"binders": HANOI_REPLY["binders"], "steps": [{"n": 6, "lean": "still BAD"}]}
    spec, fake, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [HANOI_REPLY, still_bad, still_bad], bad=["BAD"])
    assert spec.attempts == 3 and [c["role"] for c in fake.calls] == ["lean", "lean_repair", "lean_repair"]
    repair_msg = fake.calls[1]["messages"][-1]["content"]
    assert "line 6" in repair_msg and "line 5" not in repair_msg  # only the failing statement
    assert spec.steps[5].lean is None and spec.steps[5].kind == "claim"  # -> translation_failed, not blamed
    assert spec.steps[5].readback == "2(2ᵏ − 1) + 1 = 2·2ᵏ − 1"  # the expanded line: nothing was checked
    assert all(s.lean for s in spec.steps if s.step in (1, 2, 3, 4, 5, 7))


def test_formalise_repair_succeeds(monkeypatch):
    fixed = {"binders": HANOI_REPLY["binders"], "steps": [{"n": 6, "lean": "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1"}]}
    spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [HANOI_REPLY, fixed], bad=["BAD"])
    assert spec.attempts == 2 and spec.steps[5].lean == "(2 * (2 ^ k - 1) + 1 : ℝ) = 2 * 2 ^ k - 1"


def test_fallback_when_model_unreachable_or_unusable(monkeypatch):
    for reply in (llm.LLMError("down"), "not json at all", {"binders": "", "goal": "", "steps": []}):
        spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [reply])
        assert spec.source == "fallback" and len(spec.steps) == 8
        assert all(s.lean is None for s in spec.steps)
        assert spec.steps[7].kind == "note"


def test_golden_store_matches_after_collapsing_whitespace(monkeypatch):
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    spaced = [Line(n=l.n, text="  " + l.text.replace(" ", "   ") + " ") for l in lines]
    monkeypatch.setattr(config, "GOLDEN", True)
    monkeypatch.setattr(llm, "chat", FakeModel([]))  # any model call would fail
    spec = formalise(spaced, ctx, claim, golden_dir=GOLDEN)
    assert spec.source == "golden" and spec.attempts == 0 and len(spec.steps) == 13
    assert golden_lookup(lines[:-1], GOLDEN) is None


def test_golden_off_calls_model(monkeypatch):
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    monkeypatch.setattr(config, "GOLDEN", False)
    monkeypatch.setattr(llm, "chat", FakeModel([llm.LLMError("down")]))
    assert formalise(lines, ctx, claim, golden_dir=GOLDEN).source == "fallback"


def test_only_steps_reformalises_just_those(monkeypatch, no_lean):
    lines, ctx, claim = load("fc2_sgt_w3_q2")
    prev = golden_lookup(lines, GOLDEN).model_copy(update={"source": "model", "attempts": 1})
    prev = prev.model_copy(update={"steps": [s.model_copy(update={"lean": None}) if s.step == 7 else s
                                             for s in prev.steps]})
    new7 = "(3 * (k : ℝ) ^ 2 - k) / 2 + 3 * k + 1 = (3 * (k : ℝ) ^ 2 - k + 6 * k + 2) / 2"
    fake = FakeModel([{"binders": prev.binders, "goal": prev.goal, "steps": [
        {"n": 7, "kind": "claim", "lean": new7}, {"n": 8, "kind": "claim", "lean": "1 + 1 = 2"}]}])
    monkeypatch.setattr(llm, "chat", fake)
    spec = formalise(lines, ctx, claim, only_steps=[7], previous=prev)
    assert spec.steps[6].lean == new7 and spec.attempts == 2 and len(fake.calls) == 1
    assert spec.steps[7].lean == prev.steps[7].lean  # step 8 kept although the model also sent one
    assert "Translate only lines 7" in fake.calls[0]["messages"][-1]["content"]


def test_guard_rejection_goes_to_repair(monkeypatch):
    runs = []
    monkeypatch.setattr(lean_agent, "run_lean", lambda src, timeout=180: runs.append(src) or LeanRun(exit_code=0))
    b_err, errs = lean_agent.compile_check("(n : ℕ)", {"1": "n = n := by simp", "2": "n + 0 = n"})
    assert b_err is None and "not allowed" in errs["1"] and "2" not in errs
    assert "by simp" not in runs[0] and "example (n : ℕ) : n + 0 = n := sorry" in runs[0]


# ------------------------------------------------------------------ the reviewer's cases, one test per item


def test_item1_wrong_conclusion_is_never_replaced_by_the_goal(monkeypatch):
    lines, ctx, claim = load("demo_q1iii_tidy")
    assert states_goal(lines[7].text, DEMO_GOAL, DEMO_BINDERS)
    for wrong in ["So T(n+1) ≤ 2 log₂ n + 1, which completes the induction.", "So T(n+1) ≤ 2 log₂(n+1) + 1.",
                  "So T(n+1) ≤ 2 log₂(n+1)², which completes the induction.", "We want to show T(n+1) ≤ 2 log₂(n+1)."]:
        assert not states_goal(wrong, DEMO_GOAL, DEMO_BINDERS), wrong
        ls = lines[:7] + [Line(n=8, text=wrong)]
        spec, fake, _ = run_with(monkeypatch, "demo_q1iii_tidy", [recorded("demo_q1iii_tidy")], lines=ls)
        assert spec.steps[7].lean != DEMO_GOAL and spec.steps[7].kind == "claim", wrong
        assert "T(n + 1) ≤ 2·log₂ (n + 1)" != spec.steps[7].readback


def test_item2_lint_keeps_brackets_and_a_real_slip_is_kept(monkeypatch):
    for slip in ["2 * (k + 1) = 2 * k + 1", "1 - (2 - 3) = 1 - 2 - 3", "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1 + 1",
                 "(a + b) ^ 2 = a + b ^ 2"]:
        assert lint(slip) is None, slip
    assert lint("((3 * 1 ^ 2 - 1) / 2 : ℝ) = (3 * 1 ^ 2 - 1) / 2") is not None
    assert lint("T 1 = 1 ∧ (2 : ℝ) = 2") is not None
    assert lint("(2 : ℝ) ^ n ≤ 2 ^ n") is None
    msg = lint("(2 : ℝ) = 2")
    assert "exactly as written" in msg and "state the line's own" not in msg
    # hanoi with the student's slip on line 6, translated faithfully: kept as written, no repair call
    lines, _, _ = load("fc2_notes_w3_hanoi")
    lines[5] = Line(n=6, text="= 2·2ᵏ − 1 + 1")
    reply = hanoi_reply(l6="2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1 + 1", l7="2 * 2 ^ k - 1 + 1 = 2 ^ (k + 1) - 1")
    fixing = {"binders": reply["binders"], "steps": [{"n": 6, "lean": "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 2 + 1"}]}
    spec, fake, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [reply, fixing], lines=lines)
    assert len(fake.calls) == 1 and spec.steps[5].lean == "(2 * (2 ^ k - 1) + 1 : ℝ) = 2 * 2 ^ k - 1 + 1"


def test_item3_rounding_keeps_naturals_natural():
    nat = {"T"}
    assert fix_rounding("Real.logb 2 ⌈(n + 1) / 3⌉ ≤ 1") == "Real.logb 2 ((n + 1 + 2) / 3 : ℕ) ≤ 1"
    assert fix_rounding("⌈x / 2⌉ ≥ x / 2") == "((x + 1) / 2 : ℕ) ≥ x / 2"  # a real x will not elaborate
    assert fix_rounding("∀ m : ℕ, 2 ≤ m → T m = T (⌈m / 3⌉) + 1", nat) == "∀ m : ℕ, 2 ≤ m → T m = T ((m + 2) / 3) + 1"
    assert fix_rounding("T (⌈(n + 1) / 3⌉) + 1", nat) == "T ((n + 1 + 2) / 3) + 1"
    assert fix_rounding("T ⌈(n + 1) / 3⌉ + 1", nat) == "T ((n + 1 + 2) / 3 : ℕ) + 1"
    assert fix_rounding("U (⌊m / 2⌋)", {"U"}) == "U (m / 2)"


def test_item6_by_hypothesis_assume_stays_an_assumption(monkeypatch):
    lines, _, _ = load("fc2_notes_w3_hanoi")
    lines[2] = Line(n=3, text="By the inductive hypothesis, assume T(k) = 2ᵏ − 1 for some k ≥ 1")
    spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [recorded("fc2_notes_w3_hanoi")], lines=lines)
    assert spec.steps[2].kind == "assumption"
    lines, _, _ = load("demo_q1iii_tidy")  # while "By the induction hypothesis, T(k) ≤ …" is a claim
    spec, _, _ = run_with(monkeypatch, "demo_q1iii_tidy", [recorded("demo_q1iii_tidy")])
    assert spec.steps[4].kind == "claim"


def test_item8_formalise_never_raises(monkeypatch):
    lines, ctx, claim = load("fc2_notes_w3_hanoi")

    def missing(src, timeout=180):
        raise FileNotFoundError("lake")

    for lean in (missing, lambda src, timeout=180: LeanRun(exit_code=-1, timed_out=True),
                 lambda src, timeout=180: LeanRun(exit_code=1, raw="boom")):
        fake = FakeModel([HANOI_REPLY, HANOI_REPLY, HANOI_REPLY])
        monkeypatch.setattr(llm, "chat", fake)
        monkeypatch.setattr(lean_agent, "run_lean", lean)
        spec = formalise(lines, ctx, claim)
        assert spec.source == "fallback" and len(fake.calls) == 1  # no repair calls burnt on a broken Lean
    for bad in ({"binders": "(n : ℕ)", "goal": "n = n", "steps": 5}, {"binders": "(n : ℕ)", "steps": {"a": 1}},
                {"binders": ["(n : ℕ)"], "goal": "n = 0", "steps": []},
                {"binders": "(n : ℕ)", "goal": "n = 0", "steps": [{"n": "1", "lean": 5}, None, 3]}):
        spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [bad])
        assert len(spec.steps) == 8 and all(s.lean is None or isinstance(s.lean, str) for s in spec.steps)


def test_item9_binders_may_only_define_and_bound():
    claim = "T(n) ≤ 2 log₂ n for all n ≥ 2"
    assert check_binders(DEMO_BINDERS, claim) is None
    assert check_binders(DEMO_BINDERS.replace("2 ≤ n", "3 ≤ n"), claim) is not None  # erases the finding
    assert check_binders(DEMO_BINDERS.replace("(hn : 2 ≤ n)", ""), claim) is not None
    assert check_binders(DEMO_BINDERS + " (h : False)", claim) is not None
    assert check_binders(DEMO_BINDERS + " (h : n ≤ 5)", claim) is not None
    assert check_binders(DEMO_BINDERS + " (h2 : ∀ k : ℕ, k ≤ n → T k ≤ 3)", claim) is not None
    assert check_binders("(x : ℝ) (hx : x ≠ 0)", "x² = x implies x = 1") is not None  # ≠ is not a lower bound
    assert check_binders("(x : ℝ)", "x² = x implies x = 1") is None


def test_item9_hostile_binders_go_to_repair_then_fallback(monkeypatch):
    hostile = hanoi_reply(l6="2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1")
    hostile["binders"] += " (h : False)"
    still = {"binders": hostile["binders"], "steps": []}
    spec, fake, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [hostile, still])
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"]
    assert "not allowed" in fake.calls[1]["messages"][-1]["content"]
    assert spec.source == "fallback"
    fixed = {"binders": HANOI_REPLY["binders"], "steps": []}
    spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [hostile, fixed])
    assert spec.source == "model" and "False" not in spec.binders


def test_item10_put_k_redefinition_and_bare_definition(monkeypatch):
    out, defs = substitute_definitions({4: "k = (n + 1 + 2) / 3 ∧ k ≤ n", 6: "k = n - 1 ∧ T k ≤ 5", 7: "T k ≤ 1"},
                                       {"T", "n"}, {4: "Put k = ⌈(n+1)/3⌉. Then k ≤ n.", 6: "Now let k = n − 1, …",
                                                    7: "so T(k) ≤ 1"})
    assert out == {4: "((n + 1 + 2) / 3 : ℕ) ≤ n", 6: "T (n - 1 : ℕ) ≤ 5", 7: "T (n - 1 : ℕ) ≤ 1"}
    out, _ = substitute_definitions({4: "k = 3 ∧ k ≤ n", 6: "k = 2"}, {"n"}, {4: "Put k = 3", 6: "so k = 2"})
    assert out[6] == "(3 : ℕ) = 2"  # no put/let: a claim about k, checked (and false)
    out, defs = substitute_definitions({4: "k = (n + 1 + 2) / 3", 5: "T k ≤ 1"}, {"T", "n"})
    assert 4 not in out and defs == {4: ("k", "((n + 1 + 2) / 3 : ℕ)")}
    out, _ = substitute_definitions({4: "k = n + 1", 5: "∃ k : ℕ, k ≤ n"}, {"n"})
    assert out[5] == "∃ k : ℕ, k ≤ n"  # a bound k is left alone
    # end to end: the demo with line 4 saying only "Put k = ⌈(n+1)/3⌉."
    lines, _, _ = load("demo_q1iii_tidy")
    lines[3] = Line(n=4, text="Put k = ⌈(n+1)/3⌉.")
    reply = json.loads(recorded("demo_q1iii_tidy"))
    reply["steps"][3]["lean"] = "k = ⌈(n + 1) / 3⌉"
    spec, _, _ = run_with(monkeypatch, "demo_q1iii_tidy", [reply], lines=lines)
    assert spec.steps[3].kind == "note" and spec.steps[3].readback == "k stands for ⌈(n + 1)/3⌉"
    assert spec.steps[4].lean == "(T ((n + 1 + 2) / 3 : ℕ) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)"


def test_item11_real_pass_is_tolerant_and_all_or_nothing():
    b, g, leans, _ = lean_agent._types(True, "(T: ℕ → ℕ) (k : ℕ)", None, {4: "T k ≥ ((3 * k ^ 2 - k) / 2 : ℕ)"})
    assert b == "(T : ℕ → ℝ) (k : ℕ)" and leans[4] == "T k ≥ ((3 * k ^ 2 - k) / 2)"
    b, g, leans, _ = lean_agent._types(True, "(T : ℕ → ℕ) (f : ℕ → ℤ) (k : ℕ)", None, {4: "T k ≥ ((k - 1) / 2 : ℕ)"})
    assert b == "(T : ℕ → ℕ) (f : ℕ → ℤ) (k : ℕ)" and leans[4] == "T k ≥ ((k - 1) / 2 : ℕ)"  # not applied at all
    _, _, leans, _ = lean_agent._types(True, "(T : ℕ → ℕ) (n : ℕ)", None,
                                       {2: "∀ (k : ℕ), k ≤ n → T k ≥ (3 * k ^ 2 - k) / 2"})
    assert leans[2].startswith("∀ (k : ℕ), ")


def test_item12_only_steps_runs_the_same_clean_up(monkeypatch, no_lean):
    lines, ctx, claim = load("demo_q1iii_tidy")
    spec0, _, _ = run_with(monkeypatch, "demo_q1iii_tidy", [recorded("demo_q1iii_tidy")])
    prev = spec0.model_copy(update={"steps": [s.model_copy(update={"lean": None}) if s.step == 5 else s
                                              for s in spec0.steps]})
    fake = FakeModel([{"binders": prev.binders, "goal": prev.goal, "steps": [
        {"n": 4, "kind": "claim", "lean": "k = ⌈(n + 1) / 3⌉ ∧ k ≤ n"},
        {"n": 5, "kind": "claim", "lean": "(T k : ℝ) ≤ 2 * Real.logb 2 k"}]}])
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(lean_agent, "run_lean", fake_lean())
    spec = formalise(lines, ctx, claim, only_steps=[5], previous=prev)
    assert "4: Put k" in fake.calls[0]["messages"][-1]["content"]  # the definition line was sent along
    assert spec.steps[4].lean == "(T ((n + 1 + 2) / 3 : ℕ) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)"
    assert spec.steps[3].lean == prev.steps[3].lean


def test_item13_a_note_with_a_claim_is_checked(monkeypatch):
    reply = hanoi_reply(l6="2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1")
    reply["steps"][4] = {"n": 5, "kind": "note", "lean": ""}
    fill = {"binders": reply["binders"], "steps": [{"n": 5, "lean": "2 * T k + 1 = 2 * (2 ^ k - 1) + 1"}]}
    spec, fake, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [reply, fill])
    assert "no statement was given" in fake.calls[1]["messages"][-1]["content"]
    assert spec.steps[4].kind == "claim" and spec.steps[4].lean == "2 * T k + 1 = 2 * (2 ^ k - 1) + 1"
    spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [reply])  # no repair answer: untranslated, not a note
    assert spec.steps[4].kind == "claim" and spec.steps[4].lean is None
    assert not lean_agent.maths_relation("Since true for n=1, by induction it must be true for ∀n ∈ ℕ⁺.")
    assert not lean_agent.maths_relation("induction: if true for n = k, true for n = k+1:")


# ------------------------------------------------------------------ recorded real replies (qwen3:8b)

DEMO_LEANS = [
    "T 2 = T ((2 + 2) / 3) + 1 ∧ T ((2 + 2) / 3) + 1 = T 1 + 1 ∧ T 1 + 1 = 2 ∧ 2 = 2 * Real.logb 2 2",
    "∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k",
    "T (n + 1) = T ((n + 1 + 2) / 3) + 1",
    "((n + 1 + 2) / 3 : ℕ) ≤ n",
    "(T ((n + 1 + 2) / 3 : ℕ) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)",
    "(T (n + 1) : ℝ) ≤ 2 * Real.logb 2 ((n + 3) / 3) + 1",
    "2 * Real.logb 2 ((n + 3) / 3) + 1 = 2 * Real.logb 2 (Real.sqrt 2 * ((n + 3) / 3)) ∧ 2 * Real.logb 2 "
    "(Real.sqrt 2 * ((n + 3) / 3)) ≤ 2 * Real.logb 2 (n + 1) ∧ Real.sqrt 2 * ((n + 3) / 3) ≤ n + 1",
    DEMO_GOAL,
]


def test_recorded_reply_demo(monkeypatch):
    """Raw, the reply's binders do not elaborate (⌈m / 3⌉), line 4 uses an unbound k, line 5 is called an
    assumption and line 8 a note. Code fixes all four; the spec is the one checked in Lean before the review."""
    spec, fake, _ = run_with(monkeypatch, "demo_q1iii_tidy", [recorded("demo_q1iii_tidy")], bad=["⌈", "⌉"])
    assert spec.attempts == 1 and spec.source == "model" and len(fake.calls) == 1
    assert spec.binders == DEMO_BINDERS and spec.goal == DEMO_GOAL
    assert [s.lean for s in spec.steps] == DEMO_LEANS
    assert [s.kind for s in spec.steps] == ["claim", "assumption"] + ["claim"] * 6
    assert spec.steps[4].readback == "T(⌈(n + 1)/3⌉) ≤ 2·log₂ ⌈(n + 1)/3⌉"
    assert spec.steps[5].readback == "T(n + 1) ≤ 2·log₂ ((n + 3) / 3) + 1"  # real division: no ⌊ ⌋


def test_recorded_reply_sgt_w3_q2(monkeypatch):
    spec, fake, _ = run_with(monkeypatch, "fc2_sgt_w3_q2", [recorded("fc2_sgt_w3_q2")])
    assert spec.binders.startswith("(T : ℕ → ℝ)")  # the model wrote ℕ → ℕ; the type pass fixed it
    assert spec.steps[6].lean == "((3 * k ^ 2 - k) / 2 + 3 * k + 1 : ℝ) = (3 * k ^ 2 - k + 6 * k + 2) / 2"
    assert [s.kind for s in spec.steps] == ["claim"] * 3 + ["assumption"] + ["claim"] * 7 + ["note"] * 2
    assert spec.steps[1].lean is None  # the model's tautology; its repair (none here) did not help
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"]


def test_recorded_reply_triangular(monkeypatch):
    spec, fake, _ = run_with(monkeypatch, "fc2_notes_w3_triangular", [recorded("fc2_notes_w3_triangular")])
    assert len(fake.calls) == 1 and spec.source == "model"
    assert spec.binders.startswith("(T : ℕ → ℝ)") and ": ℕ)" not in " ".join(s.lean for s in spec.steps if s.lean)
    assert spec.steps[2].kind == "assumption" and spec.steps[2].lean == "T k = ((k ^ 2 + k) / 2)"
    assert spec.steps[5].lean == "(((k ^ 2 + k) / 2) + (k + 1) : ℝ) = ((k ^ 2 + k + 2 * k + 2) / 2)"
    assert "⌈" not in spec.steps[1].readback and "⌊" not in spec.steps[1].readback


def test_recorded_reply_hanoi(monkeypatch):
    spec, fake, trace = run_with(monkeypatch, "fc2_notes_w3_hanoi", [recorded("fc2_notes_w3_hanoi")])
    assert spec.source == "model" and [s.kind for s in spec.steps] == \
        ["claim", "claim", "assumption"] + ["claim"] * 4 + ["note"]
    assert spec.steps[2].lean == "T k = 2 ^ k - 1"
    assert spec.steps[4].lean == "2 * T k + 1 = 2 * (2 ^ k - 1) + 1"
    # Item 15: the model rewrote the student's "2·2ᵏ − 1" as 2 ^ (k + 1) - 2 + 1 on lines 6 and 7. The
    # faithfulness check flags exactly those two, asks for a repair, and (no repair here) leaves them untranslated.
    assert [e for e in trace if e["event"] == "unfaithful"][0]["lines"] == [6, 7]
    assert [c["role"] for c in fake.calls] == ["lean", "lean_repair"]
    assert "exactly as written, every relation and every term, keeping the mistake" in \
        fake.calls[1]["messages"][-1]["content"]
    assert spec.steps[5].lean is None and spec.steps[6].lean is None


def test_faithfulness_exponents_and_subscripts():
    """An exponent is its own number (1² is 1 and 2, not 12); a subscript is part of a name (c₁, n₀)."""
    f = lean_agent.faithfulness_problem
    assert f("Base: S(1) = 1 = 1².", "S 1 = 1 ∧ (1 : ℕ) = 1 ^ 2") is None  # was a false alarm
    assert f("k² + 2k + 1 = (k+1)².", "k ^ 2 + 2 * k + 1 = (k + 1) ^ 2") is None
    assert f("x¹⁰ = 1", "x ^ 10 = 1") is None
    assert f("c₁2ⁿ⁻¹ ≤ 2ⁿ", "c₁ * 2 ^ (n - 1) ≤ 2 ^ n") is None
    # the live rehearsal's real rewrite (the student wrote k² + 2k + 1) is still caught
    assert f("S(k) + (2(k+1) − 1) = k² + 2k + 1", "S k + 2 * (k + 1) - 1 = k ^ 2 + 2 * (k + 1) - 1") is not None


def test_item15_faithfulness_check_on_recorded_replies(monkeypatch):
    """No false alarms on the other three recorded replies; a repaired faithful statement is accepted."""
    for pid in ("demo_q1iii_tidy", "fc2_sgt_w3_q2", "fc2_notes_w3_triangular"):
        _, _, trace = run_with(monkeypatch, pid, [recorded(pid)])
        assert not [e for e in trace if e["event"] == "unfaithful"], pid
    fix = {"binders": "(T : ℕ → ℝ)", "steps": [{"n": 6, "lean": "2 * (2 ^ k - 1) + 1 = 2 * 2 ^ k - 1"},
                                               {"n": 7, "lean": "2 * 2 ^ k - 1 = 2 ^ (k + 1) - 1"}]}
    fix["binders"] = json.loads(recorded("fc2_notes_w3_hanoi"))["binders"]
    spec, _, _ = run_with(monkeypatch, "fc2_notes_w3_hanoi", [recorded("fc2_notes_w3_hanoi"), fix])
    assert spec.steps[5].lean == "(2 * (2 ^ k - 1) + 1 : ℝ) = 2 * 2 ^ k - 1"
    assert spec.steps[6].lean == "(2 * 2 ^ k - 1 : ℝ) = 2 ^ (k + 1) - 1"


def test_item14_no_lean_syntax_in_any_recorded_readback(monkeypatch):
    for pid in ("demo_q1iii_tidy", "fc2_sgt_w3_q2", "fc2_notes_w3_triangular", "fc2_notes_w3_hanoi"):
        spec, _, _ = run_with(monkeypatch, pid, [recorded(pid)])
        for s in spec.steps:
            assert not LEAN_SYNTAX.search(s.readback), (pid, s.step, s.readback)
        assert not LEAN_SYNTAX.search(spec.goal_readback), (pid, spec.goal_readback)


# ------------------------------------------------------------------ Lean and model


@pytest.mark.lean
def test_compile_check_in_lean():
    if not shutil.which("lake"):
        pytest.skip("no lake")
    b_err, errs = lean_agent.compile_check(DEMO_BINDERS, {
        "ok": "(T ((n + 1 + 2) / 3) : ℝ) ≤ 2 * Real.logb 2 ((n + 1 + 2) / 3 : ℕ)",
        "ih": "∀ k : ℕ, 2 ≤ k → k ≤ n → (T k : ℝ) ≤ 2 * Real.logb 2 k",
        "unbound": "T k = 1",  # k is not bound: an error because autoImplicit is off
        "syntax": "T (n + 1) == ",
        # item 3: a real ceiling rewritten with `: ℕ` does not elaborate, instead of becoming a real fraction
        "real_ceil": fix_rounding("Real.logb 2 ⌈((n : ℝ) + 1) / 3⌉ ≤ Real.logb 2 (((n : ℝ) + 3) / 3)"),
    })
    assert b_err is None and set(errs) == {"unbound", "syntax", "real_ceil"}
    b_err, _ = lean_agent.compile_check("(T : ℕ → Foo)", {"x": "True"})
    assert b_err is not None


@pytest.mark.lean
def test_recorded_specs_elaborate():
    """Item 16: the four recorded replies, after all the clean-up, elaborate in Lean (one run each)."""
    if not shutil.which("lake"):
        pytest.skip("no lake")
    mp = pytest.MonkeyPatch()
    try:
        for pid in ("demo_q1iii_tidy", "fc2_sgt_w3_q2", "fc2_notes_w3_triangular", "fc2_notes_w3_hanoi"):
            lines, ctx, claim = load(pid)
            mp.setattr(llm, "chat", FakeModel([recorded(pid)]))
            spec = formalise(lines, ctx, claim)
            stmts = {str(s.step): s.lean for s in spec.steps if s.lean}
            assert lean_agent.compile_check(spec.binders, stmts, claim=claim) == (None, {}), pid
    finally:
        mp.undo()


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
    spec = formalise(lines, ctx, claim)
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
    assert spec.source == "model" and [s.lean for s in spec.steps] == DEMO_LEANS
    assert [s.kind for s in spec.steps] == ["claim", "assumption"] + ["claim"] * 6


# ---- stored proofs are matched with every space ignored (29 Nov: a handwriting reader spaces lines its own way)

REAL_STORE = Path(__file__).resolve().parent.parent / "fixtures" / "proofs"


def _stored(name):
    d = json.loads((REAL_STORE / f"{name}.json").read_text(encoding="utf-8"))
    return [Line(n=i + 1, text=t) for i, t in enumerate(d["lines"])]


def test_golden_match_ignores_all_spaces_and_keeps_the_students_text():
    lines = _stored("hanoi3")
    squeezed = [Line(n=l.n, text=l.text.replace(" ", "")) for l in lines]
    assert [l.text for l in squeezed] != [l.text for l in lines]
    spec = golden_lookup(squeezed, REAL_STORE)
    assert spec is not None and spec.source == "golden"
    # the result shows the line as the student confirmed it, not the stored copy
    assert [st.student_line for st in spec.steps] == [l.text for l in squeezed]
    # and the Lean statements are the stored ones
    assert [st.lean for st in spec.steps] == [st.lean for st in golden_lookup(lines, REAL_STORE).steps]


def test_golden_match_ignores_nothing_but_spaces():
    lines = _stored("demo_consecutive_fixed")
    assert golden_lookup(lines, REAL_STORE) is not None
    for change in (lambda t: t.replace("2(n+1)", "2n"), lambda t: t.replace("=", "≤"), lambda t: t.rstrip("."),
                   lambda t: t.replace("m", "M")):
        changed = [Line(n=l.n, text=change(l.text)) for l in lines]
        assert [l.text for l in changed] != [l.text for l in lines]
        assert golden_lookup(changed, REAL_STORE) is None  # one changed character: the model translates it
    slip = _stored("demo_consecutive_slip")
    assert [s.lean for s in golden_lookup(slip, REAL_STORE).steps] != [
        s.lean for s in golden_lookup(lines, REAL_STORE).steps]
    assert golden_lookup(lines[:-1], REAL_STORE) is None and golden_lookup(lines + lines[-1:], REAL_STORE) is None


def test_no_two_stored_proofs_share_a_match_key():
    keys = {}
    for f in sorted(REAL_STORE.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        key = tuple(lean_agent.golden_key(t) for t in d["lines"])
        assert key not in keys, f"{f.name} and {keys.get(key)} would match the same lines"
        keys[key] = f.name


def test_the_live_demo_proofs_match_nothing_stored():
    tr = Path(__file__).resolve().parent.parent / "fixtures" / "transcriptions"
    for name in ("demo_live_odd_sum", "demo_live_arith"):
        d = json.loads((tr / f"{name}.json").read_text(encoding="utf-8"))
        lines = [Line(n=i + 1, text=t) for i, t in enumerate(d["lines"])]
        assert golden_lookup(lines, REAL_STORE) is None


def test_a_malformed_stored_file_is_skipped_and_a_valid_one_after_it_still_matches(tmp_path):
    good = json.loads((REAL_STORE / "hanoi3.json").read_text(encoding="utf-8"))
    lines = [Line(n=i + 1, text=t) for i, t in enumerate(good["lines"])]
    (tmp_path / "a_bad_json.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "b_a_list.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    (tmp_path / "c_number_line.json").write_text(json.dumps({**good, "lines": [7] * len(lines)}), encoding="utf-8")
    renumbered = json.loads(json.dumps(good))
    renumbered["spec"]["steps"][0]["step"] = 99
    (tmp_path / "d_wrong_steps.json").write_text(json.dumps(renumbered), encoding="utf-8")
    (tmp_path / "e_no_spec.json").write_text(json.dumps({"lines": good["lines"]}), encoding="utf-8")
    assert golden_lookup(lines, tmp_path) is None  # nothing usable yet, and nothing raised
    (tmp_path / "z_good.json").write_text(json.dumps(good), encoding="utf-8")
    assert golden_lookup(lines, tmp_path).source == "golden"


def test_golden_match_reads_a_hyphen_as_a_minus_sign():
    lines = _stored("hanoi3")
    assert any("−" in l.text for l in lines) and not any("-" in l.text for l in lines)
    for hyphen in ("-", "‐", "‑"):
        typed = [Line(n=l.n, text=l.text.replace("−", hyphen)) for l in lines]
        spec = golden_lookup(typed, REAL_STORE)
        assert spec is not None and spec.source == "golden", hex(ord(hyphen))
        assert [st.student_line for st in spec.steps] == [l.text for l in typed]  # shown as the student typed it
        assert [st.lean for st in spec.steps] == [st.lean for st in golden_lookup(lines, REAL_STORE).steps]
    # a dash is not a hyphen, and a missing minus is not a minus: both go to the model
    for other in ("–", "—", "+", ""):
        changed = [Line(n=l.n, text=l.text.replace("−", other)) for l in lines]
        assert golden_lookup(changed, REAL_STORE) is None, repr(other)


def test_every_demo_proof_matches_when_typed_on_a_keyboard():
    """Spaces squeezed out and hyphens for minus signs: each stored proof still finds itself, and only itself."""
    for f in sorted(REAL_STORE.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        typed = [Line(n=i + 1, text=t.replace(" ", "").replace("−", "-")) for i, t in enumerate(d["lines"])]
        spec = golden_lookup(typed, REAL_STORE)
        want = ProofSpec.model_validate(d["spec"])
        assert spec is not None and [s.lean for s in spec.steps] == [s.lean for s in want.steps], f.name
