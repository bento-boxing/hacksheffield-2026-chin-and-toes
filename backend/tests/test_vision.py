"""Vision agent tests. The pure code (parsing, LaTeX, flags, preprocessing, fallback) runs without the model;
`images` tests need the private crops in handwritten_notes/test_set/, `model` tests need Ollama."""

import io
import json

import pytest
from PIL import Image, ImageDraw

from margin import config, llm, vision
from margin.vision import clean_line, collapse_loops, flag_lines, latex_to_unicode, parse_reply


def png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- LaTeX -> Unicode


@pytest.mark.parametrize(
    "tex, want",
    [
        (r"\frac{1}{2}(3k^2-k) + 3k+1", "½(3k²−k) + 3k+1"),
        (r"T(k+1) = 2^{k+1} - 1", "T(k+1) = 2ᵏ⁺¹ − 1"),
        (r"\lceil \frac{n+1}{3} \rceil", "⌈ (n+1)/3 ⌉"),
        (r"n \geq \frac{3\sqrt{2}-3}{3-\sqrt{2}}", "n ≥ (3√2−3)/(3−√2)"),
        (r"\therefore n_0 \geq 7", "∴ n₀ ≥ 7"),
        (r"\binom{9}{4} = 126", "(9 choose 4) = 126"),
        (r"\forall n \in \mathbb{N}^+", "∀ n ∈ ℕ⁺"),
        (r"2 \cdot 2^k - 1", "2 · 2ᵏ − 1"),
        (r"\log_2(4) + \log(n+1)", "log₂(4) + log(n+1)"),
        (r"x^{\alpha+q}", "x^(α+q)"),  # no Unicode superscript q: fall back to ^(...)
        (r"\left( \frac{n+3}{3} \right)^2", "( (n+3)/3 )²"),
        (r"\text{hence } a \leq b", "hence a ≤ b"),
        (r"\weird{x}", "weirdx"),  # unknown command: keep the content, never drop it
        ("3h²-lc+6h", "3h²−lc+6h"),
        ("a non-zero x-1", "a non-zero x−1"),
    ],
)
def test_latex_to_unicode(tex, want):
    assert clean_line(tex) == want


def test_latex_unknown_and_nested_groups():
    assert latex_to_unicode(r"\frac{\frac{1}{2}}{3}") == "½/3"
    assert latex_to_unicode(r"\sqrt{n}") == "√n"
    assert latex_to_unicode(r"\sqrt{n+1}") == "√(n+1)"


# ---------------------------------------------------------------- parsing the reply


def test_parse_reply_strips_chatter_fences_and_delimiters():
    reply = "Here is the transcription:\n```latex\n$T(1) = 1$ (LHS)\n\n$$\n2^1 - 1 = 1\n$$\nQ.E.D.\n```\n"
    assert parse_reply(reply) == ["T(1) = 1 (LHS)", "2¹ − 1 = 1", "Q.E.D."]


def test_parse_reply_keeps_student_numbering_but_drops_model_numbering():
    assert parse_reply("2) n^2 + 7n = O(n^2)\ntrue") == ["2) n² + 7n = O(n²)", "true"]
    assert parse_reply("1. Base: T(1) = 1\n2. T(k) = 2^k - 1") == ["Base: T(1) = 1", "T(k) = 2ᵏ − 1"]
    assert parse_reply("6) EVERGREEN\n7. foo") == ["6) EVERGREEN", "7. foo"]


def test_parse_reply_drops_leftover_think_block_and_line_breaks():
    assert parse_reply("<think>hmm</think>\na = b \\\\ c = d") == ["a = b", "c = d"]


def test_parse_reply_keeps_only_the_answer_after_a_stray_think_close():
    # seen on dst_lgt_w1_q2: a draft, "</think>", then the whole answer again
    assert parse_reply("draft a\ndraft b\n</think>\n\na = 1\nb = 2") == ["a = 1", "b = 2"]
    assert parse_reply("a = 1\n</think>\n") == ["a = 1"]


def test_question_numbering_is_not_an_unbalanced_bracket():
    assert flag_lines(["2) n² + 7n = O(n²)"]) == [None]
    assert flag_lines(["iii) T(n) ≤ 2 log₂ n"]) == [None]
    assert flag_lines(["d) 2ⁿ = Θ(2ⁿ⁻¹)"]) == [None]
    assert "not closed" in flag_lines(["2) (n + 1"])[0]


# ---------------------------------------------------------------- flags


def test_flags_brackets_characters_and_doubt():
    lines = ["T(k+1) = 2T(k) + 1", "= 2(2ᵏ − 1 + 1", "= 2 · 2ᵏ − 1 ⊕", "= 2ᵏ⁺¹ [?] 1", "Q.E.D."]
    f = flag_lines(lines)
    assert f[0] is None
    assert "not closed" in f[1]
    assert "unexpected character ⊕" in f[2]
    assert "not sure" in f[3]
    assert f[4] is None


