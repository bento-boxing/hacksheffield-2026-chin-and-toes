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
        (r"\weird{x}", r"\weird{x}"),  # unknown command: kept visibly with its argument (and flagged)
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
        if isinstance(r, tuple):  # (text, output_tokens)
            return llm.LLMReply(text=r[0], seconds=1.0, output_tokens=r[1])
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
    tr = vision.read_images([page(), page()], model="qwen3-vl:2b")  # the model that needs the think prefill
    assert tr.source == "model"
    assert [(ln.n, ln.page, ln.text) for ln in tr.lines] == [
        (1, 1, "Base: T(1) = 1"),
        (2, 1, "2¹ − 1 = 1"),
        (3, 2, "T(k+1) = 2T(k) + 1"),
    ]
    # role, the vision model, thinking switched off by the prefill, images on the user turn, unload at the end
    for c in fake.calls:
        assert c["role"] == "vision" and c["model"] == "qwen3-vl:2b"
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


# ---------------------------------------------------------------- review fixes (each test failed before its fix)

# The converter's contract, as exact outputs: grouping must survive (extra brackets are fine, missing ones are
# not), and a script is either all Unicode or written ^(...) / _(...) in full.
CONVERTER_CASES = [
    # fractions next to letters, numbers and brackets (review item 1)
    (r"\frac{1}{2n}", "1/(2n)"),
    (r"\frac{1}{3}n", "(1/3)n"),
    (r"\frac{n+1}{2}k", "((n+1)/2)k"),
    (r"2\log_2\frac{n+3}{3}", "2log₂((n+3)/3)"),
    (r"2 \log_2 \frac{n+3}{3} + 1", "2 log₂ ((n+3)/3) + 1"),
    (r"\frac{1}{3} n", "(1/3) n"),
    (r"x + \frac{a}{b}", "x + a/b"),
    (r"\frac{3}{4}(n+1)", "(3/4)(n+1)"),
    (r"1/\frac{2}{3}", "1/(2/3)"),
    (r"\frac{1}{2}(3k^2-k)", "½(3k²−k)"),
    (r"\frac{1}{2} (3h^{2} - l)", "½ (3h² − l)"),
    (r"\frac{1}{2}", "½"),
    (r"\frac{1}{2}n(n+1)", "(1/2)n(n+1)"),
    (r"\frac{1}{2}^n", "(1/2)ⁿ"),
    (r"\frac{1}{2}\frac{1}{2}", "(1/2)(1/2)"),
    (r"\frac{n}{2}+1", "n/2+1"),
    (r"= \frac{k^2+k}{2} + k+1", "= (k²+k)/2 + k+1"),
    (r"\lceil \frac{n+1}{3} \rceil", "⌈ (n+1)/3 ⌉"),
    (r"\left\lceil \frac{n}{3} \right\rceil", "⌈ n/3 ⌉"),
    (r"T(\lceil\frac{n+1}{3}\rceil)", "T(⌈(n+1)/3⌉)"),
    (r"\frac{(n+1)}{2}", "(n+1)/2"),
    (r"\frac{-1}{2}", "(−1)/2"),
    (r"2^n \leq \frac{c_2}{2} \times 2^{n-1}", "2ⁿ ≤ c₂/2 × 2ⁿ⁻¹"),
    (r"\frac{2^n}{2}", "(2ⁿ)/2"),
    (r"\frac{\sqrt{2}}{3}(n+3)", "((√2)/3)(n+3)"),
    # nested fractions
    (r"\frac{1}{\frac{2}{3}}", "1/(2/3)"),
    (r"\frac{\frac{1}{2}}{3}", "½/3"),
    (r"\frac{a}{\frac{b}{c}+1}", "a/(b/c+1)"),
    # scripts with braces
    (r"2^{k+1}-1", "2ᵏ⁺¹−1"),
    (r"x_{10}", "x₁₀"),
    (r"x^{2q}", "x^(2q)"),
    (r"e^{x^2}", "e^(x²)"),
    (r"x^{1/2}", "x^(1/2)"),
    (r"\log_{2} n", "log₂ n"),
    (r"\sqrt{x}^2", "(√x)²"),
    # scripts without braces (review item 2)
    ("2^(k+1)", "2ᵏ⁺¹"),
    ("2^10", "2¹⁰"),
    ("x^-1", "x⁻¹"),
    ("log_10 n", "log₁₀ n"),
    ("a_12", "a₁₂"),
    ("x^(1/2)", "x^(1/2)"),
    ("2^k+1", "2ᵏ+1"),
    ("x^2n", "x²n"),
    # unknown or special commands (review item 6)
    (r"\hat{x}", "x̂"),
    (r"\mathcal{O}(n)", "O(n)"),
    (r"\sqrt[3]{x}", "∛x"),
    (r"\sqrt[5]{x+1}", "⁵√(x+1)"),
    (r"a \pmod{3}", "a (mod 3)"),
    (r"{n \choose k}", "(n choose k)"),
]


