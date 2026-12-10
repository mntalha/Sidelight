"""Picking: which web page to read, a text box to fill (Fill button, Fill on a suggestion, text selected in a reply),
code editors on web pages, and the app names."""

from concurrent.futures import Future
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QUrl
from PySide6.QtGui import QTextCursor
from shiboken6 import isValid

from sidelight.actions import fill as fill_module
from sidelight.actions.fill import FieldFiller, FillResult, fill_request, shows_in_editor
from sidelight.capture.field_pick import FieldPicker, PickTarget
from sidelight.config import CaptureSettings, MemorySecretStore, Settings
from sidelight.geometry import Rect
from sidelight.platform.apps import app_label, is_browser
from sidelight.platform.hotkeys import hotkey_label
from sidelight.platform.uia import (
    BrowserTab,
    FieldInfo,
    PageText,
    PlaceTarget,
    UIAutomationService,
    editor_name,
    hides_its_text,
    tab_title,
)
from sidelight.ui.chat_view import MessageWidget
from sidelight.ui.composer import Composer
from sidelight.ui.markdown_render import action_href
from sidelight.ui.pickers import PagePicker, front_page, page_rows


def done(value) -> Future:
    future = Future()
    future.set_result(value)
    return future


TABS = [
    BrowserTab(1, 100, "msedge.exe", "Create collection · GeoCatalog", True, 1),
    BrowserTab(2, 100, "msedge.exe", "Pricing · Contoso", False, 1),
    BrowserTab(3, 200, "chrome.exe", "Docs", True, 2, minimized=True),
]


def test_app_names():
    assert app_label("msedge.exe") == "Edge" and app_label("Code.exe") == "VS Code" and app_label("myapp.exe") == "myapp"
    assert is_browser("CHROME.EXE") and not is_browser("code.exe")


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("Create collection - Memory usage - 71.3 MB", "Create collection"),
        ("Radio - Audio playing", "Radio"),
        ("Docs - Contoso - Memory usage - 1,024 KB - Audio muted", "Docs - Contoso"),
        ("Pricing - Contoso", "Pricing - Contoso"),
        ("  Spaced   out  ", "Spaced out"),
    ],
)
def test_tab_titles_lose_what_browsers_append(name, title):
    assert tab_title(name) == title


# ---- which page to read ---------------------------------------------------------------------------------------------


def test_page_rows_say_where_each_page_is(qtbot):
    rows = page_rows(TABS)
    assert [(row.title, row.detail) for row in rows] == [
        ("Create collection · GeoCatalog", "Edge · window 1 · showing"),
        ("Pricing · Contoso", "Edge · window 1 · background tab"),
        ("Docs", "Chrome · window 2 · minimized · showing"),
    ]
    assert page_rows(TABS[:2])[1].detail == "Edge · background tab"  # one window: no window numbers
    assert front_page(TABS) is TABS[0] and front_page([]) is None


def test_page_picker_starts_at_the_page_in_front(qtbot):
    picker = PagePicker()
    qtbot.addWidget(picker)
    assert picker.status.text() == "Looking for open pages…"
    picker.set_tabs(list(reversed(TABS)))
    assert picker.focusWidget() is picker.rows[2] and picker.rows[2].value is TABS[0]
    with qtbot.waitSignal(picker.chosen) as chosen:
        picker.rows[1].click()
    assert chosen.args == [TABS[1]]


PRICING = PageText("Pricing", "https://contoso.com/pricing", "Basic plan $10")


class TabsUIA:
    def __init__(self, tabs, page=PRICING):
        self.tabs, self.page = tabs, page
        self.reads: list[int] = []

    def list_tabs(self, windows):
        self.windows = windows
        return done(self.tabs)

    def read_tab(self, token, max_chars):
        self.reads.append(token)
        return done(self.page)

    def shutdown(self):
        pass


@pytest.fixture
def sidelight(qtbot):
    from sidelight.app import SidelightApp

    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.field_picker.cancel()
    app.streamer.reset()
    app.pointer.shutdown()


def browsers(monkeypatch, sidelight, count=2):
    windows = [SimpleNamespace(hwnd=100 + i, pid=7, minimized=False, title="w") for i in range(count)]
    monkeypatch.setattr(type(sidelight), "_browser_windows", staticmethod(lambda: windows))
    monkeypatch.setattr("sidelight.app.desktop.process_name", lambda pid: "msedge.exe")


