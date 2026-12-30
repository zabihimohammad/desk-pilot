"""Safe Markdown and lightweight LaTeX rendering for the desktop chat view."""
from __future__ import annotations

import base64
import io
import re

from markdown_it import MarkdownIt

_MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")


def _math_png(latex: str, *, display: bool) -> str | None:
    """Return a self-contained PNG data URI for a MathText-compatible expression."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib.figure import Figure

        expression = latex.strip()
        # Matplotlib MathText covers the common algebra used in assistant answers.
        if expression.startswith(r"\boxed{") and expression.endswith("}"):
            expression = r"\left[" + expression[len(r"\boxed{"):-1] + r"\right]"
        fig = Figure(figsize=(0.02, 0.02), dpi=180)
        fig.patch.set_alpha(0)
        fig.text(0.02, 0.02, f"${expression}$", fontsize=16 if display else 12,
                 color="#e8eef8" if display else "#dce7f5")
        output = io.BytesIO()
        fig.savefig(output, format="png", transparent=True, bbox_inches="tight", pad_inches=0.12)
        encoded = base64.b64encode(output.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except Exception:
        return None


def _replace_math(source: str) -> tuple[str, dict[str, str]]:
    """Replace TeX delimiters with generated images before Markdown parsing."""
    replacements: dict[str, str] = {}
    pattern = re.compile(r"(?<!\\)\\\[(.+?)(?<!\\)\\\]|(?<!\\)\\\((.+?)(?<!\\)\\\)|\$\$(.+?)\$\$|(?<!\\)\$(?!\$)(.+?)(?<!\\)\$", re.S)

    def substitute(match: re.Match[str]) -> str:
        expression = next(group for group in match.groups() if group is not None)
        display = match.group(1) is not None or match.group(3) is not None
        key = f"MATHIMAGEPLACEHOLDER{len(replacements)}TOKEN"
        image_uri = _math_png(expression, display=display)
        if image_uri:
            style = "display:block;margin:12px auto;max-width:100%;" if display else "vertical-align:middle;max-height:2.5em;"
            safe_alt = expression.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
            replacements[key] = f'<img src="{image_uri}" style="{style}" alt="{safe_alt}">'
        else:
            escaped = expression.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            replacements[key] = f'<span class="math-fallback">{escaped}</span>'
        return key

    return pattern.sub(substitute, source), replacements


def render_markdown(content: str) -> str:
    """Render Markdown (including tables) and common inline/display LaTeX to safe HTML."""
    prepared, replacements = _replace_math(str(content))
    rendered = _MARKDOWN.render(prepared)
    # Qt's rich-text engine honours `dir`/`align` on each block, not a CSS direction on a wrapper,
    # so every block-level element is made right-to-left explicitly. Code stays left-to-right.
    rendered = rendered.replace("<table>", '<table dir="rtl" align="right" style="border-collapse:collapse;width:100%;margin:10px 0;background:#121620;border-radius:8px;">')
    rendered = rendered.replace("<th>", '<th dir="rtl" align="right" style="border:1px solid #283145;padding:8px 11px;background:#1b2232;color:#93c5fd;font-weight:700;">')
    rendered = rendered.replace("<td>", '<td dir="rtl" align="right" style="border:1px solid #232b3c;padding:7px 11px;color:#e2e8f0;">')
    rendered = rendered.replace(
        "<blockquote>",
        '<blockquote dir="rtl" align="right" style="border-right:3px solid #3b82f6;background:#141a26;margin:8px 0;padding:8px 12px;color:#cbd5e1;">',
    )
    rendered = re.sub(r"<(p|ul|ol|li|h[1-6])(?=[\s>])", r'<\1 dir="rtl" align="right"', rendered)
    # Fenced code arrives as <pre><code class="language-x">; the whole opening tag must be replaced,
    # otherwise the leftover  class="language-x">  would be printed as visible text.
    rendered = re.sub(
        r'<pre><code(?:\s+class="[^"]*")?>',
        '<pre dir="ltr" align="left" style="white-space:pre-wrap;background:#0b0e14;border:1px solid #232a3b;padding:12px 14px;border-radius:10px;color:#e2e8f0;"><code dir="ltr">',
        rendered,
    )
    rendered = rendered.replace(
        "<code>",
        '<code dir="ltr" style="background:#1e2638;color:#93c5fd;padding:1px 5px;border-radius:4px;font-family:Consolas,monospace;">',
    )
    rendered = re.sub(
        r"(?<![\"'>/\\])([A-Za-z]:\\[^\s<\"']+\.[A-Za-z0-9]{1,8})",
        lambda m: f'<a href="file:///{m.group(1).replace(chr(92), "/")}" style="color:#60a5fa;text-decoration:none;">{m.group(1)}</a>',
        rendered,
    )
    rendered = rendered.replace("<a href=", '<a style="color:#60a5fa;" href=')
    for key, html_image in replacements.items():
        rendered = rendered.replace(key, html_image)
    return ('<div dir="rtl" align="right" style="font-family:Vazirmatn,Tahoma,Arial,Segoe UI,sans-serif;'
            'line-height:1.8;">' + rendered + '</div>')