@pytest.mark.parametrize("tex, want", CONVERTER_CASES)
def test_converter_keeps_grouping(tex, want):
    assert clean_line(tex) == want


def test_leading_minus_is_kept_unless_every_line_is_a_bullet():  # item 3
    assert parse_reply("- (k+1) ≤ 0") == ["− (k+1) ≤ 0"]
    assert parse_reply("x = 1\n- (k+1) ≤ 0") == ["x = 1", "− (k+1) ≤ 0"]
    assert parse_reply("- a = b\n- c = d") == ["a = b", "c = d"]
    assert parse_reply("* a\n* b") == ["a", "b"]


def test_an_empty_page_is_a_failed_page(monkeypatch):  # item 4
    monkeypatch.setattr(vision.llm, "chat", FakeChat(["a = 1", "", "c = 3"]))
    tr = vision.read_images([page(), page(), page()])
    assert tr.source == "fallback"
    assert [(ln.page, ln.text, ln.flag) for ln in tr.lines] == [
        (1, "a = 1", None), (2, "", vision.FALLBACK_FLAG), (3, "c = 3", None)]


def test_a_reply_cut_at_the_token_cap_drops_its_last_line_and_says_so(monkeypatch):  # item 5
    reply = "\n".join(f"= {k}" for k in range(60)) + "\n= \\frac{1}{"
    monkeypatch.setattr(vision.llm, "chat", FakeChat([(reply, 1200)]))
    tr = vision.read_images([page()], num_predict=1200)
    assert len(tr.lines) == 60
    assert tr.lines[-1].text == "= 59"
    assert vision.STOPPED_EARLY in tr.lines[-1].flag
    assert not any("()" in ln.text for ln in tr.lines)
    # under the cap: nothing dropped
    monkeypatch.setattr(vision.llm, "chat", FakeChat([("a = 1\nb = 2", 10)]))
    assert [ln.text for ln in vision.read_images([page()], num_predict=1200).lines] == ["a = 1", "b = 2"]


def test_incomplete_latex_invents_no_brackets_and_is_flagged():  # item 5
    [(t, notes)] = vision.parse_reply_detailed("= \\frac{1}{")
    assert "()" not in t and notes == [vision.INCOMPLETE]


def test_unknown_commands_are_kept_and_flag_the_line(monkeypatch):  # item 6
    [(t, notes)] = vision.parse_reply_detailed(r"\frob{x} + 1")
    assert t == r"\frob{x} + 1" and notes == [r"could not convert \frob"]
    monkeypatch.setattr(vision.llm, "chat", FakeChat([r"a = 1" + "\n" + r"\frob{x} + 1"]))
    tr = vision.read_images([page()])
    assert tr.lines[0].flag is None
    assert "could not convert" in tr.lines[1].flag


def test_cut_off_think_block_and_refusal(monkeypatch):  # item 7
    assert parse_reply("x = 1\n<think>\nI should look at the second line") == ["x = 1"]
    assert parse_reply("draft\n</think>\nx = 1\n</think>\n") == ["x = 1"]
    monkeypatch.setattr(vision.llm, "chat", FakeChat(["<think>\nThe image shows a proof. Let me"]))
    assert vision.read_images([page()]).source == "fallback"
    monkeypatch.setattr(vision.llm, "chat", FakeChat(["I'm sorry, but I can't read the handwriting in this image."]))
    tr = vision.read_images([page()])
    assert tr.source == "fallback" and tr.lines[0].flag == vision.FALLBACK_FLAG
    assert not vision.is_refusal("Since true for n=1, by induction it holds.")


