import uuid

import pytest
from PySide6.QtCore import QMimeData, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage

from glanceai.app import GlanceApp
from glanceai.capture.overlay import OverlayResult, RegionSelector, SelectionOverlay, WindowSnap
from glanceai.capture.screens import ScreenGeom
from glanceai.chat.streamer import ChatStreamer
from glanceai.config import MemorySecretStore, PanelSettings, ProviderSettings, Settings
from glanceai.geometry import Rect
from glanceai.llm.base import ChatProvider
from glanceai.llm.demo import DemoProvider
from glanceai.llm.types import Message, ProviderError
from glanceai.platform.win32 import WindowInfo
from glanceai.single_instance import SingleInstance
from glanceai.ui.chat_view import ChatView, MarkdownView, MessageWidget
from glanceai.ui.composer import Composer
from glanceai.ui.panel import GlancePanel
from glanceai.ui.settings_dialog import SettingsDialog

# ---- panel ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def panel(qtbot):
    widget = GlancePanel(PanelSettings(width=420, peek=20, margin=10, auto_hide_delay_ms=300))
    qtbot.addWidget(widget)
    widget.place_on_screen(QGuiApplication.primaryScreen())
    widget.show()
    return widget


def test_panel_geometry_expanded_and_tucked_away(panel):
    avail = QGuiApplication.primaryScreen().availableGeometry()
    expanded, collapsed = panel.geometry_for(1.0), panel.geometry_for(0.0)
    assert expanded.width() == 420 and expanded.right() == avail.right() - 10 and expanded.top() == avail.top() + 10
    assert collapsed.width() == 20 and collapsed.right() == avail.right()
    assert panel.content.width() == 420 and panel.content.height() == expanded.height()


def test_panel_slides_out_and_back(panel, qtbot):
    panel.collapse()
    qtbot.waitUntil(lambda: panel.width() == 20, timeout=3000)
    assert panel.is_collapsed
    panel.expand()
    qtbot.waitUntil(lambda: panel.width() == 420, timeout=3000)
    assert not panel.is_collapsed


def test_handle_click_toggles(panel, qtbot):
    qtbot.mouseClick(panel.handle, Qt.MouseButton.LeftButton)
    assert panel.is_collapsed
    qtbot.mouseClick(panel.handle, Qt.MouseButton.LeftButton)
    assert not panel.is_collapsed


def test_auto_hide_respects_pin_focus_and_captures(panel, monkeypatch):
    monkeypatch.setattr(panel, "_app_has_focus", lambda: False)
    monkeypatch.setattr(panel, "_cursor_over_panel", lambda: False)
    panel.header.pin.setChecked(True)
    panel._maybe_auto_hide()
    assert not panel.is_collapsed
    panel.header.pin.setChecked(False)
    panel.begin_capture()
    panel._maybe_auto_hide()
    assert not panel.is_collapsed
    panel.end_capture()
    monkeypatch.setattr(panel, "_app_has_focus", lambda: True)
    panel._maybe_auto_hide()
    assert not panel.is_collapsed
    monkeypatch.setattr(panel, "_app_has_focus", lambda: False)
    panel._maybe_auto_hide()
    assert panel.is_collapsed


def test_unread_badge_when_tucked_away(panel):
    panel.notify_reply_ready()
    assert not panel.handle.unread
    panel.collapse()
    panel.notify_reply_ready()
    assert panel.handle.unread
    panel.expand()
    assert not panel.handle.unread
    panel.set_busy(True)
    assert panel.handle.busy and panel.composer._busy
    panel.set_busy(False)


def test_model_picker(panel, qtbot):
    panel.set_models([("demo", "demo", "Offline demo"), ("openai", "gpt-4.1", "gpt-4.1 · OpenAI")], ("openai", "gpt-4.1"))
    combo = panel.header.model
    assert combo.currentText() == "gpt-4.1 · OpenAI"
    with qtbot.waitSignal(panel.model_selected) as blocker:
        combo.activated.emit(0)
    assert blocker.args == ["demo", "demo"]
    with qtbot.waitSignal(panel.settings_requested):
        combo.activated.emit(combo.count() - 1)
    assert combo.currentIndex() == 0


# ---- composer & chat view -------------------------------------------------------------------------------------------


def test_composer_enter_sends_text_and_captures(qtbot, make_capture):
    composer = Composer()
    qtbot.addWidget(composer)
    capture = make_capture()
    composer.add_capture(capture)
    composer.input.setPlainText("what is this?")
    with qtbot.waitSignal(composer.send_requested) as blocker:
        qtbot.keyClick(composer.input, Qt.Key.Key_Return)
    assert blocker.args == ["what is this?", [capture]]
    assert composer.captures() == [] and composer.input.toPlainText() == ""


