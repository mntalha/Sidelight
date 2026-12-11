"""Colours, fonts and the application stylesheet: a light (default) and a dark palette."""

from __future__ import annotations

import sys
from dataclasses import dataclass

from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication

RGBA = tuple[int, int, int, int]
# The fonts of each system: Windows' own (Segoe UI, Cascadia Mono), the Mac's (San Francisco, SF Mono or Menlo) and
# what Linux desktops have (their UI font, DejaVu Sans Mono).
if sys.platform == "win32":
    MONO_CSS = "'Cascadia Mono', 'Cascadia Code', Consolas, 'Courier New', monospace"
    UI_FAMILIES: tuple[str, ...] = ("Segoe UI Variable Text", "Segoe UI", "Inter")
    MONO_FAMILIES: tuple[str, ...] = ("Cascadia Mono",)
elif sys.platform == "darwin":
    MONO_CSS = "'SF Mono', Menlo, Monaco, monospace"
    UI_FAMILIES = (".AppleSystemUIFont", "SF Pro Text", "SF Pro", "Helvetica Neue")
    MONO_FAMILIES = ("SF Mono", "Menlo", "Monaco")
else:
    MONO_CSS = "'DejaVu Sans Mono', 'Liberation Mono', 'Noto Sans Mono', monospace"
    UI_FAMILIES = ()  # the desktop's own UI font
    MONO_FAMILIES = ("DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono")
# The quit button looks like a window's close button under the mouse, in both themes (Windows' own colours).
QUIT_HOVER_BG, QUIT_PRESSED_BG, QUIT_HOVER_GLYPH = "#c42b1c", "#a52618", "#ffffff"


@dataclass(frozen=True)
class Palette:
    name: str
    panel_rgb: tuple[int, int, int]
    window_bg: str  # dialogs
    pane_bg: str  # tab pages
    text: str
    text_dim: str
    text_faint: str
    accent: str
    accent_hover: str
    on_accent: str  # icons/text drawn on the accent colour
    danger: str
    border: str
    surface: str  # inputs, menus, popups
    surface_hi: str  # push buttons
    subtle_bg: str  # quiet fills (model picker)
    hover: str
    pressed: str
    checked: str
    bubble: str  # the user's messages
    chip_bg: str
    composer_bg: str
    scroll: str
    scroll_hover: str
    code_bg: str
    code_header: str
    inline_code_bg: str
    inline_code: str
    selection: str
    pygments_style: str
    panel_border: RGBA
    handle_line: RGBA
    handle_hover: RGBA
    grip: RGBA
    grip_hover: RGBA


LIGHT = Palette(
    name="light",
    panel_rgb=(255, 255, 255),
    window_bg="#ffffff",
    pane_bg="#fbfbfc",
    text="#1f2328",
    text_dim="#57606a",
    text_faint="#8c959f",
    accent="#0f6cbd",
    accent_hover="#115ea3",
    on_accent="#ffffff",
    danger="#cf222e",
    border="#d8dee4",
    surface="#ffffff",
    surface_hi="#f6f8fa",
    subtle_bg="rgba(15, 23, 42, 10)",
    hover="rgba(15, 23, 42, 16)",
    pressed="rgba(15, 23, 42, 28)",
    checked="rgba(15, 108, 189, 40)",
    bubble="#f2f4f7",
    chip_bg="#f6f8fa",
    composer_bg="#ffffff",
    scroll="rgba(15, 23, 42, 55)",
    scroll_hover="rgba(15, 23, 42, 95)",
    code_bg="#f6f8fa",
    code_header="#eaeef2",
    inline_code_bg="#eff1f3",
    inline_code="#9a3412",
    selection="#cfe3ff",
    pygments_style="vs",
    panel_border=(15, 23, 42, 46),
    handle_line=(15, 23, 42, 24),
    handle_hover=(15, 23, 42, 12),
    grip=(15, 23, 42, 70),
    grip_hover=(15, 23, 42, 120),
)