def coloured_page(colour) -> bytes:
    im = Image.new("RGB", (800, 400), (250, 248, 242))
    d = ImageDraw.Draw(im)
    for k in range(4):  # black working
        d.rectangle((40, 30 + 80 * k, 600, 44 + 80 * k), fill=(20, 20, 20))
    if colour:  # a marker note: a sizeable block of coloured strokes
        for k in range(3):
            d.rectangle((420, 60 + 80 * k, 780, 72 + 80 * k), fill=colour)
    d.line((700, 20, 720, 35), fill=(40, 200, 120), width=3)  # a small green tick: never enough on its own
    return png(im)


def test_marker_ink_flags_the_page(monkeypatch):  # item 8
    assert vision.colour_note(vision.load(coloured_page(None))) is None
    assert vision.colour_note(vision.load(coloured_page((130, 60, 220)))) == "purple"
    assert vision.colour_note(vision.load(coloured_page((40, 200, 120)))) == "green"
    monkeypatch.setattr(vision.llm, "chat", FakeChat(["a = 1\nb = 2", "c = 3"]))
    tr = vision.read_images([coloured_page((130, 60, 220)), coloured_page(None)])
    assert "another colour (purple)" in tr.lines[0].flag
    assert tr.lines[1].flag is None and tr.lines[2].flag is None


# ---------------------------------------------------------------- several vision models


def test_model_settings_table():
    q = vision.model_settings("qwen3-vl:2b")
    assert q["prompt"] == "unicode" and q["prefill"] is True and q["strips"] == 1 and q["num_predict"] == 1200
    g = vision.model_settings("glm-ocr")
    assert g["prompt"] == "ocr_text" and g["prefill"] is False and g["markdown"] is True and g["width"] == 1200
    assert vision.PROMPTS["ocr_text"] == "Text Recognition:"  # GLM-OCR's own task prompt, word for word
    assert vision.model_settings("qwen3.5:4b")["prefill"] is False
    assert vision.model_settings("qwen3-vl:2b")["markdown"] is False  # "x ** 2" stays a power for the others
    # an unknown model gets the defaults: free-form prompt, no prefill, whole page
    u = vision.model_settings("some-new-vlm:7b")
    assert u == vision.DEFAULTS and u["prefill"] is False and u["strips"] == 1
    for name, entry in vision.MODELS.items():  # every entry only uses known keys and known prompts
        assert set(entry) <= set(vision.DEFAULTS), name
        assert vision.model_settings(name)["prompt"] in vision.PROMPTS, name


@pytest.mark.parametrize("name, same_as", [
    ("glm-ocr:latest", "glm-ocr"), ("glm-ocr:q8_0", "glm-ocr"), ("GLM-OCR", "glm-ocr"), ("  glm-ocr  ", "glm-ocr"),
    ("qwen3-vl:latest", "qwen3-vl:2b"), ("qwen3-vl:2b-thinking-q4_K_M", "qwen3-vl:2b"), ("Qwen3.5:4B", "qwen3.5:4b"),
])
def test_tag_variants_get_the_models_settings(name, same_as):
    assert vision.model_settings(name) == vision.model_settings(same_as)
    assert vision.model_settings(name) != vision.DEFAULTS


def test_unknown_model_logs_a_warning(caplog):
    with caplog.at_level("WARNING", logger="margin.vision"):
        vision.model_settings("mystery-vlm:1b")
    assert "mystery-vlm:1b" in caplog.text


def test_default_model_is_the_recommended_reader():
    import os

    if not os.environ.get("MARGIN_VISION_MODEL"):
        assert config.VISION_MODEL == "glm-ocr"  # chosen after the three-way comparison


def _sent_image(call) -> Image.Image:
    import base64

    return Image.open(io.BytesIO(base64.b64decode(call["messages"][0]["images"][0])))


def wide_page() -> bytes:
    im = Image.new("RGB", (2400, 900), "white")
    ImageDraw.Draw(im).rectangle((100, 100, 2200, 200), fill="black")
    return png(im)


