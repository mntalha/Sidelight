"""Markdown -> the HTML subset Qt's rich-text engine understands, with Pygments syntax highlighting.

Fenced code blocks are handled here (not by Python-Markdown) so that half-streamed responses with an unclosed
fence still render as code, and so every block gets a header with a "Copy" link (``copy:<index>``).
Raw HTML and images in model output are not rendered.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from functools import lru_cache

import markdown
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.styles import get_style_by_name
from pygments.util import ClassNotFound

from glanceai.ui.theme import MONO_CSS, PALETTE

_FENCE_OPEN = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n]*)$")
_INDENTED_CODE = re.compile(r'<pre><code(?: class="language-(?P<lang>[^"]*)")?>(?P<code>.*?)</code></pre>', re.S)


def _table_open() -> str:
    return (
        '<table border="1" cellspacing="0" cellpadding="5" '
        f'style="border-collapse: collapse; border-color: {PALETTE.border}; margin-bottom: 8px;">'
    )


@dataclass
class Rendered:
    html: str
    code_blocks: list[str] = field(default_factory=list)


def split_fences(text: str) -> list[tuple[str, str, str]]:
    """Split into ``("md", text, "")`` and ``("code", code, lang)`` segments; an unclosed fence runs to the end."""
    segments: list[tuple[str, str, str]] = []
    prose: list[str] = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        match = _FENCE_OPEN.match(lines[i])
        if not match or (match.group("fence")[0] == "`" and "`" in match.group("info")):
            prose.append(lines[i])
            i += 1
            continue
        if prose:
            segments.append(("md", "\n".join(prose), ""))
            prose = []
        fence = match.group("fence")
        info = match.group("info").strip()
        lang = info.split()[0] if info else ""
        code: list[str] = []
        i += 1
        while i < len(lines):
            stripped = lines[i].strip()
            if len(stripped) >= len(fence) and set(stripped) == {fence[0]}:
                i += 1
                break
            code.append(lines[i])
            i += 1
        segments.append(("code", "\n".join(code), lang))
    if prose:
        segments.append(("md", "\n".join(prose), ""))
    return segments


@lru_cache(maxsize=1)
def _markdown() -> markdown.Markdown:
    md = markdown.Markdown(extensions=["tables", "sane_lists"])
    md.preprocessors.deregister("html_block")
    for name in ("html", "image_link", "image_reference", "short_image_ref"):
        if name in md.inlinePatterns:
            md.inlinePatterns.deregister(name)
    return md


@lru_cache(maxsize=4)
def _formatter(style: str) -> HtmlFormatter:
    try:
        get_style_by_name(style)
    except ClassNotFound:
        style = "default"
    return HtmlFormatter(nowrap=True, noclasses=True, style=style)


def _lexer(lang: str):
    if lang:
        try:
            return get_lexer_by_name(lang.lower(), stripnl=False)
        except ClassNotFound:
            pass
    return TextLexer(stripnl=False)


def code_block_html(code: str, lang: str, index: int) -> str:
    p = PALETTE
    body = highlight(code, _lexer(lang), _formatter(p.pygments_style)).rstrip("\n") if code else "&nbsp;"
    label = html.escape(lang or "text")
    return (
        f'<table width="100%" cellspacing="0" cellpadding="6" style="margin-top: 2px; margin-bottom: 10px;">'
        f'<tr><td style="background-color: {p.code_header};"><span style="color: {p.text_faint}; '
        f'font-size: 8.5pt;">{label}</span></td>'
        f'<td align="right" style="background-color: {p.code_header};"><a href="copy:{index}" '
        f'style="color: {p.text_dim}; text-decoration: none; font-size: 8.5pt;">Copy</a></td></tr>'
        f'<tr><td colspan="2" style="background-color: {p.code_bg};">'
        f'<pre style="white-space: pre-wrap; font-family: {MONO_CSS}; font-size: 9pt; margin: 0px;">'
        f"{body}</pre></td></tr></table>"
    )


def render_markdown(text: str) -> Rendered:
    code_blocks: list[str] = []

    def add_code(code: str, lang: str) -> str:
        code_blocks.append(code)
        return code_block_html(code, lang, len(code_blocks) - 1)

    parts: list[str] = []
    for kind, content, lang in split_fences(text):
        if kind == "code":
            parts.append(add_code(content, lang))
            continue
        md = _markdown()
        md.reset()
        prose = md.convert(content)
        prose = _INDENTED_CODE.sub(
            lambda m: add_code(html.unescape(m.group("code")).rstrip("\n"), m.group("lang") or ""), prose
        )
        parts.append(prose.replace("<table>", _table_open()))
    return Rendered("".join(parts), code_blocks)