DARK = Palette(
    name="dark",
    panel_rgb=(22, 23, 28),
    window_bg="#1b1c21",
    pane_bg="#1f2026",
    text="#e6e6eb",
    text_dim="#a3a3ad",
    text_faint="#70707b",
    accent="#5b9cff",
    accent_hover="#7aafff",
    on_accent="#0d0e12",
    danger="#ff7b7b",
    border="#34353d",
    surface="#24252b",
    surface_hi="#2c2d35",
    subtle_bg="rgba(255, 255, 255, 14)",
    hover="rgba(255, 255, 255, 20)",
    pressed="rgba(255, 255, 255, 36)",
    checked="rgba(91, 156, 255, 60)",
    bubble="rgba(255, 255, 255, 13)",
    chip_bg="rgba(255, 255, 255, 16)",
    composer_bg="rgba(255, 255, 255, 10)",
    scroll="rgba(255, 255, 255, 40)",
    scroll_hover="rgba(255, 255, 255, 72)",
    code_bg="#121317",
    code_header="#1b1c21",
    inline_code_bg="#2a2b33",
    inline_code="#e8c07d",
    selection="#2f4a7a",
    pygments_style="github-dark",
    panel_border=(255, 255, 255, 28),
    handle_line=(255, 255, 255, 20),
    handle_hover=(255, 255, 255, 16),
    grip=(255, 255, 255, 48),
    grip_hover=(255, 255, 255, 80),
)

THEMES = {"light": LIGHT, "dark": DARK}
THEME_CHOICES = {
    "light": "Light",
    "dark": "Dark",
    "system": "Match Windows" if sys.platform == "win32" else "Match macOS" if sys.platform == "darwin" else "Match the system",
}


class ActivePalette:
    """Proxy to the current palette, so ``PALETTE.text`` always reflects the active theme."""

    def __init__(self, palette: Palette) -> None:
        self._palette = palette

    def __getattr__(self, name: str):
        return getattr(self._palette, name)

    def get(self) -> Palette:
        return self._palette


PALETTE = ActivePalette(LIGHT)


def windows_prefers_light() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import winreg

        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except OSError:
        return True


def system_prefers_light() -> bool:
    """Whether the system's apps are light: Windows' setting, or (on a Mac and Linux) the appearance Qt reports."""
    if sys.platform == "win32":
        return windows_prefers_light()
    app = QGuiApplication.instance()
    if app is None or not hasattr(app.styleHints(), "colorScheme"):
        return True
    from PySide6.QtCore import Qt

    return app.styleHints().colorScheme() != Qt.ColorScheme.Dark


def resolve_theme(name: str) -> str:
    if name == "system":
        return "light" if system_prefers_light() else "dark"
    return name if name in THEMES else "light"


def set_theme(name: str) -> Palette:
    """Activate ``light``, ``dark`` or ``system``; returns the palette now in use."""
    PALETTE._palette = THEMES[resolve_theme(name)]
    return PALETTE.get()


def font_scale() -> float:
    """How much larger point sizes are made so text is as large as on Windows. Sizes here are Windows' (96 dpi,
    10 pt = 13 px); a Mac counts 72 points per inch (10 pt = 10 px), so there they're a third larger."""
    if sys.platform == "win32" or QGuiApplication.instance() is None:
        return 1.0
    screen = QGuiApplication.primaryScreen()
    dpi = screen.logicalDotsPerInch() if screen is not None else 96.0
    return min(1.5, max(1.0, 96.0 / dpi)) if dpi > 0 else 1.0


def pt(size: float) -> float:
    """A point size from Windows, for this system (see :func:`font_scale`)."""
    return size * font_scale()


def css_pt(size: float) -> str:
    """A point size for a stylesheet: "10.5pt" on Windows."""
    return f"{round(pt(size), 1):g}pt"


def system_font(windows_family: str = "Segoe UI") -> QFont:
    """The font Sidelight draws its own text with (no size set): ``windows_family`` on Windows, elsewhere the
    system's UI font."""
    if sys.platform == "win32":
        return QFont(windows_family)
    families = set(QFontDatabase.families())
    family = next((f for f in UI_FAMILIES if f in families), "")
    return QFont(family) if family else QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)