def test_globe_asks_which_page_then_reads_only_that_one(sidelight, qtbot, monkeypatch):
    browsers(monkeypatch, sidelight)
    sidelight.uia = TabsUIA(TABS)
    sidelight.panel.composer.page_button.click()
    picker = sidelight._page_picker
    qtbot.waitUntil(lambda: len(picker.rows) == 3, timeout=3000)
    assert sidelight.uia.windows == [(100, "msedge.exe", False), (101, "msedge.exe", False)] and sidelight.uia.reads == []
    picker.rows[1].click()
    qtbot.waitUntil(lambda: len(sidelight.panel.composer.captures()) == 1, timeout=3000)
    (page,) = sidelight.panel.composer.captures()
    assert sidelight.uia.reads == [2] and page.url == "https://contoso.com/pricing" and page.app == "msedge.exe"


def test_a_single_page_is_read_without_asking(sidelight, qtbot, monkeypatch):
    browsers(monkeypatch, sidelight, count=1)
    sidelight.uia = TabsUIA(TABS[:1])
    sidelight.choose_page()
    qtbot.waitUntil(lambda: sidelight.uia.reads == [1], timeout=3000)
    assert not isValid(sidelight._page_picker) or not sidelight._page_picker.isVisible()


@pytest.mark.accessibility
def test_page_reading_problems_are_reported(sidelight, qtbot, monkeypatch):
    monkeypatch.setattr(type(sidelight), "_browser_windows", staticmethod(lambda: []))
    sidelight.choose_page()
    assert "No browser window found" in sidelight.panel.content.status.text()
    browsers(monkeypatch, sidelight)
    sidelight.uia = TabsUIA(TABS, page=None)
    sidelight._read_chosen_tab(TABS[1])
    qtbot.waitUntil(lambda: "Couldn't read “Pricing · Contoso”" in sidelight.panel.content.status.text(), timeout=3000)


# ---- picking a text box ---------------------------------------------------------------------------------------------


def test_field_picker_outlines_the_box_under_the_mouse_and_reports_the_click(qtbot, monkeypatch):
    monkeypatch.setattr("sidelight.capture.field_pick.desktop.cursor_pos", lambda: (50, 50))
    picker = FieldPicker()
    picker.start("Click the box")
    assert picker.active and picker.hint == "Click the box"
    big, small = PickTarget(Rect(0, 0, 400, 300), "Form"), PickTarget(Rect(40, 40, 100, 20), "Subject")
    picker.set_targets([big, small])
    assert picker.hovered is small  # the innermost box under the mouse
    picker.hover(300, 200)
    assert picker.hovered is big
    with qtbot.waitSignal(picker.picked) as picked:
        picker.pick(60, 45, True)
    assert picked.args == [60, 45, True] and not picker.active
    picker.start("again")
    with qtbot.waitSignal(picker.cancelled):
        picker.cancel()
    assert not picker.active


class FieldUIA:
    def __init__(self, info, outlines=()):
        self.info = info
        self.outlines = list(outlines)
        self.see_through = None

    def inspect_field(self, x, y, max_context_chars=2500):
        self.at = (x, y)
        return done(self.info)

    def field_outlines(self, exclude_pid, see_through=()):
        self.see_through = list(see_through)
        return done(self.outlines)

    def shutdown(self):
        pass


@pytest.fixture
def put_calls(sidelight, monkeypatch):
    calls = []

    def fake_put(info, text, **kwargs):
        calls.append((info, text, kwargs))
        sidelight._end_fill()  # as when the real fill finishes
        return True

    monkeypatch.setattr(sidelight.filler, "put", fake_put)
    monkeypatch.setattr("sidelight.app.desktop.root_window_at", lambda x, y: 4242)
    monkeypatch.setattr("sidelight.app.desktop.window_pid", lambda hwnd: -1)
    monkeypatch.setattr("sidelight.app.desktop.describe_window", lambda hwnd: ("notepad.exe", "Untitled"))
    clicks = []
    monkeypatch.setattr("sidelight.app.click_at", lambda x, y: clicks.append((x, y)) or True)
    return calls, clicks