def test_composer_shift_enter_busy_and_restore(qtbot, make_capture):
    composer = Composer()
    qtbot.addWidget(composer)
    with qtbot.assertNotEmitted(composer.send_requested):
        composer.submit()  # nothing to send
        qtbot.keyClicks(composer.input, "a")
        qtbot.keyClick(composer.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert composer.input.toPlainText() == "a\n"
    composer.set_busy(True)
    with qtbot.waitSignal(composer.stop_requested):
        composer.send_button.click()
    composer.set_busy(False)
    composer.input.clear()
    capture = make_capture()
    composer.restore("again", [capture])
    assert composer.input.toPlainText() == "again" and composer.captures() == [capture]
    composer.remove_capture(capture.id)
    assert composer.captures() == []


def test_composer_paste_image_becomes_capture(qtbot):
    composer = Composer()
    qtbot.addWidget(composer)
    image = QImage(30, 20, QImage.Format.Format_RGB32)
    image.fill(QColor("green"))
    mime = QMimeData()
    mime.setImageData(image)
    composer.input.insertFromMimeData(mime)
    (capture,) = composer.captures()
    assert capture.kind == "clipboard" and (capture.width, capture.height) == (30, 20)


def test_chat_view_messages(qtbot):
    view = ChatView()
    qtbot.addWidget(view)
    view.resize(400, 600)
    view.show()
    message = MessageWidget("assistant", "Model")
    message.set_markdown("Hello **world**\n```py\nx = 1\n```", done=True)
    view.add_message(message)
    assert view.messages() == [message] and not view.empty.isVisible()
    assert message.body.code_blocks == ["x = 1"] and message.copy_button.isVisibleTo(message)
    view.clear()
    assert view.messages() == [] and view.empty.isVisibleTo(view)


def test_markdown_view_grows_with_content(qtbot):
    view = MarkdownView()
    qtbot.addWidget(view)
    view.resize(300, 20)
    view.show()
    view.set_markdown("\n\n".join(f"paragraph {i}" for i in range(20)))
    qtbot.waitUntil(lambda: view.height() > 200, timeout=2000)


# ---- region selection overlay -------------------------------------------------------------------------------------


def _geom() -> ScreenGeom:
    screen = QGuiApplication.primaryScreen()
    g = screen.geometry()
    return ScreenGeom(screen, QRect(g), Rect(g.x(), g.y(), g.width(), g.height()), 1.0)


def _white(geom: ScreenGeom) -> QImage:
    image = QImage(geom.physical.w, geom.physical.h, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    return image


def test_overlay_drag_selects_region(qtbot):
    geom = _geom()
    overlay = SelectionOverlay(geom, _white(geom), [], show_hint=True)
    qtbot.addWidget(overlay)
    overlay.show()
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
        qtbot.mouseMove(overlay, QPoint(300, 250))
        qtbot.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(300, 250))
    result = blocker.args[0]
    assert result.kind == "region"
    assert result.physical == Rect(geom.physical.x + 100, geom.physical.y + 100, 201, 151)


def test_overlay_click_snaps_to_window_or_screen(qtbot):
    geom = _geom()
    window = WindowInfo(hwnd=1, rect=Rect(50, 50, 200, 100), title="Editor", class_name="X", pid=1234)
    snap = WindowSnap(QRectF(50, 50, 200, 100), Rect(geom.physical.x + 50, geom.physical.y + 50, 200, 100), window)
    overlay = SelectionOverlay(geom, _white(geom), [snap], show_hint=False)
    qtbot.addWidget(overlay)
    overlay.show()
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 80))
    assert blocker.args[0] == OverlayResult("window", snap.physical, window)

    second = SelectionOverlay(geom, _white(geom), [snap], show_hint=False)
    qtbot.addWidget(second)
    second.show()
    with qtbot.waitSignal(second.finished) as blocker:
        qtbot.mouseClick(second, Qt.MouseButton.LeftButton, pos=QPoint(400, 400))
    assert blocker.args[0].kind == "screen"


def test_overlay_escape_cancels(qtbot):
    geom = _geom()
    overlay = SelectionOverlay(geom, _white(geom), [], show_hint=True)
    qtbot.addWidget(overlay)
    overlay.show()
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.keyClick(overlay, Qt.Key.Key_Escape)
    assert blocker.args == [None]


def test_region_selector_turns_selection_into_capture(qtbot):
    geom = _geom()
    selector = RegionSelector(lambda: 100)
    overlay = SelectionOverlay(geom, _white(geom), [], show_hint=False)
    selector._overlays = [overlay]
    selector._shots[id(overlay)] = (geom, _white(geom))
    with qtbot.waitSignal(selector.captured) as blocker:
        selector._on_finished(overlay, OverlayResult("region", Rect(geom.physical.x, geom.physical.y, 400, 200)))
    capture = blocker.args[0]
    assert (capture.kind, capture.width, capture.height) == ("region", 100, 50)
    assert capture.image_png.startswith(b"\x89PNG") and not selector.active


