import pytest

from glanceai.config import MemorySecretStore, PanelSettings, Settings
from glanceai.ui.chat_view import MessageWidget
from glanceai.ui.markdown_render import render_markdown
from glanceai.ui.panel import GlancePanel
from glanceai.ui.settings_dialog import SettingsDialog
from glanceai.ui.theme import DARK, LIGHT, PALETTE, THEMES, document_css, resolve_theme, set_theme, stylesheet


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


def test_code_highlighting_follows_theme():
    set_theme("light")
    light = render_markdown("```python\nimport os\n```").html
    set_theme("dark")
    dark = render_markdown("```python\nimport os\n```").html
    assert LIGHT.code_bg in light and DARK.code_bg in dark and light != dark


def test_panel_apply_theme_retints_icons_and_rerenders(qtbot):
    panel = GlancePanel(PanelSettings())
    qtbot.addWidget(panel)
    message = MessageWidget("assistant", "Model")
    message.set_markdown("Hello `code`", done=True)
    panel.chat.add_message(message)
    settings_button = panel.header.settings
    before = settings_button.icon().cacheKey()
    assert settings_button.property("glanceGlyph") == "settings|text_dim|16"
    set_theme("dark")
    panel.apply_theme()
    assert settings_button.icon().cacheKey() != before
    assert DARK.text in message.body.styleSheet()
    assert DARK.inline_code.lower() in message.body.toHtml().lower()
    panel.header.pin.setChecked(True)
    assert panel.header.pin.property("glanceGlyph") == "unpin|text|16"


def test_settings_dialog_saves_theme(qtbot):
    dialog = SettingsDialog(Settings(), MemorySecretStore())
    qtbot.addWidget(dialog)
    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData("dark"))
    dialog._on_save()
    assert dialog.result_settings().panel.theme == "dark"
