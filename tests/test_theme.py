import sys

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap

from sidelight.config import MemorySecretStore, PanelSettings, Settings
from sidelight.platform.hotkeys import from_key_sequence, hotkey_label, shortcut_label, to_key_sequence
from sidelight.ui import tray as tray_module
from sidelight.ui.chat_view import MessageWidget
from sidelight.ui.fluent_icons import FLUENT_ICONS
from sidelight.ui.icons import FLUENT_ONLY, GLYPHS, draw_fluent, glyph_pixmap, menu_bar_icon
from sidelight.ui.markdown_render import render_markdown
from sidelight.ui.panel import SidelightPanel
from sidelight.ui.settings_dialog import SettingsDialog
from sidelight.ui.theme import (
    DARK,
    LIGHT,
    PALETTE,
    THEME_CHOICES,
    THEMES,
    css_pt,
    document_css,
    mono_font,
    resolve_theme,
    set_theme,
    stylesheet,
    ui_font,
)


@pytest.fixture(autouse=True)
def _light_theme_after():
    yield
    set_theme("light")


def test_light_is_the_default():
    assert Settings().panel.theme == "light"
    assert PALETTE.get() is LIGHT and PALETTE.panel_rgb == (255, 255, 255)


def test_set_and_resolve_theme():
    assert set_theme("dark") is DARK and PALETTE.text == DARK.text and PALETTE.name == "dark"
    assert DARK.window_bg in stylesheet() and DARK.inline_code in document_css()
    assert set_theme("unknown") is LIGHT
    assert resolve_theme("system") in THEMES
    assert all(isinstance(p.panel_border, tuple) for p in THEMES.values())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows' own setting is read from the registry")
def test_match_the_system_follows_the_appearance_qt_reports(qapp, monkeypatch):
    hints = qapp.styleHints()
    monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Dark)
    assert resolve_theme("system") == "dark"
    monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Light)
    assert resolve_theme("system") == "light"
    assert THEME_CHOICES["system"] == ("Match macOS" if sys.platform == "darwin" else "Match the system")


def test_code_highlighting_follows_theme():
    set_theme("light")
    light = render_markdown("```python\nimport os\n```").html
    set_theme("dark")
    dark = render_markdown("```python\nimport os\n```").html
    assert LIGHT.code_bg in light and DARK.code_bg in dark and light != dark


def test_panel_apply_theme_retints_icons_and_rerenders(qtbot):
    panel = SidelightPanel(PanelSettings())
    qtbot.addWidget(panel)
    message = MessageWidget("assistant", "Model")
    message.set_markdown("Hello `code`", done=True)
    panel.chat.add_message(message)
    settings_button = panel.header.settings
    before = settings_button.icon().cacheKey()
    assert settings_button.property("sidelightGlyph") == "settings|text_dim|16"
    set_theme("dark")
    panel.apply_theme()
    assert settings_button.icon().cacheKey() != before
    assert DARK.text in message.body.styleSheet()
    assert DARK.inline_code.lower() in message.body.toHtml().lower()
    panel.header.pin.setChecked(True)
    assert panel.header.pin.property("sidelightGlyph") == "unpin|text|16"


def test_settings_dialog_saves_theme(qtbot):
    dialog = SettingsDialog(Settings(), MemorySecretStore())
    qtbot.addWidget(dialog)
    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData("dark"))
    dialog._on_save()
    assert dialog.result_settings().panel.theme == "dark"


def _shows_something(pixmap: QPixmap) -> bool:
    image = pixmap.toImage()
    return any(image.pixelColor(x, y).alpha() > 0 for x in range(image.width()) for y in range(image.height()))


def test_every_icon_has_a_fluent_drawing_that_shows(qapp):
    """Where the Segoe icon fonts aren't (a Mac, Linux), every icon is drawn from Fluent UI System Icons."""
    names = set(GLYPHS) | set(FLUENT_ONLY)
    assert names <= set(FLUENT_ICONS), f"no Fluent icon for {sorted(names - set(FLUENT_ICONS))}"
    for name in sorted(names):
        pixmap = QPixmap(32, 32)
        pixmap.setDevicePixelRatio(2.0)
        pixmap.fill(Qt.GlobalColor.transparent)
        assert draw_fluent(pixmap, name, "#57606a", 16), name
        assert _shows_something(pixmap), name
        assert _shows_something(glyph_pixmap(name, "#57606a", 16)), name  # whichever this system draws
    assert not draw_fluent(QPixmap(8, 8), "no such icon", "#000000", 4)


def test_icons_take_the_colour_of_their_role(qapp):
    image = glyph_pixmap("stop", "#cf222e", 16).toImage()
    colours = {image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())
               if image.pixelColor(x, y).alpha() == 255}
    assert colours == {"#cf222e"}


def test_hotkeys_show_as_mac_menus_show_keys():
    assert hotkey_label("Ctrl+Alt+R", mac=True) == "⌃⌥R"
    assert hotkey_label("Ctrl+Alt+Space", mac=True) == "⌃⌥Space"
    assert hotkey_label("Shift+Win+Esc", mac=True) == "⇧⌘⎋"
    assert hotkey_label("Alt+Ctrl+Shift+F5", mac=True) == "⌃⌥⇧F5"  # Apple's order, whatever the order written
    assert hotkey_label("Ctrl+Alt+R", mac=False) == "Ctrl+Alt+R"
    assert shortcut_label("Ctrl+H", mac=True) == "⌘H" and shortcut_label("Ctrl+,", mac=True) == "⌘,"
    assert shortcut_label("Shift+Enter", mac=True) == "⇧↩" and shortcut_label("Ctrl++", mac=True) == "⌘+"
    assert shortcut_label("Ctrl+H", mac=False) == "Ctrl+H"


def test_a_mac_shortcut_editor_shows_the_control_key_qt_calls_meta():
    assert to_key_sequence("Ctrl+Alt+R", mac=True) == "Meta+Alt+R"  # Qt: Meta is ⌃ and Ctrl is ⌘ on a Mac
    assert from_key_sequence("Meta+Alt+R", mac=True) == "Ctrl+Alt+R"
    assert from_key_sequence("Ctrl+Shift+K", mac=True) == "Meta+Shift+K"  # ⌘⇧K: the Command key
    assert to_key_sequence("Ctrl+Alt+R", mac=False) == "Ctrl+Alt+R" == from_key_sequence("Ctrl+Alt+R", mac=False)


def test_fonts_are_this_systems(qapp):
    if sys.platform == "win32":
        assert css_pt(10.5) == "10.5pt" and css_pt(13) == "13pt"  # Windows: as they always were
        assert mono_font().family() == "Cascadia Mono"
    assert ui_font(10).pointSizeF() >= 10
    assert mono_font(9).styleHint() == mono_font().StyleHint.Monospace


def test_the_menu_bar_icon_is_a_template_and_a_click_there_opens_the_menu(qapp, monkeypatch):
    icon = menu_bar_icon()
    assert icon.isMask() and not icon.pixmap(18, 18).isNull()
    tray = tray_module.Tray(icon)
    toggles = []
    tray.toggle_requested.connect(lambda: toggles.append(True))
    monkeypatch.setattr(tray_module, "CLICK_OPENS_MENU", True)  # a Mac
    tray._on_activated(tray_module.QSystemTrayIcon.ActivationReason.Trigger)
    assert toggles == []
    monkeypatch.setattr(tray_module, "CLICK_OPENS_MENU", False)  # Windows
    tray._on_activated(tray_module.QSystemTrayIcon.ActivationReason.Trigger)
    assert toggles == [True]
