"""Borrowing the clipboard to paste a suggestion: what can be put back, when Sidelight won't paste, and the restore."""

import pytest
from PySide6.QtCore import QByteArray, QMimeData
from PySide6.QtGui import QClipboard, QColor, QGuiApplication, QImage

from sidelight.platform import input as input_module
from sidelight.platform.input import (
    NO_HISTORY_FORMAT,
    VK_A,
    VK_CONTROL,
    VK_END,
    VK_V,
    Keyboard,
    restorable,
    snapshot,
)

RTF = 'application/x-qt-windows-mime;value="Rich Text Format"'
CF_UNICODETEXT, CF_HDROP, CF_ENHMETAFILE = 13, 15, 14


@pytest.mark.parametrize(
    ("formats", "expected"),
    [
        ([], True),
        ([(13, ""), (1, ""), (7, ""), (16, "")], True),  # plain text
        ([(13, ""), (0xC0A1, "HTML Format"), (0xC0A2, "Rich Text Format")], True),  # text from a browser or terminal
        ([(8, ""), (2, ""), (17, ""), (0xC0B0, "PNG")], True),  # a screenshot
        ([(CF_HDROP, ""), (0xC0C0, "Shell IDList Array")], False),  # files copied in Explorer
        ([(13, ""), (0xC0D0, "Embed Source"), (0xC0D1, "Object Descriptor")], False),  # an Office copy
        ([(13, ""), (CF_ENHMETAFILE, "")], False),  # a metafile
    ],
)
def test_restorable(formats, expected):
    assert restorable(formats) is expected


def test_snapshot_keeps_images_text_and_raw_formats(qtbot):
    image = QImage(50, 40, QImage.Format.Format_ARGB32)
    image.fill(QColor("red"))
    data = QMimeData()
    data.setImageData(image)
    data.setText("hello")
    data.setData(RTF, QByteArray(b"{\\rtf1 hi}"))
    data.setData('application/x-qt-windows-mime;value="Ole Private Data"', QByteArray(b"\x01"))
    copy, complete = snapshot(data)
    assert complete and copy.text() == "hello" and copy.data(RTF) == QByteArray(b"{\\rtf1 hi}")
    assert copy.imageData().size() == image.size()  # images come back as pixels, not as an empty format
    assert not any("Ole Private Data" in fmt for fmt in copy.formats())
    unreadable = QMimeData()
    unreadable.setData(RTF, QByteArray())
    assert snapshot(unreadable)[1] is False and snapshot(None)[1] is True


@pytest.fixture
def clipboard(qtbot, monkeypatch):
    sent = []

    def send(events):
        sent.append([(event.u.ki.wVk, event.u.ki.dwFlags) for event in events])
        return True

    monkeypatch.setattr(input_module, "clipboard_formats", lambda: [(CF_UNICODETEXT, "")])
    monkeypatch.setattr(input_module, "send_inputs", send)
    board = QGuiApplication.clipboard()
    board.setText("original")
    yield board, sent
    board.clear()


def test_paste_borrows_the_clipboard_and_puts_it_back(clipboard):
    board, sent = clipboard
    pending = Keyboard(restore_fallback_ms=60000).paste("Suggested text", select_all=True)
    assert pending is not None and board.text() == "Suggested text"
    assert NO_HISTORY_FORMAT in board.mimeData().formats()  # kept out of clipboard history
    (keys,) = sent  # one SendInput call: nothing can come in between Ctrl+A and Ctrl+V
    assert [vk for vk, flags in keys if not flags] == [VK_CONTROL, VK_A, VK_CONTROL, VK_V]
    pending.restore()
    assert board.text() == "original"
    board.setText("copied later")
    pending.restore()  # only once
    assert board.text() == "copied later"


def test_a_paste_can_go_to_the_end_first(clipboard):
    _board, sent = clipboard
    Keyboard(restore_fallback_ms=60000).paste("More", to_end=True).restore()
    (keys,) = sent
    assert [vk for vk, flags in keys if not flags] == [VK_CONTROL, VK_END, VK_CONTROL, VK_V]


def test_an_app_gets_the_clipboard_back_on_its_own(clipboard, qtbot):
    board, _ = clipboard
    Keyboard(restore_fallback_ms=50).paste("x", sandboxed=False)
    qtbot.waitUntil(lambda: board.text() == "original", timeout=3000)


def test_a_page_that_holds_the_paste_back_never_gets_the_earlier_clipboard(clipboard, qtbot):
    board, _ = clipboard
    board.setText("hunter2")  # e.g. a password the user just copied from their password manager
    pending = Keyboard(restore_fallback_ms=50).paste("Suggested text")  # web pages are sandboxed by default
    qtbot.wait(300)  # the page still hasn't handled Ctrl+V when Sidelight gives up waiting
    assert pending.restored and board.text() == "Suggested text"  # a late Ctrl+V pastes the suggestion, nothing else
    pending.give_up()
    pending.restore()
    assert board.text() == "Suggested text"  # given up for good: nothing brings the old content back later


def test_a_confirmed_paste_into_a_page_gives_the_clipboard_back(clipboard):
    board, _ = clipboard
    pending = Keyboard(restore_fallback_ms=60000).paste("x")
    pending.restore()  # the field shows the text: the page has handled Ctrl+V
    assert board.text() == "original"


def test_a_newer_copy_is_not_overwritten(clipboard):
    board, _ = clipboard
    pending = Keyboard(restore_fallback_ms=60000).paste("x")
    board.setText("copied meanwhile")
    pending.restore()
    assert board.text() == "copied meanwhile"


def test_clicks_use_the_primary_button_also_when_the_buttons_are_swapped(monkeypatch):
    left = (input_module.MOUSEEVENTF_LEFTDOWN, input_module.MOUSEEVENTF_LEFTUP)
    right = (input_module.MOUSEEVENTF_RIGHTDOWN, input_module.MOUSEEVENTF_RIGHTUP)
    monkeypatch.setattr(input_module, "_swapped_buttons", lambda: False)
    assert input_module._button_flags("left") == left and input_module._button_flags("right") == right
    monkeypatch.setattr(input_module, "_swapped_buttons", lambda: True)  # left-handed mouse settings
    assert input_module._button_flags("left") == right and input_module._button_flags("right") == left


def test_no_paste_when_the_clipboard_cannot_be_put_back_or_set(clipboard, monkeypatch):
    board, sent = clipboard
    keyboard = Keyboard(restore_fallback_ms=60000)
    monkeypatch.setattr(input_module, "clipboard_formats", lambda: None)  # another app holds it open
    assert keyboard.paste("x") is None
    monkeypatch.setattr(input_module, "clipboard_formats", lambda: [(CF_HDROP, "")])  # files
    assert keyboard.paste("x") is None
    assert board.text() == "original" and sent == []
    monkeypatch.setattr(input_module, "clipboard_formats", lambda: [(CF_UNICODETEXT, "")])
    assert keyboard.paste("x", allowed=lambda: False) is None  # another window took the focus
    assert board.text() == "original" and sent == []
    monkeypatch.setattr(QClipboard, "setMimeData", lambda self, data, mode=QClipboard.Mode.Clipboard: None)
    assert keyboard.paste("x") is None  # setting the clipboard failed: Ctrl+V would paste the old content
    assert board.text() == "original" and sent == []