def test_fill_on_a_suggestion_puts_it_where_the_user_clicks(sidelight, qtbot, put_calls):
    calls, clicks = put_calls
    box = FieldInfo(point=(0, 0), name="Message", rect=Rect(100, 100, 400, 200), multiline=True, token=3)
    outline = PlaceTarget("field", "Edit", "Message", Rect(100, 100, 400, 200), 4242, "notepad.exe", "Untitled")
    sidelight.uia = FieldUIA(box, [outline])  # no list_places: picking must leave a "Show where" guide's places alone
    sidelight.fill_with("Thanks,\nTalha")
    assert sidelight.field_picker.active and "Shift+click replaces" in sidelight.field_picker.hint
    qtbot.waitUntil(lambda: bool(sidelight.field_picker.targets), timeout=3000)
    assert sidelight.field_picker.targets[0].rect == outline.rect
    assert sidelight.uia.see_through == sidelight.field_picker.window_ids() != []  # the pick layers don't hide the boxes
    sidelight.field_picker.pick(150, 160, False)
    qtbot.waitUntil(lambda: bool(calls), timeout=3000)
    info, text, options = calls[0]
    assert sidelight.uia.at == (150, 160) and text == "Thanks,\nTalha" and options["insert"] and options["hwnd"] == 4242
    assert clicks == [(150, 160)]  # the click goes on to the box, so the text lands at that spot
    sidelight.fill_with("Hello")
    sidelight.field_picker.pick(150, 160, True)  # Shift+click: replace what's in the box
    qtbot.waitUntil(lambda: len(calls) == 2, timeout=3000)
    assert calls[1][2]["insert"] is False and clicks == [(150, 160)]


def test_single_line_boxes_get_replaced_and_misses_are_reported(sidelight, qtbot, put_calls):
    calls, clicks = put_calls
    sidelight.uia = FieldUIA(FieldInfo(point=(0, 0), name="Subject", rect=Rect(10, 10, 300, 24), token=4))
    sidelight.fill_with("Q3 sync")
    sidelight.field_picker.pick(20, 20, False)
    qtbot.waitUntil(lambda: bool(calls), timeout=3000)
    assert calls[0][2]["insert"] is False and clicks == []
    sidelight.uia = FieldUIA(None)
    sidelight.fill_with("x")
    sidelight.field_picker.pick(5, 5, False)
    qtbot.waitUntil(lambda: "No text box there" in sidelight.panel.content.status.text(), timeout=3000)
    assert sidelight.panel._capture_guard == 0


def test_fill_puts_only_the_body_of_an_http_request_into_a_web_page(sidelight, qtbot, put_calls, monkeypatch):
    calls, _clicks = put_calls
    body = '{\n  "type": "Collection",\n  "id": "my-new-collection"\n}'
    request = "POST https://<endpoint>/stac/collections\nAuthorization: Bearer <token>\n\n" + body
    box = FieldInfo(point=(0, 0), name="Collection JSON", rect=Rect(100, 100, 400, 200), multiline=True, token=3)
    sidelight.uia = FieldUIA(box)
    monkeypatch.setattr("sidelight.app.desktop.describe_window", lambda hwnd: ("msedge.exe", "GeoCatalog"))
    sidelight.fill_with(request)
    sidelight.field_picker.pick(150, 160, True)
    qtbot.waitUntil(lambda: bool(calls), timeout=3000)
    assert calls[0][1] == body  # never the request line and the Authorization header
    monkeypatch.setattr("sidelight.app.desktop.describe_window", lambda hwnd: ("Code.exe", "requests.http"))
    sidelight.fill_with(request)
    sidelight.field_picker.pick(150, 160, True)
    qtbot.waitUntil(lambda: len(calls) == 2, timeout=3000)
    assert calls[1][1] == request  # outside a browser (e.g. a .http file) it's all of it


