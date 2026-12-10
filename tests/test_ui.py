import uuid

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QEnterEvent, QGuiApplication, QIcon, QImage, QPainterPath

from sidelight.app import SidelightApp
from sidelight.capture.models import ScreenCapture
from sidelight.capture.overlay import (
    OverlayResult,
    RegionSelector,
    SelectionOverlay,
    WindowSnap,
    mask_outside,
)
from sidelight.capture.screens import ScreenGeom
from sidelight.chat.streamer import ChatStreamer
from sidelight.config import CaptureSettings, MemorySecretStore, PanelSettings, ProviderSettings, Settings
from sidelight.geometry import Rect
from sidelight.llm.base import ChatProvider
from sidelight.llm.demo import DemoProvider
from sidelight.llm.types import Message, ProviderError
from sidelight.platform.win32 import WindowInfo
from sidelight.single_instance import SingleInstance
from sidelight.ui.chat_view import CaptureThumb, ChatView, MarkdownView, MessageWidget
from sidelight.ui.composer import Composer
from sidelight.ui.panel import SidelightPanel
from sidelight.ui.settings_dialog import SettingsDialog
from sidelight.ui.theme import stylesheet

# ---- panel ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def panel(qtbot):
    widget = SidelightPanel(PanelSettings(width=420, peek=20, margin=10, auto_hide_delay_ms=300))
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


# ---- screenshot bar & overlays --------------------------------------------------------------------------------------


def _geom() -> ScreenGeom:
    screen = QGuiApplication.primaryScreen()
    g = screen.geometry()
    return ScreenGeom(screen, QRect(g), Rect(g.x(), g.y(), g.width(), g.height()), 1.0)


def _filled(geom: ScreenGeom, color: str = "white") -> QImage:
    image = QImage(geom.physical.w, geom.physical.h, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return image


def _overlay(qtbot, mode: str = "rect", snaps=()):
    geom = _geom()
    overlay = SelectionOverlay(geom, _filled(geom), list(snaps), mode)
    qtbot.addWidget(overlay)
    overlay.show()
    return overlay, geom


def _triangle() -> QPainterPath:
    path = QPainterPath(QPointF(0, 0))
    path.lineTo(200, 0)
    path.lineTo(100, 200)
    path.closeSubpath()
    return path


def test_rect_mode_drag_selects_region(qtbot):
    overlay, geom = _overlay(qtbot)
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
        qtbot.mouseMove(overlay, QPoint(300, 250))
        qtbot.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(300, 250))
    result = blocker.args[0]
    assert result.kind == "region" and not result.invert_send
    assert result.physical == Rect(geom.physical.x + 100, geom.physical.y + 100, 201, 151)


def test_rect_mode_ignores_clicks_and_shift_inverts_ask(qtbot):
    overlay, _geom_ = _overlay(qtbot)
    with qtbot.assertNotEmitted(overlay.finished):
        qtbot.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
        qtbot.mouseMove(overlay, QPoint(60, 60))
        qtbot.mouseRelease(overlay, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, QPoint(60, 60))
    assert blocker.args[0].invert_send


def test_window_mode_click_snaps_to_window(qtbot):
    geom = _geom()
    window = WindowInfo(hwnd=1, rect=Rect(50, 50, 200, 100), title="Editor", class_name="X", pid=1234)
    snap = WindowSnap(QRectF(50, 50, 200, 100), Rect(geom.physical.x + 50, geom.physical.y + 50, 200, 100), window)
    overlay, _geom_ = _overlay(qtbot, "window", [snap])
    with qtbot.assertNotEmitted(overlay.finished):
        qtbot.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(400, 400))  # no window there
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 80))
    assert blocker.args[0] == OverlayResult("window", snap.physical, window)


def test_freeform_mode_traces_a_shape(qtbot):
    overlay, geom = _overlay(qtbot, "freeform")
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
        qtbot.mouseMove(overlay, QPoint(300, 100))
        qtbot.mouseMove(overlay, QPoint(200, 300))
        qtbot.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(200, 300))
    result = blocker.args[0]
    assert result.kind == "freeform" and result.path is not None
    assert result.physical == Rect(geom.physical.x + 100, geom.physical.y + 100, 200, 200)
    assert result.path.contains(QPointF(100, 50)) and not result.path.contains(QPointF(5, 190))


