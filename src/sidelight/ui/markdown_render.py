"""Markdown -> the HTML subset Qt's rich-text engine understands, with Pygments syntax highlighting.

Fenced code blocks are handled here (not by Python-Markdown) so that half-streamed responses with an unclosed
fence still render as code, and so every block gets a header with a "Copy" link and, for finished replies, "Fill"
and "Show where" links (and "Run" on a command). Those links carry a key that is new for every render (see
:func:`action_href`), so a link written in the model's text can never trigger them. Raw HTML and images in model
output are not rendered.
"""

from __future__ import annotations

import html
import re
import secrets
from dataclasses import dataclass, field
from functools import lru_cache

import markdown
from markdown.treeprocessors import Treeprocessor
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.styles import get_style_by_name
from pygments.util import ClassNotFound

from sidelight.actions.commands import hidden_characters, shell_for
from sidelight.actions.steps import click_steps
from sidelight.ui.theme import MONO_CSS, PALETTE, css_pt

_FENCE_OPEN = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n]*)$")
_INDENTED_CODE = re.compile(r'<pre><code(?: class="language-(?P<lang>[^"]*)")?>(?P<code>.*?)</code></pre>', re.S)
# A paragraph or list item, up to its end or a nested list (a loose list item's <p> is part of the match).
_STEP_BLOCK = re.compile(r"<(li|p)>(.*?)(?=</li>|</p>|<ul>|<ol>)", re.S)
_TAG = re.compile(r"<[^>]+>")
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
MAX_STEP_LINKS = 12


def _table_open() -> str:
    return (
        '<table border="1" cellspacing="0" cellpadding="5" '
        f'style="border-collapse: collapse; border-color: {PALETTE.border}; margin-bottom: 8px;">'
    )


@dataclass
class Rendered:
    html: str
    code_blocks: list[str] = field(default_factory=list)
    action_key: str = ""  # the key in this render's own action links
    steps: list[str] = field(default_factory=list)  # paragraphs and list items that say to click something
    code_langs: list[str] = field(default_factory=list)  # each code block's language tag ("" when it has none)


def action_href(key: str, action: str, index: int) -> str:
    """Address of a link Sidelight adds itself (``copy``, ``fill``, ``place`` or ``run`` a code block, or show where a
    ``step`` is): ``sidelight:<key>:<action>:<index>``."""
    return f"sidelight:{key}:{action}:{index}"


def parse_action(href: str, key: str) -> tuple[str, int] | None:
    """(action, index) for one of this render's own links; None for anything else, e.g. a model's link."""
    parts = href.split(":")
    if len(parts) != 4 or parts[0] != "sidelight" or not key or not secrets.compare_digest(parts[1], key):
        return None
    if parts[2] not in ("copy", "fill", "place", "step", "run") or not parts[3].isdigit():
        return None
    return parts[2], int(parts[3])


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


class _NoTitles(Treeprocessor):
    """Drops ``title`` attributes (``[text](url "title")``): Qt shows them as tooltips, which render HTML, so a title
    the model was talked into writing could name an image on a network share."""

    def run(self, root) -> None:
        for element in root.iter():
            element.attrib.pop("title", None)


@lru_cache(maxsize=1)
def _markdown() -> markdown.Markdown:
    md = markdown.Markdown(extensions=["tables", "sane_lists"])
    md.preprocessors.deregister("html_block")
    for name in ("html", "image_link", "image_reference", "short_image_ref"):
        if name in md.inlinePatterns:
            md.inlinePatterns.deregister(name)
    md.treeprocessors.register(_NoTitles(md), "no_titles", 0)  # after the inline patterns have made the links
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


def code_block_html(
    code: str, lang: str, index: int, placeable: bool = False, key: str = "", runnable: bool = False
) -> str:
    p = PALETTE
    body = highlight(code, _lexer(lang), _formatter(p.pygments_style)).rstrip("\n") if code else "&nbsp;"
    label = html.escape(lang or "text")
    if hidden_characters(code):  # what's copied or put somewhere isn't all that shows
        label += f'&nbsp;&nbsp;<span style="color: {p.danger};">⚠ has hidden characters</span>'
    link = f'style="color: {p.text_dim}; text-decoration: none; font-size: {css_pt(8.5)};"'
    actions = f'<a href="{action_href(key, "copy", index)}" {link}>Copy</a>'
    if placeable:
        space = "&nbsp;&nbsp;&nbsp;"
        run = ""
        if runnable and shell_for(lang) and code.strip():
            strong = f'style="color: {p.accent}; text-decoration: none; font-size: {css_pt(8.5)}; font-weight: 600;"'
            run = f'<a href="{action_href(key, "run", index)}" {strong}>Run</a>{space}'
        actions = (
            run
            + f'<a href="{action_href(key, "fill", index)}" {link}>Fill</a>{space}'
            f'<a href="{action_href(key, "place", index)}" {link}>Show where</a>{space}' + actions
        )
    return (
        f'<table width="100%" cellspacing="0" cellpadding="6" style="margin-top: 2px; margin-bottom: 10px;">'
        f'<tr><td style="background-color: {p.code_header};"><span style="color: {p.text_faint}; '
        f'font-size: {css_pt(8.5)};">{label}</span></td>'
        f'<td align="right" style="background-color: {p.code_header};">{actions}</td></tr>'
        f'<tr><td colspan="2" style="background-color: {p.code_bg};">'
        f'<pre style="white-space: pre-wrap; font-family: {MONO_CSS}; font-size: {css_pt(9)}; margin: 0px;">'
        f"{body}</pre></td></tr></table>"
    )


def step_links(prose: str, steps: list[str], key: str) -> str:
    """Add a "Show where" link after each paragraph or list item that tells the user to click something
    ("Click the blue Create collection button"); its plain text goes to ``steps``."""
    style = f'style="color: {PALETTE.text_dim}; text-decoration: none; font-size: {css_pt(8.5)};"'

    def add(match: re.Match) -> str:
        inner = match.group(2)
        plain = " ".join(html.unescape(_TAG.sub("", _BREAK.sub(" ", inner))).split())
        if len(steps) >= MAX_STEP_LINKS or not click_steps(plain):
            return match.group(0)
        steps.append(plain)
        href = action_href(key, "step", len(steps) - 1)
        return f'<{match.group(1)}>{inner}&nbsp;&nbsp;<a href="{href}" {style}>Show where</a>'

    return _STEP_BLOCK.sub(add, prose)


def render_markdown(text: str, placeable: bool = False, runnable: bool = False) -> Rendered:
    """``placeable`` adds "Fill" and "Show where" links to every code block (next to "Copy"), and a "Show where"
    link to each step that says to click something; with ``runnable`` too, a command's block gets "Run"."""
    code_blocks: list[str] = []
    code_langs: list[str] = []
    steps: list[str] = []
    key = secrets.token_hex(8)

    def add_code(code: str, lang: str) -> str:
        code_blocks.append(code)
        code_langs.append(lang)
        return code_block_html(code, lang, len(code_blocks) - 1, placeable, key, runnable)

    parts: list[str] = []
    for kind, content, lang in split_fences(text):
        if kind == "code":
            parts.append(add_code(content, lang))
            continue
        md = _markdown()
        md.reset()
        prose = md.convert(content)
        if placeable:
            prose = step_links(prose, steps, key)
        prose = _INDENTED_CODE.sub(
            lambda m: add_code(html.unescape(m.group("code")).rstrip("\n"), m.group("lang") or ""), prose
        )
        parts.append(prose.replace("<table>", _table_open()))
    return Rendered("".join(parts), code_blocks, key, steps, code_langs)