def test_fill_button_picks_a_box_for_the_model(sidelight, qtbot, monkeypatch):
    sidelight.panel.composer.fill_button.click()
    assert "needs a real model" in sidelight.panel.content.status.text() and not sidelight.field_picker.active
    sidelight.settings.providers["ollama"].models = ["llava"]
    sidelight.settings.provider, sidelight.settings.model = "ollama", "llava"
    sidelight.uia = FieldUIA(None)
    fills = []
    monkeypatch.setattr(sidelight, "fill_at_cursor", lambda at=None: fills.append(at))
    sidelight.panel.composer.fill_button.click()
    assert sidelight.field_picker.active and sidelight.panel._capture_guard == 1
    sidelight.field_picker.pick(70, 80, False)
    qtbot.waitUntil(lambda: fills == [(70, 80)], timeout=3000)
    assert sidelight.panel._capture_guard == 0
    sidelight.panel.composer.fill_button.click()
    sidelight.field_picker.cancel()
    assert sidelight.panel._capture_guard == 0 and sidelight._pick_text is None


def test_code_blocks_and_selected_text_offer_fill(qtbot):
    message = MessageWidget("assistant", "Model", placeable=True)
    qtbot.addWidget(message)
    message.set_markdown("Use this subject:\n\n```\nQ3 planning sync\n```", done=True)
    assert "Fill" in message.body.toPlainText()
    with qtbot.waitSignal(message.fill_requested) as fill:
        message.body._on_anchor(QUrl(action_href(message.body.action_key, "fill", 0)))
    assert fill.args == ["Q3 planning sync"]
    message.show()
    cursor = message.body.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.Start)
    cursor.movePosition(QTextCursor.MoveOperation.NextWord, QTextCursor.MoveMode.KeepAnchor, 2)
    message.body.setTextCursor(cursor)
    message.body.selection_finished.emit(message.body.selected_text(), message.mapToGlobal(QPoint(40, 30)))
    assert message.selection_bar.isVisible() and message.selection_bar.text == "Use this"
    with qtbot.waitSignal(message.fill_requested) as fill:
        message.selection_bar.findChildren(type(message.place_button))[0].click()
    assert fill.args == ["Use this"] and not message.selection_bar.isVisible()
    message.body.selection_finished.emit("Use this", message.mapToGlobal(QPoint(40, 30)))
    with qtbot.waitSignal(message.place_requested) as place:
        message.selection_bar.findChildren(type(message.place_button))[1].click()
    assert place.args == ["Use this", True]
    note = MessageWidget("assistant", "Sidelight · filled a field")
    qtbot.addWidget(note)
    note.set_markdown("```\nx\n```", done=True)
    with qtbot.assertNotEmitted(note.fill_requested):
        note.body._on_anchor(QUrl(action_href(note.body.action_key, "fill", 0)))


def test_composer_has_fill_and_no_camera(qtbot):
    composer = Composer()
    qtbot.addWidget(composer)
    composer.set_hotkeys({"fill": "Ctrl+Alt+F"})
    assert hotkey_label("Ctrl+Alt+F") in composer.fill_button.toolTip() and not hasattr(composer, "region_button")
    with qtbot.waitSignal(composer.fill_requested):
        composer.fill_button.click()


def test_a_long_hint_is_shortened_rather_than_pushing_send_out(qtbot):
    composer = Composer()
    qtbot.addWidget(composer)
    composer.set_hotkeys({"point": "Ctrl+Alt+P"})
    composer.resize(240, 120)
    composer.show()
    qtbot.waitExposed(composer)
    composer.grab()  # paints the shortened hint
    assert composer.hint.text() == f"{hotkey_label('Ctrl+Alt+P')}: capture what's under the mouse"
    assert composer.send_button.geometry().right() <= composer.contentsRect().right()
    assert composer.hint.geometry().right() < composer.send_button.geometry().left()


# ---- code editors on web pages ------------------------------------------------------------------------------------


class Node:
    def __init__(self, cls, rect, parent=None):
        self.CurrentClassName = cls
        self.CurrentBoundingRectangle = SimpleNamespace(left=rect[0], top=rect[1], right=rect[0] + rect[2], bottom=rect[1] + rect[3])
        self.parent = parent


