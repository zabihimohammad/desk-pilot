from my_ai_agent.ui.chat_renderer import render_markdown


def test_markdown_emphasis_and_paragraphs_render_as_html():
    rendered = render_markdown("**پررنگ** و *مورب*")
    assert "<strong>پررنگ</strong>" in rendered
    assert "<em>مورب</em>" in rendered


def test_markdown_table_renders_as_html_table():
    rendered = render_markdown("| نام | مقدار |\n|---|---|\n| ولتاژ | 5 V |")
    assert "<table" in rendered
    assert "<th " in rendered
    assert "ولتاژ" in rendered


def test_latex_display_formula_renders_as_image():
    rendered = render_markdown(r"\[x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}\]")
    assert "data:image/png;base64," in rendered
    assert "math-fallback" not in rendered


def test_untrusted_html_is_escaped():
    rendered = render_markdown("<script>alert('x')</script>")
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_persian_content_uses_rtl_and_code_uses_ltr():
    rendered = render_markdown("سلام\n\n```python\nprint('hello')\n```")
    assert 'dir="rtl"' in rendered
    assert 'dir="ltr"' in rendered
    assert 'align="left"' in rendered   # code blocks are explicitly left-aligned


def test_fenced_code_has_no_leftover_class_text_and_stays_ltr():
    """Regression: `class="language-css">` used to be printed before every fenced code block."""
    from my_ai_agent.ui.chat_renderer import render_markdown
    html = render_markdown("متن\n\n```css\nhtml { direction: rtl; }\n```\n")
    assert 'class="language-css"' not in html and 'language-css' not in html
    assert '<pre dir="ltr"' in html and "direction: rtl;" in html


def test_persian_blocks_are_explicitly_right_to_left():
    from my_ai_agent.ui.chat_renderer import render_markdown
    html = render_markdown("سلام\n\n- یک\n- دو\n\n1. اول\n\n| الف | ب |\n|---|---|\n| 1 | 2 |\n")
    for tag in ("<p dir=\"rtl\" align=\"right\"", "<ul dir=\"rtl\"", "<li dir=\"rtl\"", "<ol dir=\"rtl\"", "<td dir=\"rtl\""):
        assert tag in html
    assert "unicode-bidi:plaintext" not in html