def test_flag_t_n_where_neighbours_use_t_n_plus_1():
    lines = [
        "Inductive: Assume T(k) ≤ 2log₂ k ∀k ≤ n",
        "T(n+1) = T(⌈(n+1)/3⌉) + 1",
        "= 2 log₂(⌈(n+1)/3⌉) + 1",
        "T(n) ≤ 2log₂(((n+1)+2)/3) + 1",
    ]
    f = flag_lines(lines)
    assert f[3] and "T(n) here, but the lines above use T(n+1)" in f[3]
    assert f[1] is None and f[2] is None


def test_no_mismatch_flag_for_a_normal_induction_step():
    lines = ["Assume T(k) = 2ᵏ − 1", "T(k+1) = 2T(k) + 1", "= 2(2ᵏ − 1) + 1", "= 2ᵏ⁺¹ − 1"]
    assert flag_lines(lines) == [None, None, None, None]


def test_flags_repeated_and_outlier_lines():
    lines = ["T(k+1) = 2T(k) + 1", "= 2(2ᵏ − 1) + 1", "= 2ᵏ⁺¹ − 1", "= 2ᵏ⁺¹ − 1", "=", "Q.E.D. holds"]
    f = flag_lines(lines)
    assert "repeated" in f[3]
    assert "shorter" in f[4]
    assert f[5] is None


def test_collapse_loops_keeps_two_copies():
    out, looped = collapse_loops(["a", "b", "b", "b", "b", "c"])
    assert out == ["a", "b", "b", "c"] and looped
    assert collapse_loops(["a", "a", "b"]) == (["a", "a", "b"], False)


# ---------------------------------------------------------------- preprocessing