def test_read_images_uses_the_models_own_settings(monkeypatch):
    fake = FakeChat(["Base: $ T(1) = 1 $", "x = 1", "y = 2"])
    monkeypatch.setattr(vision.llm, "chat", fake)
    vision.read_images([wide_page()], model=" glm-ocr ")
    c = fake.calls[0]
    assert c["model"] == "glm-ocr"  # trimmed
    assert c["messages"] == [{"role": "user", "content": "Text Recognition:", "images": c["messages"][0]["images"]}]
    assert _sent_image(c).width == 1200  # glm-ocr's configured width
    # keyword arguments override the model's settings
    vision.read_images([wide_page()], model="glm-ocr", width=640, prompt="ocr_formula")
    assert _sent_image(fake.calls[1]).width == 640
    assert fake.calls[1]["messages"][0]["content"] == "Formula Recognition:"
    # selected by config.VISION_MODEL when no model is given
    monkeypatch.setattr(config, "VISION_MODEL", "qwen3-vl:2b")
    vision.read_images([wide_page()])
    assert fake.calls[2]["model"] == "qwen3-vl:2b" and _sent_image(fake.calls[2]).width == 800
    assert fake.calls[2]["messages"][-1] == {"role": "assistant", "content": vision.THINK_PREFILL}


def test_glm_ocr_images_fit_its_context():
    # 4,096 tokens: ~1,330 image tokens per megapixel + prompt + a full 1,200-token reply must fit.
    g = vision.model_settings("glm-ocr")
    assert g["max_pixels"] * 1335 / 1e6 + 50 + g["num_predict"] <= 4096
    tall = Image.new("RGB", (1240, 1754), "white")  # an A4 phone photo at 150 dpi
    out = vision.prepare(tall, width=g["width"], max_height=g["max_height"], max_pixels=g["max_pixels"])
    assert out.width * out.height <= g["max_pixels"] * 1.001
    # the test pages already fit, so their recorded replies stay valid (largest: 1191 x 1684)
    page_ = Image.new("RGB", (1191, 1684), "white")
    assert vision.prepare(page_, width=1200, max_height=2000, max_pixels=g["max_pixels"]).size == (1191, 1684)


def test_markdown_bold_is_stripped_only_where_it_is_markdown():
    # powers written with ** must survive, for every model
    for powers in ["x ** 2 = y ** 2", "a**2 + b**2 = c**2", "2**n + 1 = 2**(n+1) - 1"]:
        want = powers.replace("-", "−")
        assert vision.clean_line(powers) == want
        assert vision.convert_line(powers, markdown=True)[0] == want
    # Markdown bold from a model that writes Markdown
    assert vision.convert_line("**Base:** T(1) = 1", markdown=True)[0] == "Base: T(1) = 1"
    assert vision.convert_line("**Inductive:** Assume T(k)", markdown=True)[0] == "Inductive: Assume T(k)"
    assert vision.convert_line("so **T(n) ≤ 2n** holds", markdown=True)[0] == "so T(n) ≤ 2n holds"
    # but not from one that does not
    assert vision.clean_line("**Base:** T(1) = 1") == "**Base:** T(1) = 1"


# Replies recorded from glm-ocr ("Text Recognition:", 1200 px, the shipped setting) on the private test pages:
# LaTeX inside "$ ... $" with spaces.
GLM_HANOI = (
    "Base: $ T(1) = 1 $ (LHS)\n$ 2^{1}-1 = 1 $ (RHS)\nInductive: Assume $ T(k) = 2^{k}-1 $ for some $ k \\geq 1 $\n"
    "Now, $ T(k+1) = 2 T(k) + 1 $\n$ = 2(2^{k}-1) + 1 $\n$ = 2 \\cdot 2^{k}-1 $\n$ = 2^{k+1}-1 $\nQ.E.D."
)
GLM_DST = (
    "2) $ n^{2}+7 n=0 (n^{2}) $\ntrue: $ n^{2}+7 n $ is bounded by a multiple of $ n^{2} $ , e.g: $ c=2 $ : "
    "$ 2 n^{2} \\geq n^{2}+7 n $ $ n (n-7) \\geq 0 $\n"
    "$ \\therefore n_{0} \\geq 7 \\rightarrow $ remember the notation always uses $ \\geq $ ."
)
GLM_Q2 = (
    "Base case: $n=1, 2HS=1$\n$nHS = \\frac{1}{2} (3.1^2 - 1) = \\frac{1}{2} (3 - 1) = 1$\nhence $2HS \\ge nHS$\n"
    "Inductive step: Assume $T(k) \\ge \\frac{1}{2} (3k^2 - k)$\n$T(k+1) = T(k) + (3(k+1) - 2)$\n"
    "$\\ge \\frac{1}{2} (3k^2 - k) + 3k + 1$"
)
# recorded on fc2_lgt_w3_q1iii page 1: display maths, Markdown bold, \left\lceil ... \right\rceil, T read as π
GLM_Q1III = (
    "$$\\pi(n) \\leq 2 \\log_2 n \\quad \\forall n \\geq 2$$\n"
    "**Base:** $\\pi(2) = \\pi\\left(\\left\\lceil \\frac{2+1}{3} \\right\\rceil\\right) + 1$$\n"
    "$$= \\pi(1) + 1 = 1 + 1 = 2 \\quad (\\text{LHS})$$\n"
    "hence, $\\left\\lceil \\frac{n+1}{3} \\right\\rceil \\leq \\frac{(n+1) + 2}{3}$."
)