def ui_font(point_size: float = 10.0) -> QFont:
    if sys.platform == "win32":
        families = set(QFontDatabase.families())
        family = next((f for f in UI_FAMILIES if f in families), "")
        font = QFont(family) if family else QFont()
    else:
        font = system_font()
    font.setPointSizeF(pt(point_size))
    return font


def mono_font(point_size: float | None = None) -> QFont:
    """The monospaced font for code on this system (Cascadia Mono on Windows)."""
    if sys.platform == "win32":
        font = QFont("Cascadia Mono")
    else:
        families = set(QFontDatabase.families())
        family = next((f for f in MONO_FAMILIES if f in families), "")
        font = QFont(family) if family else QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setStyleHint(QFont.StyleHint.Monospace)
    if point_size is not None:
        font.setPointSizeF(pt(point_size))
    return font


def stylesheet(p: Palette | None = None, *, combo_arrow: str | None = None) -> str:
    p = p or PALETTE.get()
    arrow = (
        "QComboBox::drop-down { border: none; width: 18px; }\n"
        f"QComboBox::down-arrow {{ image: url({combo_arrow}); width: 10px; height: 10px; }}\n"
        if combo_arrow
        else ""
    )
    return arrow + f"""
QToolTip {{ color: {p.text}; background-color: {p.surface}; border: 1px solid {p.border}; padding: 4px 6px; }}
QLabel {{ background: transparent; color: {p.text}; }}
QLabel#Dim {{ color: {p.text_dim}; }}
QLabel#Faint {{ color: {p.text_faint}; }}
QLabel#Author {{ font-weight: 600; }}
QLabel#Title {{ font-weight: 600; font-size: {css_pt(10.5)}; }}
QLabel#ErrorText {{ color: {p.danger}; }}
QLabel#Status {{ color: {p.text_dim}; padding: 2px 6px; }}
QLabel#EmptyTitle {{ font-size: {css_pt(13)}; font-weight: 600; }}
QLabel#Thumb {{ border: 1px solid {p.border}; border-radius: 6px; }}
QToolButton {{ background: transparent; border: none; border-radius: 6px; padding: 4px; color: {p.text}; }}
QToolButton:hover {{ background-color: {p.hover}; }}
QToolButton:pressed {{ background-color: {p.pressed}; }}
QToolButton:checked {{ background-color: {p.checked}; }}
QToolButton#SendButton {{ background-color: {p.accent}; border-radius: 8px; padding: 5px; }}
QToolButton#SendButton:hover {{ background-color: {p.accent_hover}; }}
QToolButton#SendButton[busy="true"] {{ background-color: {p.surface_hi}; border: 1px solid {p.border}; }}
QToolButton#ChipClose {{ padding: 1px; border-radius: 4px; }}
QToolButton#QuitButton:hover {{ background-color: {QUIT_HOVER_BG}; }}
QToolButton#QuitButton:pressed {{ background-color: {QUIT_PRESSED_BG}; }}
QComboBox#ModelCombo {{ background-color: {p.subtle_bg}; border: 1px solid transparent;
    border-radius: 6px; padding: 3px 8px; color: {p.text}; }}
QComboBox#ModelCombo:hover {{ border-color: {p.border}; }}
QComboBox QAbstractItemView {{ background-color: {p.surface}; border: 1px solid {p.border}; color: {p.text};
    selection-background-color: {p.selection}; selection-color: {p.text}; outline: 0; padding: 4px; }}
QScrollArea {{ background: transparent; border: none; }}
QWidget#ChatContainer, QWidget#ChipStrip {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background-color: {p.scroll}; border-radius: 4px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background-color: {p.scroll_hover}; }}
QScrollBar:horizontal {{ background: transparent; height: 6px; margin: 0; }}
QScrollBar::handle:horizontal {{ background-color: {p.scroll}; border-radius: 3px; min-width: 32px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QFrame#Composer {{ background-color: {p.composer_bg}; border: 1px solid {p.border}; border-radius: 12px; }}
QFrame#Composer[focused="true"] {{ border-color: {p.accent}; }}
QTextEdit#Input {{ background: transparent; border: none; color: {p.text};
    selection-background-color: {p.selection}; selection-color: {p.text}; }}
QFrame#UserMessage {{ background-color: {p.bubble}; border-radius: 10px; }}
QFrame#AssistantMessage {{ background: transparent; }}
QFrame#Chip {{ background-color: {p.chip_bg}; border: 1px solid {p.border}; border-radius: 8px; }}
QFrame#SnipBar {{ background-color: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; }}
QFrame#AskCard {{ background-color: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; }}
QFrame#QuestionCard {{ background-color: {p.surface}; border: 1px solid {p.accent}; border-radius: 10px; }}
QFrame#SnipSeparator {{ background-color: {p.border}; }}
QToolButton#AskButton {{ padding: 4px 8px; color: {p.text_dim}; }}
QToolButton#AskButton:checked {{ color: {p.accent}; background-color: {p.checked}; }}
QMenu {{ background-color: {p.surface}; border: 1px solid {p.border}; padding: 4px; color: {p.text}; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: {p.selection}; color: {p.text}; }}
QMenu::separator {{ height: 1px; background: {p.border}; margin: 4px 6px; }}
QDialog {{ background-color: {p.window_bg}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QKeySequenceEdit, QComboBox {{
    background-color: {p.surface}; border: 1px solid {p.border}; border-radius: 6px; padding: 4px 6px;
    color: {p.text}; selection-background-color: {p.selection}; selection-color: {p.text}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{ border-color: {p.accent}; }}
QPushButton {{ background-color: {p.surface_hi}; border: 1px solid {p.border}; border-radius: 6px;
    padding: 5px 14px; color: {p.text}; }}
QPushButton:hover {{ background-color: {p.hover}; }}
QPushButton:default {{ background-color: {p.accent}; border-color: {p.accent}; color: {p.on_accent}; font-weight: 600; }}
QTabWidget::pane {{ border: 1px solid {p.border}; border-radius: 8px; top: -1px; background-color: {p.pane_bg}; }}
QTabBar::tab {{ background: transparent; color: {p.text_dim}; padding: 7px 14px; border: none; }}
QTabBar::tab:selected {{ color: {p.text}; border-bottom: 2px solid {p.accent}; }}
QCheckBox {{ color: {p.text}; spacing: 8px; }}
QSlider::groove:horizontal {{ height: 4px; background: {p.border}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {p.accent}; width: 14px; margin: -5px 0; border-radius: 7px; }}
"""


def document_css(p: Palette | None = None) -> str:
    """Default stylesheet for rendered Markdown (Qt rich-text CSS subset)."""
    p = p or PALETTE.get()
    return f"""
p {{ margin-top: 0px; margin-bottom: 8px; }}
ul {{ margin-top: 0px; margin-bottom: 8px; }}
ol {{ margin-top: 0px; margin-bottom: 8px; }}
li {{ margin-bottom: 3px; }}
code {{ background-color: {p.inline_code_bg}; color: {p.inline_code}; font-family: {MONO_CSS}; }}
a {{ color: {p.accent}; text-decoration: none; }}
h1 {{ font-size: {css_pt(15)}; margin-top: 6px; margin-bottom: 6px; }}
h2 {{ font-size: {css_pt(13.5)}; margin-top: 6px; margin-bottom: 6px; }}
h3 {{ font-size: {css_pt(12)}; margin-top: 4px; margin-bottom: 4px; }}
h4 {{ font-size: {css_pt(10.5)}; margin-top: 4px; margin-bottom: 4px; }}
blockquote {{ color: {p.text_dim}; margin-left: 12px; }}
th {{ background-color: {p.surface_hi}; font-weight: 600; }}
"""
