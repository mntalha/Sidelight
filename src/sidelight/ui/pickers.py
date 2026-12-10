"""The "which one?" popups: the web page to read, the window "Show where" looks at, and whether it may make room."""

from __future__ import annotations

import html

from sidelight.platform.accessibility import BrowserTab
from sidelight.platform.apps import app_label
from sidelight.platform.desktop import WindowInfo
from sidelight.ui.popup_list import ChoiceRow, PopupList

ALL_WINDOWS = 0  # the "All my screens" choice
TASK_PREVIEW_CHARS = 240


def page_rows(tabs: list[BrowserTab]) -> list[ChoiceRow]:
    """One row per open page; the value is the :class:`BrowserTab`."""
    several_windows = len({tab.hwnd for tab in tabs}) > 1
    rows = []
    for tab in tabs:
        where = app_label(tab.app)
        if several_windows:
            where += f" · window {tab.window}"
        if tab.minimized:
            where += " · minimized"
        state = "showing" if tab.selected else "background tab"
        rows.append(ChoiceRow(tab, tab.title or "Untitled page", f"{where} · {state}", glyph="globe"))
    return rows


def front_page(tabs: list[BrowserTab]) -> BrowserTab | None:
    """The page most likely meant: the one the front browser window shows."""
    return next((tab for tab in tabs if tab.selected and tab.window == 1), tabs[0] if tabs else None)


class PagePicker(PopupList):
    """Which open page to read; ``chosen(BrowserTab)``."""

    def __init__(self, parent=None) -> None:
        super().__init__(
            "Read which page?",
            parent,
            footer="Sidelight adds the text of the page you pick to your message. A tab in the background is shown "
            "for a moment while it's read.",
        )
        self.set_status("Looking for open pages…")

    def set_tabs(self, tabs: list[BrowserTab]) -> None:
        rows = page_rows(tabs)
        likely = front_page(tabs)
        self.set_status("" if rows else "No open pages found.")
        self.set_rows(rows, focus=next((row for row in rows if row.value is likely), None))


def window_rows(windows: list[WindowInfo], process_name) -> list[ChoiceRow]:
    """One row per window (the value is its handle), then "All my screens" (:data:`ALL_WINDOWS`)."""
    rows = [
        ChoiceRow(window.hwnd, window.title, app_label(process_name(window.pid)), glyph="snip_window")
        for window in windows
    ]
    rows.append(ChoiceRow(ALL_WINDOWS, "All my screens", "Sidelight looks at every window", glyph="displays"))
    return rows


class WindowPicker(PopupList):
    """Which window "Show where" looks at; ``chosen(hwnd)``, or ``chosen(ALL_WINDOWS)``."""

    def __init__(self, windows: list[WindowInfo], process_name, model_label: str, parent=None) -> None:
        super().__init__(
            "Which window should Sidelight look at?",
            parent,
            footer=f"Sidelight takes a screenshot of the window you pick and sends it, with the text boxes in it, to "
            f"{html.escape(model_label)}. Nothing is typed until you click Put it here.",
        )
        self.set_rows(window_rows(windows, process_name))


class TaskWindowPicker(PopupList):
    """Which window "Do it" works in; ``chosen(hwnd)``. Picking one is the go-ahead. ``task`` (one the user didn't type
    just now, e.g. their last message) is shown, so they know what they're saying yes to; ``first`` is the window most
    likely meant (a screenshot's); ``environment`` is the one whose values go with the task."""

    def __init__(
        self,
        windows: list[WindowInfo],
        process_name,
        model_label: str,
        parent=None,
        *,
        task: str = "",
        first: int = 0,
        environment: str = "",
    ) -> None:
        shown = task if len(task) <= TASK_PREVIEW_CHARS else task[: TASK_PREVIEW_CHARS - 1] + "…"
        about = f"Task: “{html.escape(shown)}”<br>" if task else ""
        if environment:
            about += f"With the values of the environment “{html.escape(environment)}”.<br>"
        super().__init__(
            "Which window should Sidelight work in?",
            parent,
            footer=about + "Sidelight clicks and types in the window you pick (and that app's dialogs), and shows you "
            f"each step there. Screenshots of it go to {html.escape(model_label)}. It asks before risky steps; Esc "
            "stops it.",
        )
        windows = sorted(windows, key=lambda window: window.hwnd != first) if first else windows
        rows = window_rows(windows, process_name)[:-1]  # one window: never "All my screens"
        self.set_rows(rows, focus=next((row for row in rows if first and row.value == first), None))


class LookWindowPicker(PopupList):
    """Which window Sidelight may take a screenshot of for the chat; ``chosen(hwnd)``. Picking one is the OK."""

    def __init__(self, windows: list[WindowInfo], process_name, model_label: str, parent=None) -> None:
        super().__init__(
            "Which window may Sidelight look at?",
            parent,
            footer="Sidelight takes a screenshot of the window you pick and sends it to "
            f"{html.escape(model_label)} with your question.",
        )
        self.set_rows(window_rows(windows, process_name)[:-1])


ROOM_ONCE, ROOM_ALWAYS, ROOM_NO = "once", "always", "no"


def room_rows(app: str) -> list[ChoiceRow]:
    return [
        ChoiceRow(
            ROOM_ONCE,
            "Yes, make it smaller",
            f"{app} moves beside Sidelight. Click Done in Sidelight to put it back",
            glyph="snip_window",
        ),
        ChoiceRow(ROOM_ALWAYS, "Yes, and don't ask again", "You can change this in Settings → Capture", glyph="check"),
        ChoiceRow(ROOM_NO, "No, leave it as it is", "Sidelight can't point at what its panel covers", glyph="close"),
    ]


class RoomPicker(PopupList):
    """Ask before making a window Sidelight's panel covers smaller; ``chosen(ROOM_ONCE | ROOM_ALWAYS | ROOM_NO)``.
    Closing it is a no to the whole Show where."""

    def __init__(self, app: str, parent=None) -> None:
        super().__init__(
            f"Make {app} smaller?",
            parent,
            footer=f"Sidelight's panel covers part of {html.escape(app)}, and Sidelight can only point at what it can see.",
        )
        rows = room_rows(app)
        self.set_rows(rows, focus=rows[0])