def test_glm_ocr_replies_parse_to_lines():
    assert parse_reply(GLM_HANOI, markdown=True) == [
        "Base: T(1) = 1 (LHS)", "2¹−1 = 1 (RHS)", "Inductive: Assume T(k) = 2ᵏ−1 for some k ≥ 1",
        "Now, T(k+1) = 2 T(k) + 1", "= 2(2ᵏ−1) + 1", "= 2 · 2ᵏ−1", "= 2ᵏ⁺¹−1", "Q.E.D."]
    assert parse_reply(GLM_DST, markdown=True) == [
        "2) n²+7 n=0 (n²)", "true: n²+7 n is bounded by a multiple of n² , e.g: c=2 : 2 n² ≥ n²+7 n n (n−7) ≥ 0",
        "∴ n₀ ≥ 7 → remember the notation always uses ≥ ."]
    assert parse_reply(GLM_Q2, markdown=True) == [
        "Base case: n=1, 2HS=1", "nHS = ½ (3.1² − 1) = ½ (3 − 1) = 1", "hence 2HS ≥ nHS",
        "Inductive step: Assume T(k) ≥ ½ (3k² − k)", "T(k+1) = T(k) + (3(k+1) − 2)", "≥ ½ (3k² − k) + 3k + 1"]
    assert parse_reply(GLM_Q1III, markdown=True) == [
        "π(n) ≤ 2 log₂ n ∀ n ≥ 2", "Base: π(2) = π(⌈ (2+1)/3 ⌉) + 1", "= π(1) + 1 = 1 + 1 = 2 (LHS)",
        "hence, ⌈ (n+1)/3 ⌉ ≤ ((n+1) + 2)/3."]
    # nothing in these replies is left unconverted
    assert all(not n for _, n in vision.parse_reply_detailed(GLM_HANOI + "\n" + GLM_DST + "\n" + GLM_Q2, True))


# ---- flags for glm-ocr's typical misreads (each case is a real misread from the test set)

def hints(lines, i, context=""):
    return vision.flag_lines(lines, context=context)[i] or ""


def test_flag_symbol_the_question_does_not_use():
    q1iii = parse_reply(GLM_Q1III, markdown=True)
    ctx = "T(1) = 1, T(n) = T(⌈n/3⌉) + 1\nT(n) ≤ 2 log₂ n for all n ≥ 2"
    assert "Is this π meant to be T?" in hints(q1iii, 1, ctx)
    assert "Is this π meant to be" in hints(q1iii, 1)  # without the context: a Greek letter used as a function
    assert hints(["T(k+1) = 2T(k) + 1", "= 2(2ᵏ − 1) + 1"], 0, ctx) == ""
    # ordinary notation is left alone: big-O, Θ, a variable times a bracket
    for i in range(3):
        assert hints(["n² + 7n = O(n²)", "n(n − 7) ≥ 0", "2ⁿ = Θ(2ⁿ⁻¹)"], i, "f = O(g)") == ""