def test_a_code_editors_hidden_input_is_shown_as_the_editor():
    service = UIAutomationService()
    service._uia = SimpleNamespace(ControlViewWalker=SimpleNamespace(GetParentElement=lambda node: node.parent))
    page = Node("", (0, 0, 1200, 900))
    editor = Node("monaco-editor no-user-select vs", (100, 200, 600, 400), page)
    lines = Node("overflow-guard", (100, 200, 600, 400), editor)
    textarea = Node("inputarea monaco-mouse-cursor-text", (130, 220, 1, 18), lines)
    assert service._editor_area(textarea) is editor
    assert service._editor_area(Node("", (10, 10, 300, 24), page)) is None  # an ordinary text box
    assert service._is_editor_area(editor) and not service._is_editor_area(page)
    tiny_editor = Node("cm-editor", (0, 0, 30, 10), page)
    assert service._editor_area(Node("", (1, 1, 1, 1), tiny_editor)) is None  # too small to be the editor
    chat = Node("monaco-editor no-user-select vs", (700, 800, 640, 60), page)  # e.g. VS Code's chat input
    assert service._editor_area(Node("native-edit-context", (705, 810, 625, 20), chat)) is chat
    codemirror = Node("cm-editor cm-focused", (100, 100, 500, 300), page)
    content = Node("cm-content cm-lineWrapping", (130, 100, 470, 300), Node("cm-scroller", (100, 100, 500, 300), codemirror))
    assert service._editor_area(content) is codemirror
    service.shutdown()


def test_shows_in_editor_looks_for_a_line_that_is_new():
    template = '1\n2\n3\n4\n{\n"id"\n:\n""\n,\n"type"\n:\n"Collection"\n}'  # Monaco: line numbers, then token by token
    pasted = '1\n2\n3\n4\n{\n"id"\n:\n"landsat-c2"\n,\n"type"\n:\n"Collection"\n}'
    text = '{\n  "id": "landsat-c2",\n  "type": "Collection"\n}'
    assert shows_in_editor(pasted, text, template)
    assert not shows_in_editor(template, text, template)  # "{" and the "type" line were there before: no proof
    assert shows_in_editor(template, '{\n  "type": "Collection"\n}', template)  # nothing new to look for
    assert not shows_in_editor(pasted, '{"id": "sentinel-2"}')
    assert not shows_in_editor(pasted, "   \n")


def test_a_code_editor_is_only_focused_and_its_own_keys_do_the_rest(monkeypatch):
    service = UIAutomationService()
    service._fields[7] = SimpleNamespace(SetFocus=lambda: None)
    service._field_editors[7] = object()
    focus = iter([False, True])  # the user hadn't clicked into the editor; focused once Sidelight focuses it
    monkeypatch.setattr(service, "_has_focus", lambda element: next(focus))
    monkeypatch.setattr(service, "_text_pattern", lambda element: pytest.fail("the hidden input must not be selected"))
    monkeypatch.setattr("sidelight.platform.uia.time.sleep", lambda seconds: None)
    assert service._prepare_fill(7, False, insert=True) == {"focused": True, "selected": False, "to_end": True}
    focus = iter([True, True])  # clicked into it first: the text goes in at that spot
    assert service._prepare_fill(7, False, insert=True)["to_end"] is False
    focus = iter([True])  # replacing: Ctrl+A goes with the paste
    assert service._prepare_fill(7, True) == {"focused": True, "selected": False, "to_end": False}
    service.shutdown()


class EditorUIA:
    def __init__(self, target, shows=""):
        self.target, self.shows = target, shows
        self.set_values: list[str] = []

    def inspect_field(self, x, y, max_context_chars=2500):
        return done(self.target)

    def prepare_fill(self, token, select_all, insert=False):
        return done({"focused": True, "selected": False})

    def set_field_value(self, token, text):
        self.set_values.append(text)
        return done(True)

    def field_value(self, token):
        return done(self.shows)


class PasteKeyboard:
    def __init__(self, uia, works=True):
        self.uia, self.works = uia, works
        self.pastes = []
        self.restored = []
        self.sandboxed = []

    def modifiers_down(self):
        return False

    def paste(self, text, *, select_all=False, to_end=False, allowed=lambda: True, sandboxed=True):
        self.pastes.append((text, select_all))
        self.sandboxed.append(sandboxed)
        if self.works:
            self.uia.shows = "1\n" + text
        done = lambda: self.restored.append(text)  # noqa: E731
        return SimpleNamespace(restore=done, give_up=done) if self.works is not None else None