def test_preprocess_greys_shrinks_and_honours_exif_rotation():
    im = Image.new("RGB", (2000, 1000), (250, 248, 240))
    ImageDraw.Draw(im).rectangle((100, 100, 300, 140), fill=(30, 200, 120))  # green ink
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90° clockwise to display"
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    out = vision.preprocess(buf.getvalue(), width=800, max_height=1400, grey=True)
    assert out.size[1] > out.size[0]  # portrait after the EXIF rotation
    assert out.width <= 800 and out.height <= 1400
    r, g, b = out.getpixel((out.width // 2, out.height // 2))
    assert r == g == b  # greyscale


def test_preprocess_flattens_transparency_to_white():
    im = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
    out = vision.preprocess(png(im), grey=False)
    assert out.mode == "RGB" and out.getpixel((5, 5)) == (255, 255, 255)


def test_split_strips_cuts_only_through_blank_rows():
    im = Image.new("RGB", (400, 600), "white")
    d = ImageDraw.Draw(im)
    bars = [(50, 110), (180, 260), (330, 380), (450, 560)]
    for y0, y1 in bars:
        d.rectangle((20, y0, 380, y1), fill="black")
    strips = vision.split_strips(im, 3)
    assert len(strips) == 3
    assert sum(s.height for s in strips) == 600
    top = 0
    for s in strips:  # every cut row is blank
        cut = top + s.height
        if cut < 600:
            assert not any(y0 <= cut <= y1 for y0, y1 in bars)
        top = cut
    assert vision.split_strips(im, 1) == [im]


# ---------------------------------------------------------------- read_images with a fake model


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, model, messages, **kw):
        self.calls.append({"model": model, "messages": messages, **kw})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return llm.LLMReply(text=r, seconds=1.0)


def page(text_rows: int = 3) -> bytes:
    im = Image.new("RGB", (600, 120 * text_rows), "white")
    d = ImageDraw.Draw(im)
    for k in range(text_rows):
        d.rectangle((40, 40 + 120 * k, 500, 80 + 120 * k), fill="black")
    return png(im)


def test_read_images_numbers_lines_across_pages(monkeypatch):
    fake = FakeChat(["Base: $T(1) = 1$\n$2^1 - 1 = 1$", "$T(k+1) = 2T(k) + 1$"])
    monkeypatch.setattr(vision.llm, "chat", fake)
    tr = vision.read_images([page(), page()])
    assert tr.source == "model"
    assert [(ln.n, ln.page, ln.text) for ln in tr.lines] == [
        (1, 1, "Base: T(1) = 1"),
        (2, 1, "2¹ − 1 = 1"),
        (3, 2, "T(k+1) = 2T(k) + 1"),
    ]
    # role, the vision model, thinking switched off by the prefill, images on the user turn, unload at the end
    for c in fake.calls:
        assert c["role"] == "vision" and c["model"] == config.VISION_MODEL
        assert c["messages"][-1] == {"role": "assistant", "content": vision.THINK_PREFILL}
        assert c["messages"][0]["role"] == "user" and len(c["messages"][0]["images"]) == 1
        assert "images" not in c and c["options"]["num_predict"] > 0
    assert fake.calls[-1]["keep_alive"] == 0


def test_read_images_falls_back_when_the_model_fails(monkeypatch):
    monkeypatch.setattr(vision.llm, "chat", FakeChat([llm.LLMError("server down")]))
    tr = vision.read_images([page()])
    assert tr.source == "fallback"
    assert len(tr.lines) == 1
    assert tr.lines[0].flag == vision.FALLBACK_FLAG and tr.lines[0].unreadable and tr.lines[0].n == 1


def test_read_images_falls_back_on_bad_bytes_and_empty_input(monkeypatch):
    monkeypatch.setattr(vision.llm, "chat", FakeChat([]))
    for images in ([b"not an image"], []):
        tr = vision.read_images(images)
        assert tr.source == "fallback" and len(tr.lines) == 1 and tr.lines[0].flag == vision.FALLBACK_FLAG


def test_read_images_falls_back_on_an_empty_reply(monkeypatch):
    monkeypatch.setattr(vision.llm, "chat", FakeChat(["   \n```\n```"]))
    assert vision.read_images([page()]).source == "fallback"


def test_one_failed_page_keeps_the_others(monkeypatch):
    monkeypatch.setattr(vision.llm, "chat", FakeChat([llm.LLMError("timeout"), "a = b"]))
    tr = vision.read_images([page(), page()])
    assert tr.source == "fallback"
    assert [(ln.n, ln.page, ln.text, ln.flag) for ln in tr.lines] == [
        (1, 1, "", vision.FALLBACK_FLAG),
        (2, 2, "a = b", None),
    ]


def test_structured_reply_carries_the_models_doubt(monkeypatch):
    reply = json.dumps({"lines": [{"text": "$T(1) = 1$", "unsure": False}, {"text": "2^k - 1", "unsure": True}]})
    fake = FakeChat([reply])
    monkeypatch.setattr(vision.llm, "chat", fake)
    tr = vision.read_images([page()], prompt="json")
    assert fake.calls[0]["format"] == vision.LINES_SCHEMA
    assert [(ln.text, bool(ln.flag)) for ln in tr.lines] == [("T(1) = 1", False), ("2ᵏ − 1", True)]
    assert "not sure" in tr.lines[1].flag
    assert vision.parse_structured("not json") is None


def test_strips_make_one_call_each_and_flag_loops(monkeypatch):
    fake = FakeChat(["a = 1", "b = 2\nb = 2\nb = 2\nb = 2"])
    monkeypatch.setattr(vision.llm, "chat", fake)
    tr = vision.read_images([page(4)], strips=2)
    assert len(fake.calls) == 2
    assert fake.calls[0]["keep_alive"] != 0 and fake.calls[1]["keep_alive"] == 0
    assert [ln.text for ln in tr.lines] == ["a = 1", "b = 2", "b = 2"]
    assert "repeating" in tr.lines[-1].flag


# ---------------------------------------------------------------- the private test set and the real model


def _test_set():
    from tests.vision_eval import TEST_SET

    return TEST_SET


@pytest.mark.images
def test_test_set_has_every_handwritten_fixture():
    ts = _test_set()
    if not ts.is_dir():
        pytest.skip("handwritten_notes/test_set/ is not on this machine")
    for f in sorted((config.FIXTURES_DIR / "transcriptions").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d["source"]["pdf"]:
            crops = sorted((ts / d["id"]).glob("page*.png"))
            assert crops, d["id"]
            for c in crops:
                Image.open(c).verify()


def test_scoring_helpers():
    from tests.vision_eval import norm, score

    assert norm("2ᵏ⁺¹ − 1") == norm("2ᵏ⁺¹-1")
    s = score(["a = 1", "extra", "b = 2"], ["a = 1", "b = 2", "c = 3"])
    assert s["line_acc"] == pytest.approx(2 / 3, abs=1e-3)


@pytest.mark.images
@pytest.mark.model
def test_reads_a_real_page():
    """The Hanoi induction (8 lines, black ink): the model should get most of it."""
    ts = _test_set()
    if not ts.is_dir():
        pytest.skip("handwritten_notes/test_set/ is not on this machine")
    if not config.MODEL_URL:
        pytest.skip("MODEL_URL is not set")
    from tests.vision_eval import evaluate

    r = evaluate("fc2_notes_w3_hanoi")
    assert r["source"] == "model"
    assert r["char_acc"] >= 0.7, r["lines"]