# ---- streaming -------------------------------------------------------------------------------------------------------


class _Failing(ChatProvider):
    def stream_chat(self, messages, model, cancel=None):
        yield "partial"
        raise ProviderError("nope")


def test_streamer_success_failure_and_cancel(qtbot):
    streamer = ChatStreamer()
    chunks: list[str] = []
    streamer.delta.connect(chunks.append)
    with qtbot.waitSignal(streamer.finished, timeout=10000) as blocker:
        streamer.start(DemoProvider("demo", ProviderSettings(kind="demo")), [Message("user", "hi")], "demo")
    text, cancelled = blocker.args
    assert not cancelled and "Offline demo" in text and "".join(chunks) == text and not streamer.busy

    with qtbot.waitSignal(streamer.failed, timeout=5000) as blocker:
        streamer.start(_Failing("x", ProviderSettings()), [Message("user", "hi")], "m")
    assert blocker.args == ["nope", "partial"]

    with qtbot.waitSignal(streamer.finished, timeout=10000) as blocker:
        streamer.start(DemoProvider("demo", ProviderSettings(kind="demo")), [Message("user", "hi")], "demo")
        streamer.cancel()
    assert blocker.args[1] is True


# ---- settings dialog & single instance -----------------------------------------------------------------------------


def test_settings_dialog_saves_provider_and_key(qtbot):
    secrets, settings = MemorySecretStore(), Settings()
    dialog = SettingsDialog(settings, secrets)
    qtbot.addWidget(dialog)
    dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("azure"))
    dialog.url_edit.setText("https://res.openai.azure.com")
    dialog.models_edit.setPlainText("gpt-4o\ngpt-4.1")
    dialog.key_edit.setText("secret")
    dialog.width_spin.setValue(500)
    dialog._on_save()
    result = dialog.result_settings()
    assert (result.provider, result.model, result.panel.width) == ("azure", "gpt-4o", 500)
    assert result.providers["azure"].base_url == "https://res.openai.azure.com"
    assert secrets.get("azure") == "secret"
    assert settings.provider == "demo"  # the original object is untouched until the app applies the result


def test_single_instance_forwards_to_first(qtbot):
    name = f"glanceai-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.acquire()
    with qtbot.waitSignal(first.message_received, timeout=5000) as blocker:
        assert not SingleInstance(name).acquire()
    assert blocker.args == ["show"]


# ---- end to end ------------------------------------------------------------------------------------------------------


@pytest.fixture
def glance(qtbot, monkeypatch):
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    settings = Settings()
    settings.panel.auto_hide = False
    app = GlanceApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.streamer.reset()
    app.pointer.shutdown()


def test_send_with_demo_model(glance, qtbot, make_capture):
    with qtbot.waitSignal(glance.streamer.finished, timeout=10000):
        glance.send("What is this?", [make_capture("region", app="Code.exe")])
    user, assistant = glance.panel.chat.messages()
    assert user.text == "What is this?" and "Offline demo" in assistant.text
    assert [turn.role for turn in glance.session.turns] == ["user", "assistant"]
    assert not glance.panel.composer._busy
    glance.new_chat()
    assert glance.panel.chat.messages() == [] and glance.session.turns == []


def test_send_without_api_key_keeps_message(glance, make_capture):
    glance.settings.provider, glance.settings.model = "openai", "gpt-4.1"
    capture = make_capture()
    glance.send("hello", [capture])
    assert glance.panel.chat.messages() == [] and glance.session.turns == []
    assert glance.panel.composer.input.toPlainText() == "hello" and glance.panel.composer.captures() == [capture]
    assert "needs an API key" in glance.panel.content.status.text()


def test_model_menu_lists_ready_providers(glance):
    combo = glance.panel.header.model
    labels = [combo.itemText(i) for i in range(combo.count())]
    assert "Offline demo" in labels and "qwen2.5vl · Ollama (local)" in labels
    assert not any("OpenAI" in label and "compatible" not in label for label in labels)
    glance._on_model_selected("ollama", "qwen2.5vl")
    assert (glance.settings.provider, glance.settings.model) == ("ollama", "qwen2.5vl")
    assert combo.currentText() == "qwen2.5vl · Ollama (local)"


def test_capture_attaches_and_opens_panel(glance, make_capture):
    glance.panel.collapse()
    capture = make_capture("element", app="Code.exe")
    glance.panel.begin_capture()
    glance._on_captured(capture)
    assert glance.panel.composer.captures() == [capture] and not glance.panel.is_collapsed
    assert glance.panel._capture_guard == 0