@pytest.mark.parametrize(("works", "outcome"), [(True, "verified"), (False, "unconfirmed"), (None, "failed")])
def test_a_code_editor_is_pasted_into_and_never_set_directly(qtbot, monkeypatch, works, outcome):
    monkeypatch.setattr(fill_module.desktop, "foreground_window", lambda: 9)
    monkeypatch.setattr(fill_module.desktop, "root_of", lambda hwnd: hwnd)
    editor = FieldInfo(point=(0, 0), name="Collection JSON", control_type="Code editor", value="{ }", multiline=True,
                       token=5, editor=True)
    uia = EditorUIA(editor)
    keyboard = PasteKeyboard(uia, works)
    filler = FieldFiller(uia, lambda: CaptureSettings(), keyboard=keyboard, grab=lambda x, y: (None, None))
    result = {}
    filler.filled.connect(lambda r: result.setdefault("filled", r))
    filler.failed.connect(lambda m: result.setdefault("failed", m))
    filler.put(editor, '{\n  "id": "landsat"\n}', hwnd=9, app="msedge.exe", window_title="GeoCatalog", insert=False)
    qtbot.waitUntil(lambda: bool(result), timeout=5000)
    assert uia.set_values == []  # never SetValue on a code editor's hidden input
    if outcome != "failed":
        assert keyboard.sandboxed == [True]  # a page: its clipboard only comes back once the paste is confirmed
    if outcome == "failed":
        assert "Click Copy" in result["failed"]
    else:
        assert result["filled"].verified is (outcome == "verified") and keyboard.pastes[0][1] is True  # select all first


# ---- code editors that keep their text to themselves (VS Code without a screen reader) ------------------------------

VS_CODE_NOTE = "The editor is not accessible at this time. To enable screen reader optimized mode, use Shift+Alt+F1"


def test_an_editors_note_about_screen_readers_is_not_its_name():
    assert hides_its_text(VS_CODE_NOTE) and editor_name(VS_CODE_NOTE) == ""
    assert not hides_its_text("Editor content") and editor_name("Editor content") == "Editor content"
    assert FieldInfo(point=(0, 0), name=editor_name(VS_CODE_NOTE), control_type="Code editor").label() == "Code editor"


def test_the_model_is_told_when_an_editor_hides_its_text():
    editor = FieldInfo(point=(0, 0), control_type="Code editor", multiline=True, editor=True, readable=False)
    request = fill_request(editor, app="Code.exe", window_title="app.py", page=None, instructions="", history="")
    assert "doesn't show its text to other apps" in request and "reply with only the text to add there" in request
    assert "Current content: (empty)" not in request


def test_an_editor_that_hides_its_text_is_checked_once_and_cleared_on_shift_click(qtbot, monkeypatch):
    monkeypatch.setattr(fill_module.desktop, "foreground_window", lambda: 9)
    monkeypatch.setattr(fill_module.desktop, "root_of", lambda hwnd: hwnd)
    editor = FieldInfo(point=(0, 0), control_type="Code editor", multiline=True, token=5, editor=True, readable=False)
    uia = EditorUIA(editor)
    reads = []
    read = uia.field_value
    uia.field_value = lambda token: reads.append(token) or read(token)
    keyboard = PasteKeyboard(uia, works=False)  # the paste lands, but nothing can be read back
    filler = FieldFiller(uia, lambda: CaptureSettings(), keyboard=keyboard, grab=lambda x, y: (None, None))
    result = {}
    filler.filled.connect(lambda r: result.setdefault("filled", r))
    filler.put(editor, "print('hi')", hwnd=9, app="Code.exe", window_title="app.py", insert=False)  # Shift+click
    qtbot.waitUntil(lambda: bool(result), timeout=5000)
    assert keyboard.pastes == [("print('hi')", True)]  # replacing: the editor's own Ctrl+A, though its text is unknown
    assert reads == [5] and keyboard.restored == ["print('hi')"]  # no point in asking again; the clipboard goes back
    assert keyboard.sandboxed == [False]  # an app (unlike a page) could read the clipboard anyway
    assert result["filled"].verified is False and uia.set_values == []


def test_a_put_into_an_editor_that_hides_its_text_says_why_it_was_not_checked(sidelight):
    target = FieldInfo(point=(0, 0), control_type="Code editor", multiline=True, editor=True, readable=False)
    sidelight._on_filled(FillResult(target, "print('hi')", "Code.exe", "paste", False, kind="put"))
    note = sidelight.panel.chat.messages()[-1].text
    assert "doesn't show its text to other apps" in note and "couldn't confirm" not in note