def test_overlay_keyboard_shortcuts(qtbot):
    overlay, geom = _overlay(qtbot)
    with qtbot.waitSignal(overlay.mode_requested) as blocker:
        qtbot.keyClick(overlay, Qt.Key.Key_F)
    assert blocker.args == ["freeform"]
    with qtbot.waitSignal(overlay.finished) as blocker:
        qtbot.keyClick(overlay, Qt.Key.Key_Return)
    assert blocker.args[0].kind == "screen" and blocker.args[0].physical == geom.physical
    second, _geom_ = _overlay(qtbot)
    with qtbot.waitSignal(second.finished) as blocker:
        qtbot.keyClick(second, Qt.Key.Key_Escape)
    assert blocker.args == [None]


def test_mask_outside_keeps_only_the_traced_area(qapp):
    image = QImage(200, 200, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    masked = mask_outside(image, _triangle())
    assert masked.pixelColor(100, 50) == QColor("blue") and masked.pixelColor(5, 190) == QColor("white")


@pytest.fixture
def selector(qtbot, monkeypatch):
    monkeypatch.setattr("sidelight.platform.desktop.top_level_windows", lambda exclude_pid=None: [])
    monkeypatch.setattr("sidelight.capture.overlay.grab_screen", lambda geom: _filled(geom))
    settings = CaptureSettings(max_image_side=100, snip_mode="freeform", auto_send=True)
    region = RegionSelector(lambda: settings)
    yield region
    region.cancel()


def test_screenshot_bar_controls_the_session(selector, qtbot):
    selector.start()
    bar = selector.bar
    assert selector.active and bar is not None and selector.mode == "freeform"
    assert bar.mode_buttons["freeform"].isChecked() and bar.ask_button.isChecked()
    with qtbot.waitSignal(selector.preferences_changed) as blocker:
        bar.mode_buttons["window"].click()
    assert blocker.args == ["window", True] and all(o.mode == "window" for o in selector.overlays)
    with qtbot.waitSignal(selector.preferences_changed) as blocker:
        bar.ask_button.click()
    assert blocker.args == ["window", False]
    with qtbot.waitSignal(selector.captured) as blocker:
        bar.screen_button.click()
    capture, send_now = blocker.args
    assert capture.kind == "screen" and send_now is False and not selector.active


def test_screenshot_bar_close_cancels(selector, qtbot):
    selector.start()
    with qtbot.waitSignal(selector.cancelled):
        selector.bar.close_button.click()
    assert not selector.active


def test_region_selector_masks_freeform_and_respects_shift(qtbot):
    geom = _geom()
    selector = RegionSelector(lambda: CaptureSettings(max_image_side=4000))
    overlay = SelectionOverlay(geom, _filled(geom), [])
    selector._overlays = [overlay]
    selector._shots[id(overlay)] = (geom, _filled(geom, "blue"))
    result = OverlayResult(
        "freeform", Rect(geom.physical.x + 10, geom.physical.y + 10, 200, 200), path=_triangle(), invert_send=True
    )
    with qtbot.waitSignal(selector.captured) as blocker:
        selector._on_finished(overlay, result)
    capture, send_now = blocker.args
    image = QImage.fromData(capture.image_png, "PNG")
    assert (capture.kind, capture.width, capture.height, send_now) == ("freeform", 200, 200, False)
    assert image.pixelColor(100, 50) == QColor("blue") and image.pixelColor(5, 190) == QColor("white")
    assert not selector.active


def test_single_capture_is_previewed_large(qtbot, make_capture, make_png):
    message = MessageWidget("user", "You", [make_capture()])
    qtbot.addWidget(message)
    (thumb,) = message.findChildren(CaptureThumb)
    assert (thumb.width(), thumb.height()) == (64, 40)  # small captures are not upscaled
    big = ScreenCapture(make_png(1000, 500), 1000, 500, "region")
    large = CaptureThumb(big, QSize(340, 200), fit=True)
    qtbot.addWidget(large)
    assert (large.width(), large.height()) == (340, 170)


def test_header_camera_starts_a_screenshot_and_the_handle_only_toggles(panel, qtbot):
    with qtbot.waitSignal(panel.region_requested):
        panel.header.snip.click()
    with qtbot.assertNotEmitted(panel.region_requested), qtbot.waitSignal(panel.handle.clicked):
        qtbot.mouseClick(panel.handle, Qt.MouseButton.LeftButton, pos=QPoint(10, 58))  # where its camera used to be
    assert not hasattr(panel.composer, "region_button")  # one screenshot button: the one in the header


def test_the_x_at_the_far_right_asks_to_quit_and_turns_white_on_red_under_the_mouse(panel, qtbot, monkeypatch):
    header, button = panel.header, panel.header.quit
    layout = header.layout()
    assert layout.itemAt(layout.count() - 1).widget() is button  # where a window's close button is
    assert button.toolTip() == button.accessibleName() == "Quit Sidelight"
    with qtbot.waitSignal(panel.quit_requested):
        button.click()
    icons = []
    monkeypatch.setattr("sidelight.ui.panel.glyph_icon", lambda name, color, size: icons.append((name, color)) or QIcon())
    QGuiApplication.sendEvent(button, QEnterEvent(QPointF(4, 4), QPointF(4, 4), QPointF(4, 4)))
    assert icons == [("close", "#ffffff")]
    assert "QToolButton#QuitButton:hover { background-color: #c42b1c; }" in stylesheet()
    QGuiApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
    assert button.property("sidelightGlyph") == "close|text_dim|16"  # back to the panel's grey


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
    name = f"sidelight-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.acquire()
    with qtbot.waitSignal(first.message_received, timeout=5000) as blocker:
        assert not SingleInstance(name).acquire()
    assert blocker.args == ["show"]


# ---- end to end ------------------------------------------------------------------------------------------------------


@pytest.fixture
def sidelight(qtbot, monkeypatch):
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    settings = Settings()
    settings.panel.auto_hide = False
    app = SidelightApp(settings, MemorySecretStore(), enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.streamer.reset()
    app.pointer.shutdown()


def test_send_with_demo_model(sidelight, qtbot, make_capture):
    with qtbot.waitSignal(sidelight.streamer.finished, timeout=10000):
        sidelight.send("What is this?", [make_capture("region", app="Code.exe")])
    user, assistant = sidelight.panel.chat.messages()
    assert user.text == "What is this?" and "Offline demo" in assistant.text
    assert [turn.role for turn in sidelight.session.turns] == ["user", "assistant"]
    assert not sidelight.panel.composer._busy
    sidelight.new_chat()
    assert sidelight.panel.chat.messages() == [] and sidelight.session.turns == []


def test_send_without_api_key_keeps_message(sidelight, make_capture):
    sidelight.settings.provider, sidelight.settings.model = "openai", "gpt-4.1"
    capture = make_capture()
    sidelight.send("hello", [capture])
    assert sidelight.panel.chat.messages() == [] and sidelight.session.turns == []
    assert sidelight.panel.composer.input.toPlainText() == "hello" and sidelight.panel.composer.captures() == [capture]
    assert "needs an API key" in sidelight.panel.content.status.text()


def test_names_from_endpoints_and_devices_are_never_markup_in_tooltips(sidelight):
    trap = "<img src=//attacker.example/x>"  # rich text would fetch it, and Windows would send the sign-in hash
    sidelight.panel.set_models([("ollama", trap, "x")], ("ollama", trap), {"ollama": "Ollama (local)"})
    tip = sidelight.panel.header.model.itemData(0, Qt.ItemDataRole.ToolTipRole)
    assert "&lt;img src=//attacker.example/x&gt;" in tip and "<img" not in tip
    sidelight.panel.composer.set_microphone(trap)
    for button in (sidelight.panel.composer.mic_button, sidelight.panel.composer.mic_menu_button):
        assert "&lt;img" in button.toolTip() and "<img" not in button.toolTip()


def test_model_menu_lists_ready_providers(sidelight):
    combo = sidelight.panel.header.model
    labels = [combo.itemText(i) for i in range(combo.count())]
    assert "Offline demo" in labels and not any("Ollama" in label for label in labels)  # nothing fetched yet
    assert not any("OpenAI" in label and "compatible" not in label for label in labels)
    sidelight.settings.providers["ollama"].models = ["qwen2.5vl"]  # what "Fetch models" stores for installed models
    sidelight.refresh_models()
    labels = [combo.itemText(i) for i in range(combo.count())]
    assert "OLLAMA (LOCAL)" in labels and "qwen2.5vl · Ollama (local)" in labels
    sidelight._on_model_selected("ollama", "qwen2.5vl")
    assert (sidelight.settings.provider, sidelight.settings.model) == ("ollama", "qwen2.5vl")
    assert combo.currentText() == "qwen2.5vl · Ollama (local)"


def test_the_x_quits_sidelight_like_the_tray_menu(sidelight, monkeypatch):
    quits, stops = [], []
    monkeypatch.setattr("sidelight.app.QApplication.quit", lambda: quits.append(True))
    monkeypatch.setattr(sidelight.hotkeys, "stop", lambda: stops.append(True))
    sidelight.panel.header.quit.click()
    assert quits == [True] and stops == [True]  # the hotkeys are let go, then the app ends


def test_capture_without_ask_instantly_is_attached(sidelight, make_capture):
    sidelight.panel.collapse()
    capture = make_capture("element", app="Code.exe")
    sidelight.panel.begin_capture()
    sidelight._on_region_captured(capture, False)
    assert sidelight.panel.composer.captures() == [capture] and not sidelight.panel.is_collapsed
    assert sidelight.panel._capture_guard == 0 and sidelight.session.turns == []


def test_capture_with_ask_instantly_goes_to_the_agent(sidelight, qtbot, make_capture):
    sidelight.panel.composer.input.setPlainText("what is this error?")
    capture = make_capture("region")
    sidelight.panel.begin_capture()
    with qtbot.waitSignal(sidelight.streamer.finished, timeout=10000):
        sidelight._on_region_captured(capture, True)
    user, assistant = sidelight.panel.chat.messages()
    turn = sidelight.session.turns[0]
    assert turn.captures == [capture] and turn.text == "what is this error?"
    assert sidelight.panel.composer.captures() == [] and "Offline demo" in assistant.text


def test_point_capture_follows_the_ask_setting(sidelight, make_capture):
    sidelight.settings.capture.auto_send = False
    sidelight.panel.begin_capture()
    sidelight._on_point_captured(make_capture("element"))
    assert len(sidelight.panel.composer.captures()) == 1 and sidelight.session.turns == []


def test_screenshot_preferences_are_remembered(sidelight):
    sidelight._on_snip_preferences("window", False)
    assert (sidelight.settings.capture.snip_mode, sidelight.settings.capture.auto_send) == ("window", False)


def test_settings_dialog_saves_ask_instantly(qtbot):
    dialog = SettingsDialog(Settings(), MemorySecretStore())
    qtbot.addWidget(dialog)
    assert not dialog.auto_send_check.isChecked()  # screenshots are attached, not sent, by default
    dialog.auto_send_check.setChecked(True)
    dialog._on_save()
    assert dialog.result_settings().capture.auto_send is True


def test_screenshots_are_attached_not_sent_by_default(qtbot, monkeypatch):
    monkeypatch.setattr("sidelight.platform.desktop.top_level_windows", lambda exclude_pid=None: [])
    monkeypatch.setattr("sidelight.capture.overlay.grab_screen", lambda geom: _filled(geom))
    assert CaptureSettings().auto_send is False
    selector = RegionSelector(lambda: CaptureSettings())
    selector.start()
    assert not selector.bar.ask_button.isChecked()
    with qtbot.waitSignal(selector.captured) as blocker:
        selector.bar.screen_button.click()
    assert blocker.args[1] is False


def test_attached_capture_waits_for_the_user(sidelight, make_capture):
    sidelight.panel.begin_capture()
    sidelight._on_region_captured(make_capture("region"), sidelight.settings.capture.auto_send)
    sidelight.panel.begin_capture()
    sidelight._on_region_captured(make_capture("freeform"), sidelight.settings.capture.auto_send)
    assert len(sidelight.panel.composer.captures()) == 2 and sidelight.session.turns == []
    assert "Screenshot added" in sidelight.panel.content.status.text()
    assert not sidelight.streamer.busy


def test_composer_accepts_dropped_image_files(qtbot, tmp_path):
    from PySide6.QtCore import QUrl

    composer = Composer()
    qtbot.addWidget(composer)
    path = tmp_path / "error.png"
    image = QImage(40, 30, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    image.save(str(path))
    (tmp_path / "notes.txt").write_text("not an image", encoding="utf-8")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)), QUrl.fromLocalFile(str(tmp_path / "notes.txt"))])
    assert composer.input.canInsertFromMimeData(mime)
    composer.input.insertFromMimeData(mime)
    (capture,) = composer.captures()
    assert (capture.kind, capture.short_label, capture.width, capture.height) == ("file", "error.png", 40, 30)
    assert 'File name: "error.png"' in capture.context_text(1)