def test_flag_zero_for_big_o_comma_decimal_brackets_and_sets():
    assert "Is this 0 meant to be the letter O (big-O)?" in hints(["2) n²+7 n=0 (n²)"], 0)
    assert hints(["½ log₂(1) = ½ × 0 = 0 (RHS)"], 0) == ""
    assert "comma after c₁" in hints(["c₁, 2ⁿ⁻¹ ≤ 2ⁿ"], 0)
    assert hints(["∃ c₁, c₂ ∈ ℝ⁺"], 0) == ""
    assert "multiplication dot" in hints(["RHS = ½(3.1² − 1) = 1"], 0)
    assert "ceiling ⌈ ⌉ or a floor ⌊ ⌋" in hints(["then log₂([(n+1)/3]) ≤ log₂(((n+1)+2)/3)"], 0)
    assert "Is ℝᵗ meant to be ℝ⁺?" in hints(["∃ c₁, c₂ ∈ ℝᵗ"], 0)


def test_flag_lhs_rhs_misreads_and_ln_for_forall():
    for bad in ["Base case: n=1, 2HS=1", "hence 2HS ≥ nHS", "Base: T(1) = 1 ( ∠ H S )", "T(1) = 1 (LMS)"]:
        assert "meant to be LHS or RHS?" in hints([bad], 0), bad
    for ok in ["Base: T(1) = 1 (LHS)", "2¹ − 1 = 1 (RHS)", "hence LHS ≥ RHS"]:
        assert hints([ok], 0) == "", ok
    lines = ["ii) Verify lower bound is T(n) ≥ ½ log₂ n ln n + 1", "Base case: T(1) = 1", "½ log₂(1) = 0"]
    assert "Is this ln meant to be log, or ∀?" in hints(lines, 0)


def test_flag_two_rows_merged_into_one_line_even_in_a_short_proof():
    glm = parse_reply(GLM_DST, markdown=True)
    assert "two lines run together" in hints(glm, 1)
    correct = ["2) n² + 7n = O(n²)", "true: n² + 7n is bounded by a multiple of n², e.g.: c = 2 : 2n² ≥ n² + 7n",
               "n(n − 7) ≥ 0", "∴ n₀ ≥ 7"]
    assert vision.flag_lines(correct) == [None, None, None, None]


def test_hints_stay_quiet_on_the_typed_fixtures():
    """False flags: the typed fixtures are what the pages say, so the misread hints should almost never fire."""
    from tests.vision_eval import FIXTURES

    fired = []
    for f in sorted(FIXTURES.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        flags = vision.flag_lines(d["lines"], context=f"{d.get('context', '')}\n{d.get('claim', '')}")
        fired += [(d["id"], t, x) for t, x in zip(d["lines"], flags) if x and "?" in x]
    # one known case: the theta fixture joins two handwritten rows into its line 8
    assert [x[0] for x in fired] == ["dst_sgt1_theta"], fired


# ---------------------------------------------------------------- the private test set and the real model


def _test_set():
    from tests.vision_eval import TEST_SET

    return TEST_SET


@pytest.mark.images
def test_test_set_has_every_handwritten_fixture():
    ts = _test_set()
    if not ts.is_dir():
        pytest.skip("handwritten_notes/test_set/ is not on this machine")
    from tests.vision_eval import FIXTURES

    fixtures = sorted(FIXTURES.glob("*.json"))
    assert len(fixtures) >= 10  # never pass vacuously
    for f in fixtures:
        d = json.loads(f.read_text(encoding="utf-8"))
        if d["source"]["pdf"]:
            crops = sorted((ts / d["id"]).glob("page*.png"))
            assert crops, d["id"]
            for c in crops:
                Image.open(c).verify()


def skip_unless_model_server(timeout: float = 2.0) -> None:
    """`model` tests skip, rather than fail or hang, when the model server does not answer quickly."""
    if not config.MODEL_URL:
        pytest.skip("MODEL_URL is not set")
    import httpx

    try:
        httpx.get(f"{config.MODEL_URL}/api/tags", timeout=timeout).raise_for_status()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"model server not reachable: {e!r}")


def test_model_tests_skip_when_the_server_is_unreachable(monkeypatch):
    monkeypatch.setattr(config, "MODEL_URL", "http://127.0.0.1:9")  # discard port: refused at once
    with pytest.raises(pytest.skip.Exception):
        skip_unless_model_server(timeout=0.5)
    monkeypatch.setattr(config, "MODEL_URL", "")
    with pytest.raises(pytest.skip.Exception):
        skip_unless_model_server()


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
    skip_unless_model_server()
    from tests.vision_eval import evaluate

    r = evaluate("fc2_notes_w3_hanoi")
    assert r["source"] == "model"
    assert r["char_acc"] >= 0.7, r["lines"]
