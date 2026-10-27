"""Showing text from apps, web pages and models in Qt widgets without it being read as HTML.

Qt shows a string as rich text when it merely looks like markup (``Qt.AutoText``), and rich text loads the images
it names, from network shares too: a page titled ``<img src=file://host/x>`` would make Windows send the user's
sign-in hash to that host. Labels that show outside text are set to ``Qt.TextFormat.PlainText``; tooltips can't be,
so their text goes through :func:`plain_tooltip`.
"""

from __future__ import annotations

import html


def plain_tooltip(text: str) -> str:
    """``text`` for ``setToolTip``: escaped and wrapped in a paragraph that keeps its line breaks, so markup in it is
    shown as written and never loaded."""
    if not text:
        return ""
    return "<p style='white-space:pre-wrap'>" + html.escape(text, quote=False) + "</p>"
