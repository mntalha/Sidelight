"""UI Automation: find out *what* is under the mouse pointer, read web pages and fill in form fields.

Given a screen point, returns the exact element there (the "leaf"), a meaningful surrounding container to
screenshot (the "target"), the line of text under the pointer and the visible text of the target. It also reads the
full text of a browser tab and finds/fills editable fields. All COM work happens on one dedicated
multithreaded-apartment thread so the GUI never blocks on slow UIA providers.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sys
import time
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, TypeVar

from sidelight.actions.steps import control_score
from sidelight.geometry import Rect
from sidelight.platform import win32
from sidelight.platform.apps import is_browser

log = logging.getLogger(__name__)
T = TypeVar("T")

CONTROL_TYPES = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit",
    50005: "Hyperlink", 50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu", 50010: "MenuBar",
    50011: "MenuItem", 50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider",
    50016: "Spinner", 50017: "StatusBar", 50018: "Tab", 50019: "TabItem", 50020: "Text", 50021: "ToolBar",
    50022: "ToolTip", 50023: "Tree", 50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb",
    50028: "DataGrid", 50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window",
    50033: "Pane", 50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar",
    50038: "Separator", 50039: "SemanticZoom", 50040: "AppBar",
}
UIA_VALUE_PATTERN = 10002
UIA_TEXT_PATTERN = 10014
UIA_CONTROL_TYPE_PROPERTY = 30003
UIA_NAME_PROPERTY = 30005
UIA_IS_OFFSCREEN_PROPERTY = 30022
UIA_VALUE_PROPERTY = 30045
TEXT_UNIT_LINE = 3
TEXT_UNIT_PARAGRAPH = 4
ENDPOINT_START, ENDPOINT_END = 0, 1
CHROMIUM_HOSTS = {"Chrome_RenderWidgetHostHWND"}
LEAF_TEXT_TYPES = {"Text", "Hyperlink", "Button", "ListItem", "MenuItem", "TreeItem", "DataItem", "TabItem"}
NOISE_SUBTREES = {"TitleBar", "ScrollBar", "Thumb"}  # window chrome adds "Minimize/Close/Line down" noise
MAX_WALK_NODES = 1500
MAX_SCAN_LINES = 400
LINE_SCAN_BUDGET_S = 0.6
UIA_IS_PASSWORD_PROPERTY = 30019
UIA_ARIA_PROPERTIES_PROPERTY = 30102
TREE_SCOPE_DESCENDANTS = 4
DOCUMENT, EDIT, COMBO_BOX, SPINNER = 50030, 50004, 50003, 50016
CUSTOM, GROUP, TAB_ITEM = 50025, 50026, 50019
# Custom and Group: text boxes web pages build from a "contenteditable" element.
EDITABLE_TYPES = {EDIT, DOCUMENT, COMBO_BOX, SPINNER, CUSTOM, GROUP}
FIELD_TYPES = (EDIT, COMBO_BOX, SPINNER)  # inputs for a short value (number boxes are spinners)
# Pointing at one of these means "this control", never "the text box next to it".
NOT_TEXT_INPUTS = {50001, 50002, 50013, 50015}  # calendar, check box, radio button, slider
SELECTION_ITEMS = {50007, 50024, 50029}  # list, tree and grid items
PAGE_WARMUP_S = 3.0  # Chromium builds its accessibility tree on the first request
PAGE_WALK_NODES = 20000
ES_MULTILINE = 0x0004
MULTILINE_MIN_HEIGHT = 80  # physical px; taller single-purpose fields are treated as multi-line
# xterm.js terminals (VS Code's, Cloud Shell, Codespaces, Jupyter) take their input in a hidden text box.
TERMINAL_INPUT_CLASSES = ("xterm-helper-textarea",)
NEAREST_FIELD_PX = 160
MAX_PLACE_WINDOWS = 12
MAX_PLACE_FIELDS = 60
PLACES_PER_WINDOW = 30
PLACES_SCAN_LIMIT = 400  # elements looked at per window
PLACES_BUDGET_S = 4.0
# Controls a step can tell the user to click: button, check box, combo box, link, list item, menu item, radio
# button, tab, tree item, split button.
CLICKABLE_TYPES = (50000, 50002, 50003, 50005, 50007, 50011, 50013, 50019, 50024, 50031)
MAX_PLACE_CONTROLS = 30
CONTROLS_PER_WINDOW = 12  # the best matches for the step's words
CONTROLS_FALLBACK = 30  # nothing matched: the first ones on show, for the model to pick from the screenshot
CONTROLS_SCAN_LIMIT = 1500
CONTROLS_BUDGET_S = 2.0
REFIND_MAX_PX = 400  # a rebuilt place is looked for this close to where it was
REFIND_RETRY_S = 5.0  # a place that wasn't found again is looked for at most this often while the guide tracks it
REFIND_BUDGET_S = 1.5
UIA_BOUNDING_RECTANGLE_PROPERTY = 30001
UIA_IS_ENABLED_PROPERTY = 30010
UIA_CLASS_NAME_PROPERTY = 30012
UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY = 30028
UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY = 30036
UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY = 30041
UIA_EXPAND_COLLAPSE_STATE_PROPERTY = 30070
UIA_TOGGLE_STATE_PROPERTY = 30086
# A computer-use step sees the text boxes and these controls: the clickable ones above, plus grid rows. Anything else
# on show it can still click by its place in the screenshot.
AGENT_CLICKABLE_TYPES = (*CLICKABLE_TYPES, 50029)
AGENT_FIELDS = 60
AGENT_CONTROLS = 250
AGENT_BUDGET_S = 5.0
CONTROL_WORDS = {  # how a control is called when Sidelight points at it
    "Button": "button", "SplitButton": "button", "Hyperlink": "link", "TabItem": "tab", "MenuItem": "menu item",
    "CheckBox": "check box", "RadioButton": "option", "ComboBox": "drop-down", "ListItem": "item",
    "TreeItem": "item",
}
UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY = 30043
UIA_VALUE_IS_READ_ONLY_PROPERTY = 30046
UIA_SELECTION_ITEM_IS_SELECTED_PROPERTY = 30079
UIA_INVOKE_PATTERN, UIA_SELECTION_ITEM_PATTERN, UIA_LEGACY_PATTERN = 10000, 10010, 10018
# Code editors on web pages and in Electron apps (Monaco, Ace, CodeMirror) type into a hidden text box, or an input
# element of their own; their visible area is an ancestor with one of these class names.
EDITOR_CLASSES = ("monaco-editor", "ace_editor", "cm-editor", "codemirror")
# Monaco's textarea and its EditContext input (VS Code), Ace's textarea, CodeMirror 6's editable content.
EDITOR_INPUT_CLASSES = ("inputarea", "native-edit-context", "ace_text-input", "cm-content")
MAX_TABS = 80
TAB_SWITCH_WAIT_S = 6.0  # a sleeping tab reloads when it's selected


def is_terminal_input(class_name: str, name: str) -> bool:
    """A terminal's input box: a line break pasted there runs the line, so it only ever gets one line."""
    return any(cls in class_name for cls in TERMINAL_INPUT_CLASSES) or name.strip().lower().startswith("terminal input")


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def control_state(kind: int, *, enabled: Any = None, toggle: Any = None, selected: Any = None, expanded: Any = None) -> str:
    """How a control is set, in words ("checked", "selected, expanded", "disabled"), from what UI Automation reports;
    anything else (such as its "not supported" marker) says nothing."""
    states = []
    if enabled is False:
        states.append("disabled")
    if _number(toggle) in (0, 1, 2):
        words = ("not checked", "checked", "partly checked") if kind == 50002 else ("off", "on", "mixed")
        states.append(words[toggle])
    if selected is True:
        states.append("selected")
    if _number(expanded) in (0, 1):
        states.append(("collapsed", "expanded")[expanded])
    return ", ".join(states)


def tidy_text(text: str) -> str:
    """Normalise page text: Unix newlines, no trailing spaces, at most one blank line in a row."""
    lines = [" ".join(line.split()) for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


_TAB_NOTES = re.compile(
    r"(\s+-\s+(Memory usage\s+-\s+[\d.,]+\s*[KMG]B|Audio playing|Audio muted|Muted|Sleeping|Pinned|Network error"
    r"|Crashed|Recording|Camera in use|Microphone in use|Screen sharing))+\s*$",
    re.IGNORECASE,
)


def tab_title(name: str) -> str:
    """A tab's title without what browsers append to it ("- Memory usage - 71 MB", "- Audio playing", …)."""
    return _TAB_NOTES.sub("", " ".join(name.split())).strip()


def hides_its_text(label: str) -> bool:
    """Whether a code editor's input says the editor keeps its text from other apps. Monaco (VS Code) does until
    screen reader support is on, labelling its input "The editor is not accessible at this time…"."""
    plain = label.lower()
    return "not accessible" in plain or "screen reader" in plain


def editor_name(label: str) -> str:
    """A code editor's name from its input's label, unless the label is instructions rather than a name."""
    plain = " ".join(label.split())
    return "" if hides_its_text(plain) or len(plain) > 60 else plain


@dataclass
class UIElementInfo:
    name: str = ""
    control_type: str = ""
    class_name: str = ""
    rect: Rect | None = None
    value: str = ""
    pid: int = 0

    def label(self) -> str:
        name = " ".join(self.name.split())
        if len(name) > 60:
            name = name[:57] + "..."
        return f'{self.control_type} "{name}"' if name else (self.control_type or "Element")


@dataclass
class PointedElement:
    point: tuple[int, int]
    leaf: UIElementInfo
    target: UIElementInfo
    path: list[str] = field(default_factory=list)  # outermost (window) -> target
    text_at_point: str = ""
    visible_text: str = ""


@dataclass
class PageText:
    """A browser tab's document: title, address and the text of the whole page."""

    title: str
    url: str
    text: str
    truncated: bool = False


@dataclass
class FieldInfo:
    """An editable text field found under (or next to) the mouse pointer."""

    point: tuple[int, int]
    name: str = ""  # accessible name, usually the label
    control_type: str = ""
    value: str = ""
    hint: str = ""  # placeholder / help text
    rect: Rect | None = None
    multiline: bool = False
    is_password: bool = False
    read_only: bool = False
    pid: int = 0
    context: str = ""  # text of the surrounding form
    token: int = 0  # handle to the element on the UI Automation thread
    editor: bool = False  # a code editor on a web page: its text is read from what it shows, never set directly
    readable: bool = True  # False: a code editor that keeps its text from other apps (VS Code's, see hides_its_text)
    class_name: str = ""  # the app's own name for the kind of element (e.g. "xterm-helper-textarea")
    in_page: bool = False  # inside a document (a web page's box), not an app's own bar (a browser's address bar)

    def label(self) -> str:
        text = " ".join((self.name or self.hint or self.control_type or "field").split())
        return text if len(text) <= 60 else text[:57] + "..."


@dataclass
class BrowserTab:
    """A page open in a browser: a tab, or a browser window without tabs."""

    token: int  # handle to the tab on the UI Automation thread
    hwnd: int
    app: str
    title: str
    selected: bool  # the tab its window shows
    window: int  # 1 for the browser window in front, 2 for the next one, …
    minimized: bool = False


@dataclass
class PlaceTarget:
    """A place on screen Sidelight can point at: a text box or editor (text goes there), a control a step tells the user
    to click, or a whole window."""

    kind: str  # field | control | window
    control_type: str
    name: str
    rect: Rect
    hwnd: int
    app: str = ""
    window_title: str = ""
    value: str = ""  # the start of the current content
    multiline: bool = False
    focused: bool = False
    token: int = 0  # handle to the element on the UI Automation thread (fields and controls)
    mark: int = 0  # the number shown on the screenshots
    editor: bool = False  # a code editor on a web page
    class_name: str = ""  # the app's own name for the kind of element (e.g. "xterm-helper-textarea")
    state: str = ""  # "checked", "selected", "expanded", "disabled", … (controls listed for a task)
    readable: bool = True  # False: a code editor that keeps its text from other apps (its value isn't its text)

    def label(self) -> str:
        app = self.app[:-4] if self.app.lower().endswith(".exe") else self.app
        if self.kind == "window":
            title = " ".join(self.window_title.split())
            title = title if len(title) <= 50 else title[:47] + "..."
            return f"the {app} window “{title}”" if app else f"the window “{title}”"
        name = " ".join(self.name.split())
        name = name if len(name) <= 50 else name[:47] + "..."
        if self.kind == "control":
            what = CONTROL_WORDS.get(self.control_type, self.control_type.lower())
            named = f"the “{name}” {what}" if name else f"a {what}"
            return f"{named} in {app}" if app else named
        name = name or self.control_type.lower()
        return f"{name} in {app}" if app else name


@dataclass
class PlaceSpec:
    """What a listed place was, to find it again when its page rebuilds it."""

    hwnd: int
    app: str
    kind: str  # field | control
    control_type: int
    name: str
    rect: Rect
    editor: bool = False


@dataclass
class FocusedElement:
    """What has the keyboard focus: where a key press goes."""

    name: str
    control_type: str
    class_name: str = ""
    editable: bool = False  # a text box (typing goes into it)
    password: bool = False
    multiline: bool = False
    pid: int = 0
    in_page: bool = False  # inside a document (a web page), not an app's own bar (a browser's address bar)


def _safe(fn: Callable[[], T], default: Any = None) -> T | Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - UIA providers fail in many creative ways (stale elements, RPC errors)
        return default


def _rects_contain(rects: list[float], x: int, y: int) -> bool:
    """``rects`` is UIA's flat [left, top, width, height, ...] list."""
    return any(
        rects[i] <= x < rects[i] + rects[i + 2] and rects[i + 1] <= y < rects[i + 1] + rects[i + 3]
        for i in range(0, len(rects) - 3, 4)
    )


class UIAutomationService:
    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="sidelight-uia", initializer=self._init_thread
        )
        self._uia: Any = None
        self._mod: Any = None
        self._fields: dict[int, Any] = {}
        self._field_editors: dict[int, Any] = {}  # field token -> the code editor's visible area
        self._next_token = 0
        self._places: dict[int, Any] = {}
        self._place_editors: dict[int, Any] = {}
        self._place_specs: dict[int, PlaceSpec] = {}
        self._refind_failed: dict[int, float] = {}  # token -> when looking for it again last failed
        self._tabs: dict[int, tuple[Any, int]] = {}  # token -> (tab element or None, window)

    def inspect(
        self,
        x: int,
        y: int,
        *,
        min_size: tuple[int, int] = (240, 80),
        max_text_chars: int = 4000,
        text_budget_s: float = 1.2,
    ) -> Future:
        """Inspect the element at physical point (x, y); resolves to a :class:`PointedElement`."""
        return self._executor.submit(self._inspect, x, y, min_size, max_text_chars, text_budget_s)

    def read_page(self, hwnd: int, max_chars: int = 60000) -> Future:
        """Read the active tab of browser window ``hwnd``; resolves to a :class:`PageText` or None."""
        return self._executor.submit(self._read_page, hwnd, max_chars)

    def inspect_field(self, x: int, y: int, max_context_chars: int = 2500) -> Future:
        """Find the editable field at (or next to) physical point (x, y); resolves to a :class:`FieldInfo` or None."""
        return self._executor.submit(self._inspect_field, x, y, max_context_chars)

    def prepare_fill(self, token: int, select_all: bool, insert: bool = False) -> Future:
        """Focus the field (and select its content); resolves to ``{"focused", "selected", "to_end": bool}``.

        With ``insert`` nothing gets selected: when the field already had the focus (the user clicked where the text
        should go) the caret stays where it is, otherwise it goes to the end of the text. A code editor is only
        focused: its hidden input isn't its text, so ``to_end`` asks for the editor's own Ctrl+End instead.
        """
        return self._executor.submit(self._prepare_fill, token, select_all, insert)

    def set_field_value(self, token: int, text: str) -> Future:
        """Replace the field's content through UI Automation; resolves to True on success."""
        return self._executor.submit(self._set_field_value, token, text)

    def field_value(self, token: int) -> Future:
        """Current text of the field; resolves to a string."""
        return self._executor.submit(self._field_value, token)

    def list_places(self, exclude_pid: int, windows: list[int] | None = None, steps: Sequence[str] = ()) -> Future:
        """Places on screen where text can go; resolves to a list of :class:`PlaceTarget` (marks not yet set).

        Covers the visible top-level windows (or only ``windows``): their unobscured, editable text boxes and
        editors (never password fields), then the windows themselves. With ``steps`` ("Click the blue Create
        collection button") it also lists the buttons, links and tabs they name, between the two.
        """
        return self._executor.submit(self._list_places, exclude_pid, windows, frozenset(), True, tuple(steps))

    def field_outlines(self, exclude_pid: int, see_through: Collection[int] = ()) -> Future:
        """The text boxes on screen, to outline while the user picks one: like :meth:`list_places`, but the places
        can't be adopted (so a "Show where" in progress keeps its own), and ``see_through`` windows (the pick
        overlays) don't hide what's under them."""
        return self._executor.submit(self._list_places, exclude_pid, None, frozenset(see_through), False)

    def adopt_place(self, token: int) -> Future:
        """Turn a field from :meth:`list_places` into a :class:`FieldInfo` that can be filled; resolves to it or None."""
        return self._executor.submit(self._adopt_place, token)

    def place_rect(self, token: int) -> Future:
        """Where a listed field is now (it may have moved or scrolled); resolves to a Rect, or None when it's gone."""
        return self._executor.submit(self._place_rect, token)

    def click_target(self, token: int, point: tuple[int, int] | None = None) -> Future:
        """Where a listed element is now, and whether the spot Sidelight clicks (``point``, else its middle) really
        shows it (no menu, dialog or banner of the page on top, which would take the click instead); resolves to
        ``(Rect | None, bool)``."""
        return self._executor.submit(self._click_target, token, point)

    def element_at(self, x: int, y: int, see_through: Collection[int] = ()) -> Future:
        """The control (or text box) at physical point (x, y), described like a listed one and registered so
        :meth:`click_target` can check it again; resolves to a :class:`PlaceTarget` or None (also when it's one of
        Sidelight's own windows). ``see_through``: Sidelight's overlays, never what's at the point."""
        return self._executor.submit(self._element_at, x, y, frozenset(see_through))

    def list_tabs(self, windows: list[tuple[int, str, bool]]) -> Future:
        """The pages open in these browser windows ``(hwnd, app, minimized)``, front window first; resolves to a
        list of :class:`BrowserTab` (a window without a tab strip counts as one page)."""
        return self._executor.submit(self._list_tabs, windows)

    def read_tab(self, token: int, max_chars: int = 60000) -> Future:
        """Read a page from :meth:`list_tabs`. A background tab is shown while it's read, then the tab that was showing
        is shown again. Resolves to a :class:`PageText` or None."""
        return self._executor.submit(self._read_tab, token, max_chars)

    def list_elements(self, windows: list[int], see_through: Collection[int] = ()) -> Future:
        """What a computer-use step can act on in ``windows``: their unobscured text boxes (never password fields) and
        controls (buttons, links, tabs, check boxes, …), in a browser only those on the page. Resolves to a list of
        :class:`PlaceTarget` (fields first; marks not yet set) that :meth:`place_rect` and :meth:`adopt_place` take.
        ``see_through`` windows (Sidelight's own overlays) don't hide what's under them."""
        return self._executor.submit(self._list_elements, list(windows), frozenset(see_through))

    def focused_element(self) -> Future:
        """What has the keyboard focus; resolves to a :class:`FocusedElement` or None."""
        return self._executor.submit(self._focused_element)

    def window_text(self, hwnd: int, max_chars: int = 8000) -> Future:
        """The text in window ``hwnd`` (a browser: its page); resolves to a string."""
        return self._executor.submit(self._window_text, hwnd, max_chars)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ---- worker thread -------------------------------------------------------------------------------------

    def _init_thread(self) -> None:
        had_flags, old_flags = hasattr(sys, "coinit_flags"), getattr(sys, "coinit_flags", None)
        sys.coinit_flags = 0  # COINIT_MULTITHREADED; comtypes reads this when first imported (in this thread)
        try:
            import comtypes
            import comtypes.client
        finally:
            if had_flags:
                sys.coinit_flags = old_flags
            else:
                del sys.coinit_flags
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass  # already initialised for this thread
        # By full path: a bare name is looked up in the current folder too, and comtypes turns the type library it
        # finds into Python code and runs it.
        system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        comtypes.client.GetModule(os.path.join(system32, "UIAutomationCore.dll"))
        from comtypes.gen import UIAutomationClient

        self._mod = UIAutomationClient
        self._uia = comtypes.client.CreateObject(
            UIAutomationClient.CUIAutomation, interface=UIAutomationClient.IUIAutomation
        )

    def _inspect(
        self, x: int, y: int, min_size: tuple[int, int], max_chars: int, budget: float
    ) -> PointedElement:
        uia, mod = self._uia, self._mod
        point = mod.tagPOINT(x, y)
        walker = uia.ControlViewWalker
        leaf = uia.ElementFromPoint(point)
        if _safe(lambda: leaf.CurrentClassName) in CHROMIUM_HOSTS and not _safe(
            lambda: walker.GetFirstChildElement(leaf)
        ):
            time.sleep(0.3)  # Chromium/Electron apps build their accessibility tree on first use
            leaf = uia.ElementFromPoint(point)

        root = uia.GetRootElement()
        chain = [leaf]
        for _ in range(64):
            current = chain[-1]
            parent = _safe(lambda current=current: walker.GetParentElement(current))
            if not parent or _safe(lambda parent=parent: uia.CompareElements(parent, root), True):
                break
            chain.append(parent)
        infos = [self._info(element) for element in chain]

        min_w, min_h = min_size
        target_index = len(chain) - 1
        for index, info in enumerate(infos):
            if info.rect and info.rect.w >= min_w and info.rect.h >= min_h:
                target_index = index
                break

        text_at_point = self._text_at_point(chain[: target_index + 1], point)
        if not text_at_point and infos[0].control_type in LEAF_TEXT_TYPES:
            text_at_point = infos[0].name
        visible_text = self._visible_text(chain[target_index], max_chars, budget)
        return PointedElement(
            point=(x, y),
            leaf=infos[0],
            target=infos[target_index],
            path=[info.label() for info in reversed(infos[target_index:])],
            text_at_point=" ".join(text_at_point.split())[:1000],
            visible_text=visible_text.strip()[:max_chars],
        )

    @staticmethod
    def _rect(element: Any) -> Rect | None:
        r = _safe(lambda: element.CurrentBoundingRectangle)
        if r is None or r.right <= r.left or r.bottom <= r.top:
            return None
        return Rect.from_ltrb(r.left, r.top, r.right, r.bottom)

    def _info(self, element: Any) -> UIElementInfo:
        return UIElementInfo(
            name=_safe(lambda: element.CurrentName, "") or "",
            control_type=CONTROL_TYPES.get(_safe(lambda: element.CurrentControlType, 0), "Element"),
            class_name=_safe(lambda: element.CurrentClassName, "") or "",
            rect=self._rect(element),
            value=self._value(element)[:2000],
            pid=_safe(lambda: element.CurrentProcessId, 0) or 0,
        )

    def _value(self, element: Any) -> str:
        pattern = _safe(lambda: element.GetCurrentPattern(UIA_VALUE_PATTERN))
        if not pattern:
            return ""
        value_pattern = _safe(lambda: pattern.QueryInterface(self._mod.IUIAutomationValuePattern))
        return (_safe(lambda: value_pattern.CurrentValue, "") or "") if value_pattern else ""

    def _text_pattern(self, element: Any) -> Any:
        pattern = _safe(lambda: element.GetCurrentPattern(UIA_TEXT_PATTERN))
        return _safe(lambda: pattern.QueryInterface(self._mod.IUIAutomationTextPattern)) if pattern else None

    def _text_at_point(self, elements: list[Any], point: Any) -> str:
        for element in elements[:4]:
            text_pattern = self._text_pattern(element)
            if text_pattern:
                return self._range_from_point(text_pattern, point) or self._line_at_point(text_pattern, point)
        return ""

    @staticmethod
    def _range_from_point(text_pattern: Any, point: Any) -> str:
        text_range = _safe(lambda: text_pattern.RangeFromPoint(point))
        if not text_range:
            return ""
        for unit in (TEXT_UNIT_LINE, TEXT_UNIT_PARAGRAPH):
            _safe(lambda unit=unit: text_range.ExpandToEnclosingUnit(unit))
            text = (_safe(lambda: text_range.GetText(1000), "") or "").strip()
            if len(text) >= 3:
                return text
        return ""

    @staticmethod
    def _line_at_point(text_pattern: Any, point: Any) -> str:
        """Fallback for providers whose RangeFromPoint fails: find the visible line whose bounds contain the point."""
        deadline = time.monotonic() + LINE_SCAN_BUDGET_S
        ranges = _safe(lambda: text_pattern.GetVisibleRanges())
        count = (_safe(lambda: ranges.Length, 0) or 0) if ranges else 0
        for index in range(count):
            visible = _safe(lambda index=index: ranges.GetElement(index))
            line = _safe(lambda visible=visible: visible.Clone()) if visible else None
            if not line:
                continue
            _safe(lambda line=line: line.MoveEndpointByRange(ENDPOINT_END, line, ENDPOINT_START))
            for _ in range(MAX_SCAN_LINES):
                if time.monotonic() > deadline:
                    return ""
                _safe(lambda line=line: line.ExpandToEnclosingUnit(TEXT_UNIT_LINE))
                rects = list(_safe(lambda line=line: line.GetBoundingRectangles(), None) or [])
                if _rects_contain(rects, point.x, point.y):
                    return (_safe(lambda line=line: line.GetText(1000), "") or "").strip()
                _safe(lambda line=line: line.MoveEndpointByRange(ENDPOINT_START, line, ENDPOINT_END))
                if _safe(lambda line=line, v=visible: line.CompareEndpoints(ENDPOINT_START, v, ENDPOINT_END), 0) >= 0:
                    break
        return ""

    def _visible_text(self, target: Any, max_chars: int, budget: float) -> str:
        text_pattern = self._text_pattern(target)
        if text_pattern:
            parts: list[str] = []
            ranges = _safe(lambda: text_pattern.GetVisibleRanges())
            count = (_safe(lambda: ranges.Length, 0) or 0) if ranges else 0
            for index in range(count):
                piece = _safe(lambda index=index: ranges.GetElement(index).GetText(max_chars), "") or ""
                if piece.strip():
                    parts.append(piece)
            text = "\n".join(parts).strip() or (
                _safe(lambda: text_pattern.DocumentRange.GetText(max_chars), "") or ""
            ).strip()
            if text:
                return text
        return self._descendant_text(target, max_chars, budget)

    def _descendant_text(self, root: Any, max_chars: int, budget: float, max_nodes: int = MAX_WALK_NODES) -> str:
        """Collect element names/values below ``root`` in reading order, within a time and size budget."""
        uia = self._uia
        request = uia.CreateCacheRequest()
        for prop in (UIA_NAME_PROPERTY, UIA_CONTROL_TYPE_PROPERTY, UIA_IS_OFFSCREEN_PROPERTY, UIA_VALUE_PROPERTY):
            request.AddProperty(prop)
        walker = uia.ControlViewWalker
        deadline = time.monotonic() + budget
        root_name = _safe(lambda: root.CurrentName, "") or ""
        lines: list[str] = []
        total, visited, last = 0, 0, root_name
        stack = [_safe(lambda: walker.GetFirstChildElementBuildCache(root, request))]
        while stack and visited < max_nodes and total < max_chars and time.monotonic() < deadline:
            node = stack.pop()
            if not node:
                continue
            visited += 1
            sibling = _safe(lambda node=node: walker.GetNextSiblingElementBuildCache(node, request))
            if sibling:
                stack.append(sibling)
            if _safe(lambda node=node: node.CachedIsOffscreen, False):
                continue
            control_type = CONTROL_TYPES.get(_safe(lambda node=node: node.CachedControlType, 0), "")
            if control_type in NOISE_SUBTREES:
                continue
            name = (_safe(lambda node=node: node.CachedName, "") or "").strip()
            value = _safe(lambda node=node: node.GetCachedPropertyValue(UIA_VALUE_PROPERTY))
            text = name
            if control_type in ("Edit", "Document", "ComboBox") and isinstance(value, str) and value.strip():
                text = f"{name}: {value.strip()}" if name and name != value.strip() else value.strip()
            text = " ".join(text.split())[:500]
            if text and text != last:
                lines.append(text)
                total += len(text) + 1
                last = text
            child = _safe(lambda node=node: walker.GetFirstChildElementBuildCache(node, request))
            if child:
                stack.append(child)
        return "\n".join(lines)[:max_chars]

    # ---- web pages ----------------------------------------------------------------------------------------

    def _read_page(self, hwnd: int, max_chars: int) -> PageText | None:
        uia = self._uia
        root = _safe(lambda: uia.ElementFromHandle(hwnd))
        if root is None:
            return None
        condition = uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, DOCUMENT)
        deadline = time.monotonic() + PAGE_WARMUP_S
        while True:
            document = self._main_document(_safe(lambda: root.FindAll(TREE_SCOPE_DESCENDANTS, condition)))
            if document is not None or time.monotonic() > deadline:
                break
            time.sleep(0.25)
        if document is None:
            return None
        title = (_safe(lambda: document.CurrentName, "") or "").strip()
        url = self._value(document).strip()
        if "://" not in url[:16] and not url.startswith(("about:", "edge:", "chrome:")):
            url = ""
        raw = ""
        text_pattern = self._text_pattern(document)
        if text_pattern is not None:
            raw = _safe(lambda: text_pattern.DocumentRange.GetText(max_chars + 1), "") or ""
        if not raw.strip():
            raw = self._descendant_text(document, max_chars + 1, 4.0, PAGE_WALK_NODES)
        return PageText(title, url, tidy_text(raw)[:max_chars], truncated=len(raw) > max_chars)

    @staticmethod
    def _main_document(found: Any) -> Any:
        """The largest on-screen document: the page itself rather than one of its frames."""
        best, best_area = None, 0
        count = (_safe(lambda: found.Length, 0) or 0) if found else 0
        for index in range(count):
            element = _safe(lambda index=index: found.GetElement(index))
            if element is None or _safe(lambda element=element: element.CurrentIsOffscreen, False):
                continue
            r = _safe(lambda element=element: element.CurrentBoundingRectangle)
            area = max(0, r.right - r.left) * max(0, r.bottom - r.top) if r is not None else 0
            if area > best_area:
                best, best_area = element, area
        return best

    # ---- form fields --------------------------------------------------------------------------------------

    def _value_pattern(self, element: Any) -> Any:
        pattern = _safe(lambda: element.GetCurrentPattern(UIA_VALUE_PATTERN))
        return _safe(lambda: pattern.QueryInterface(self._mod.IUIAutomationValuePattern)) if pattern else None

    def _field_state(self, element: Any) -> str:
        """"editable", "locked" (an input the user can't type into: disabled or read-only) or "" (not an input).

        Only fields with a settable value are editable. That rules out browser pages (a page's value is its address)
        and whole-document editors, where replacing "the content" would be destructive.
        """
        kind = _safe(lambda: element.CurrentControlType, 0)
        if kind not in EDITABLE_TYPES:
            return ""
        value_pattern = self._value_pattern(element)
        if value_pattern is None:
            # A spinner without a value of its own wraps a text box (e.g. a WinForms NumericUpDown).
            return "locked" if kind in (EDIT, COMBO_BOX) else ""
        if _safe(lambda: element.CurrentIsEnabled, True) and not _safe(lambda: value_pattern.CurrentIsReadOnly, True):
            return "editable"
        return "locked" if kind in FIELD_TYPES else ""  # a read-only document is a web page or a viewer

    def _is_editable(self, element: Any) -> bool:
        return self._field_state(element) == "editable"

    def _inspect_field(self, x: int, y: int, max_chars: int) -> FieldInfo | None:
        uia, mod = self._uia, self._mod
        point = mod.tagPOINT(x, y)
        walker = uia.ControlViewWalker
        leaf = _safe(lambda: uia.ElementFromPoint(point))
        if leaf is None:
            return None
        if _safe(lambda: leaf.CurrentClassName) in CHROMIUM_HOSTS and not _safe(
            lambda: walker.GetFirstChildElement(leaf)
        ):
            time.sleep(0.3)  # Chromium/Electron apps build their accessibility tree on first use
            leaf = _safe(lambda: uia.ElementFromPoint(point)) or leaf
        root = uia.GetRootElement()
        chain = [leaf]
        for _ in range(10):
            parent = _safe(lambda current=chain[-1]: walker.GetParentElement(current))
            if not parent or _safe(lambda parent=parent: uia.CompareElements(parent, root), True):
                break
            chain.append(parent)
        for element in chain[:8]:
            # A locked field is reported too (the filler refuses it) rather than filling the field next to it.
            if self._field_state(element):
                editor = self._editor_area(element)
                return self._field_info(element, x, y, max_chars, editor=editor)
            if self._is_editor_area(element):  # pointing at the text of a code editor on a web page
                field = self._editor_input(element)
                if field is not None:
                    return self._field_info(field, x, y, max_chars, editor=element)
        types = [_safe(lambda element=element: element.CurrentControlType, 0) for element in chain[:2]]
        if types[0] in NOT_TEXT_INPUTS | SELECTION_ITEMS or (len(types) > 1 and types[1] in NOT_TEXT_INPUTS):
            return None  # a check box, slider or list item: not a text field, nor the label of one
        target = self._nearest_field(chain, x, y)  # e.g. pointing at a field's label
        if target is None:
            return None
        return self._field_info(target, x, y, max_chars)

    def _nearest_field(self, chain: list[Any], x: int, y: int) -> Any:
        """The input closest to the pointer, e.g. when pointing at a field's label.

        Locked inputs compete too: pointing at the label of a read-only field must refuse, not fill its neighbour.
        """
        uia = self._uia
        by_type = [uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, kind) for kind in FIELD_TYPES]
        condition = uia.CreateOrCondition(uia.CreateOrCondition(by_type[0], by_type[1]), by_type[2])
        for container in chain[1:5]:  # widen the search one level at a time
            found = _safe(lambda container=container: container.FindAll(TREE_SCOPE_DESCENDANTS, condition))
            count = min((_safe(lambda found=found: found.Length, 0) or 0) if found else 0, 300)
            best, best_distance = None, float(NEAREST_FIELD_PX)
            for index in range(count):
                element = _safe(lambda index=index, found=found: found.GetElement(index))
                if element is None or _safe(lambda element=element: element.CurrentIsOffscreen, False):
                    continue
                if not self._field_state(element):
                    continue  # e.g. the spinner around a number box; the box itself is a candidate
                rect = self._rect(element)
                if rect is None:
                    continue
                dx = max(rect.x - x, 0, x - rect.right)
                dy = max(rect.y - y, 0, y - rect.bottom)
                distance = math.hypot(dx, dy)
                if distance < best_distance:
                    best, best_distance = element, distance
            if best is not None:
                return best
        return None

    def _field_info(self, element: Any, x: int, y: int, max_chars: int, *, editor: Any = None) -> FieldInfo:
        """``editor``: the visible area of a code editor whose hidden input ``element`` is."""
        value_pattern = self._value_pattern(element)
        name = (_safe(lambda: element.CurrentName, "") or "").strip()
        labeled_by = _safe(lambda: element.CurrentLabeledBy)
        label = (_safe(lambda: labeled_by.CurrentName, "") or "").strip() if labeled_by else ""
        rect = self._rect(element)
        self._next_token += 1
        self._fields[self._next_token] = element
        if editor is not None:
            self._field_editors[self._next_token] = editor
        for stale in sorted(self._fields)[:-8]:
            del self._fields[stale]
            self._field_editors.pop(stale, None)
        readable = True
        if editor is not None:
            readable = not hides_its_text(name)
            value = self._editor_text(editor, element, 4000, 0.6) if readable else ""  # its input holds a line or two
            name = editor_name(name)
            rect = self._rect(editor) or rect
        else:
            value = (_safe(lambda: value_pattern.CurrentValue, "") or "") if value_pattern else ""
        return FieldInfo(
            point=(x, y),
            name=name or label or ("Code editor" if editor is not None else ""),
            control_type="Code editor" if editor is not None else CONTROL_TYPES.get(_safe(lambda: element.CurrentControlType, 0), "Edit"),
            value=value,
            hint=(_safe(lambda: element.CurrentHelpText, "") or "").strip(),
            rect=rect,
            multiline=editor is not None or self._multiline(element, rect),
            is_password=bool(_safe(lambda: element.CurrentIsPassword, False)),
            read_only=not self._is_editable(element),
            pid=_safe(lambda: element.CurrentProcessId, 0) or 0,
            context=self._form_context(editor if editor is not None else element, max_chars),
            token=self._next_token,
            editor=editor is not None,
            readable=readable,
            class_name=_safe(lambda: element.CurrentClassName, "") or "",
            in_page=self._inside_document(element, _safe(lambda: self._uia.GetRootElement())),
        )

    def _editor_text(self, editor: Any, element: Any, max_chars: int, budget: float) -> str:
        """What a code editor shows, without its input's own label."""
        label = " ".join((_safe(lambda: element.CurrentName, "") or "").split())[:500] if element is not None else ""
        text = self._descendant_text(editor, max_chars, budget)
        return "\n".join(line for line in text.splitlines() if line != label) if label else text

    def _is_editor_area(self, element: Any) -> bool:
        name = (_safe(lambda: element.CurrentClassName, "") or "").lower()
        return any(marker in name for marker in EDITOR_CLASSES)

    def _editor_area(self, element: Any) -> Any:
        """The visible area of the code editor ``element`` is the hidden input of, or None."""
        name = (_safe(lambda: element.CurrentClassName, "") or "").lower()
        rect = self._rect(element)
        tiny = rect is None or rect.w < 16 or rect.h < 10
        if not tiny and not any(marker in name for marker in EDITOR_INPUT_CLASSES):
            return None
        walker = self._uia.ControlViewWalker
        current = element
        for _ in range(6):
            current = _safe(lambda current=current: walker.GetParentElement(current))
            if current is None:
                return None
            if self._is_editor_area(current):
                area = self._rect(current)
                return current if area is not None and area.w >= 60 and area.h >= 24 else None
        return None

    def _editor_input(self, area: Any) -> Any:
        """The element a code editor types into: its writable hidden input."""
        uia = self._uia
        condition = uia.CreateAndCondition(
            uia.CreatePropertyCondition(UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY, True),
            uia.CreatePropertyCondition(UIA_VALUE_IS_READ_ONLY_PROPERTY, False),
        )
        found = _safe(lambda: area.FindFirst(TREE_SCOPE_DESCENDANTS, condition))
        return found if found is not None and self._is_editable(found) else None

    def _multiline(self, element: Any, rect: Rect | None) -> bool:
        class_name = _safe(lambda: element.CurrentClassName, "") or ""
        if is_terminal_input(class_name, _safe(lambda: element.CurrentName, "") or ""):
            return False  # a line break would run the line
        aria = str(_safe(lambda: element.GetCurrentPropertyValue(UIA_ARIA_PROPERTIES_PROPERTY), "") or "").lower()
        if "multiline=true" in aria:
            return True
        if "multiline=false" in aria:
            return False
        if _safe(lambda: element.CurrentControlType, 0) == DOCUMENT:
            return True
        hwnd = int(_safe(lambda: element.CurrentNativeWindowHandle, 0) or 0)
        if hwnd and "edit" in win32.class_name(hwnd).lower():
            return bool(win32.window_style(hwnd) & ES_MULTILINE)
        return rect is not None and rect.h >= MULTILINE_MIN_HEIGHT

    def _form_context(self, element: Any, max_chars: int) -> str:
        """Text of the form around the field: labels, headings, other fields."""
        walker = self._uia.ControlViewWalker
        container = element
        for _ in range(6):
            parent = _safe(lambda current=container: walker.GetParentElement(current))
            if not parent:
                break
            container = parent
            r = _safe(lambda current=container: current.CurrentBoundingRectangle)
            if r is not None and r.right - r.left >= 500 and r.bottom - r.top >= 220:
                break
        return self._descendant_text(container, max_chars, 1.0)

    def _has_focus(self, element: Any) -> bool:
        """Whether ``element``, or something inside it (a combo box's text box, a code editor's input), has the keyboard
        focus. A focused *container* doesn't count: after a switch to another tab, that tab's page covers the same
        spot without the field being in it, and Ctrl+A/Ctrl+V would go to the other page."""
        focused = _safe(lambda: self._uia.GetFocusedElement())
        return focused is not None and self._within(focused, element)

    def _within(self, inner: Any, outer: Any) -> bool:
        """Whether ``inner`` is ``outer`` or inside it."""
        uia = self._uia
        walker = uia.ControlViewWalker
        root = _safe(lambda: uia.GetRootElement())
        current = inner
        for _ in range(32):
            if _safe(lambda current=current: uia.CompareElements(current, outer), False):
                return True
            parent = _safe(lambda current=current: walker.GetParentElement(current))
            if not parent or (root is not None and _safe(lambda parent=parent: uia.CompareElements(parent, root), True)):
                return False
            current = parent
        return False

    def _click_target(self, token: int, point: tuple[int, int] | None = None) -> tuple[Rect | None, bool]:
        rect = self._place_rect(token)
        element = self._place_editors.get(token) or self._places.get(token)
        if rect is None or element is None:
            return None, False
        x, y = point if point is not None else rect.center
        hit = _safe(lambda: self._uia.ElementFromPoint(self._mod.tagPOINT(x, y)))
        # The element itself or something inside it; or, with coarse hit-testing, a container it's in. A menu or
        # dialog drawn on top is neither.
        return rect, hit is not None and (self._within(hit, element) or self._within(element, hit))

    def _element_at(self, x: int, y: int, see_through: frozenset[int] = frozenset()) -> PlaceTarget | None:
        uia = self._uia
        leaf = _safe(lambda: uia.ElementFromPoint(self._mod.tagPOINT(x, y)))
        if leaf is None or _safe(lambda: leaf.CurrentProcessId, 0) == os.getpid():
            return None
        walker = uia.ControlViewWalker
        element, current = leaf, leaf
        for _ in range(6):  # the control the point is on: the words of a link are part of the link
            kind = _safe(lambda current=current: current.CurrentControlType, 0)
            if kind in AGENT_CLICKABLE_TYPES or self._field_state(current) == "editable":
                element = current
                break
            parent = _safe(lambda current=current: walker.GetParentElement(current))
            if not parent:
                break
            current = parent
        kind = _safe(lambda: element.CurrentControlType, 0) or 0
        editable = self._field_state(element) == "editable"
        hwnd = win32.root_window_at(x, y, see_through)
        app = win32.process_name(win32.window_pid(hwnd))
        rect = self._rect(element) or Rect(x - 14, y - 14, 28, 28)
        name = " ".join(self._place_name(element).split())[:200]
        value = self._value(element)[:300] if kind == 50005 else ""  # a link's address
        self._next_token += 1
        token = self._next_token
        self._places[token] = element
        self._place_specs[token] = PlaceSpec(hwnd, app, "field" if editable else "control", kind, name, rect)
        return PlaceTarget(
            "field" if editable else "control",
            CONTROL_TYPES.get(kind, "Element"),
            name,
            rect,
            hwnd,
            app,
            win32.window_title(hwnd),
            value=value,
            token=token,
            class_name=_safe(lambda: element.CurrentClassName, "") or "",
        )

    def _prepare_fill(self, token: int, select_all: bool, insert: bool = False) -> dict[str, bool]:
        element = self._fields.get(token)
        if element is None:
            return {"focused": False, "selected": False}
        clicked_into = insert and self._has_focus(element)  # the user put the caret there before clicking Put
        _safe(lambda: element.SetFocus())
        time.sleep(0.12)
        focused = self._has_focus(element)
        if token in self._field_editors:
            # Selecting a code editor's hidden input, or moving its caret, would aim the paste at a line or two
            # around the caret: the editor's own Ctrl+A (sent with the paste) and Ctrl+End do it right.
            return {"focused": focused, "selected": False, "to_end": focused and insert and not clicked_into}
        selected = False
        if focused and (select_all or insert):
            text_pattern = self._text_pattern(element)
            if text_pattern is not None and select_all:
                selected = bool(_safe(lambda: (text_pattern.DocumentRange.Select(), True)[1], False))
            elif text_pattern is not None and not clicked_into:
                self._caret_to_end(text_pattern)
        return {"focused": focused, "selected": selected}

    @staticmethod
    def _caret_to_end(text_pattern: Any) -> None:
        """Put the caret after the text (no selection): an insert the user didn't aim adds to the end."""
        document = _safe(lambda: text_pattern.DocumentRange)
        end = _safe(lambda: document.Clone()) if document is not None else None
        if end is not None:
            _safe(lambda: end.MoveEndpointByRange(ENDPOINT_START, end, ENDPOINT_END))
            _safe(lambda: end.Select())

    def _set_field_value(self, token: int, text: str) -> bool:
        if token in self._field_editors:
            return False  # a code editor's hidden input isn't its text: setting it would garble the editor
        element = self._fields.get(token)
        value_pattern = self._value_pattern(element) if element is not None else None
        if value_pattern is None:
            return False
        return bool(_safe(lambda: (value_pattern.SetValue(text), True)[1], False))

    def _field_value(self, token: int) -> str:
        editor = self._field_editors.get(token)
        if editor is not None:
            return self._editor_text(editor, self._fields.get(token), 20000, 1.0)  # what the code editor shows
        element = self._fields.get(token)
        value_pattern = self._value_pattern(element) if element is not None else None
        return (_safe(lambda: value_pattern.CurrentValue, "") or "") if value_pattern else ""

    # ---- places where text can go, and controls to click ------------------------------------------------------

    def _list_places(
        self,
        exclude_pid: int,
        windows: list[int] | None,
        see_through: frozenset[int] = frozenset(),
        register: bool = True,
        steps: tuple[str, ...] = (),
    ) -> list[PlaceTarget]:
        uia = self._uia
        if register:
            self._places.clear()
            self._place_editors.clear()
            self._place_specs.clear()
            self._refind_failed.clear()
        found_windows = [w for w in win32.top_level_windows(exclude_pid=exclude_pid) if w.title]
        if windows is not None:
            found_windows = [w for w in found_windows if w.hwnd in windows]
        condition = self._editable_condition()
        focused = _safe(lambda: uia.GetFocusedElement())
        deadline = time.monotonic() + PLACES_BUDGET_S + (CONTROLS_BUDGET_S if steps else 0.0)
        fields: list[PlaceTarget] = []
        controls: list[PlaceTarget] = []
        whole_windows: list[PlaceTarget] = []
        for window in found_windows[:MAX_PLACE_WINDOWS]:
            r = window.rect
            probes = [(r.x + r.w // 2, r.y + min(24, r.h // 2)), r.center]  # title bar, middle
            if not any(win32.root_window_at(x, y, see_through) == window.hwnd for x, y in probes):
                continue  # hidden behind other windows
            app = win32.process_name(window.pid)
            whole_windows.append(
                PlaceTarget("window", "Window", window.title, window.rect, window.hwnd, app, window.title)
            )
            if time.monotonic() >= deadline:
                continue
            root = self._window_root(window.hwnd, app)
            if root is None:
                continue
            room = MAX_PLACE_FIELDS - len(fields)
            if room > 0:
                fields += self._window_places(
                    window, app, root, condition, focused, min(room, PLACES_PER_WINDOW), deadline, see_through, register
                )
            room = MAX_PLACE_CONTROLS - len(controls)
            if steps and room > 0 and time.monotonic() < deadline:
                taken = [place.rect for place in fields]
                controls += self._window_controls(
                    window, app, root, list(steps), min(room, CONTROLS_PER_WINDOW), room, deadline, see_through, register, taken
                )
        return fields + controls + whole_windows

    def _editable_condition(self) -> Any:
        """Anything with a value the user may change, of any control type: web pages build text boxes from many."""
        uia = self._uia
        return uia.CreateAndCondition(
            uia.CreateAndCondition(
                uia.CreatePropertyCondition(UIA_IS_VALUE_PATTERN_AVAILABLE_PROPERTY, True),
                uia.CreatePropertyCondition(UIA_VALUE_IS_READ_ONLY_PROPERTY, False),
            ),
            uia.CreatePropertyCondition(UIA_IS_OFFSCREEN_PROPERTY, False),
        )

    def _window_root(self, hwnd: int, app: str) -> Any:
        """Where to look in a window: the page itself in a browser (never its address bar or toolbars)."""
        uia = self._uia
        root = _safe(lambda: uia.ElementFromHandle(hwnd))
        if root is None or not is_browser(app):
            return root
        documents = self._find_all(root, uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, DOCUMENT), retry=True)
        return self._main_document(documents)

    def _place_name(self, element: Any) -> str:
        name = (_safe(lambda: element.CurrentName, "") or "").strip()
        if not name:
            labeled_by = _safe(lambda: element.CurrentLabeledBy)
            name = (_safe(lambda: labeled_by.CurrentName, "") or "").strip() if labeled_by else ""
        return name

    def _window_places(
        self,
        window: win32.WindowInfo,
        app: str,
        root: Any,
        condition: Any,
        focused: Any,
        limit: int,
        deadline: float,
        see_through: frozenset[int] = frozenset(),
        register: bool = True,
    ) -> list[PlaceTarget]:
        uia = self._uia
        found = self._find_all(root, condition, retry=window.class_name == "Chrome_WidgetWin_1")
        count = min((_safe(lambda: found.Length, 0) or 0) if found else 0, PLACES_SCAN_LIMIT)
        places: list[PlaceTarget] = []
        for index in range(count):
            if len(places) >= limit or time.monotonic() > deadline:
                break
            element = _safe(lambda index=index: found.GetElement(index))
            if element is None or self._field_state(element) != "editable":
                continue
            if _safe(lambda element=element: element.CurrentIsPassword, False):
                continue
            editor = self._editor_area(element)
            rect = self._rect(editor if editor is not None else element)
            if rect is None or rect.w < 16 or rect.h < 10:
                continue
            if any(rect.intersected(place.rect) == rect for place in places):
                continue  # inside a field already listed, e.g. the text box of a combo box
            cx, cy = rect.center
            if win32.root_window_at(cx, cy, see_through) != window.hwnd:
                continue  # covered by another window
            name = self._place_name(element)
            kind = _safe(lambda element=element: element.CurrentControlType, 0)
            token, value = 0, ""
            if register:
                self._next_token += 1
                token = self._next_token
                self._places[token] = element
                if editor is not None:
                    self._place_editors[token] = editor
                self._place_specs[token] = PlaceSpec(window.hwnd, app, "field", kind, name, rect, editor is not None)
            readable = True
            if editor is not None:
                readable = not hides_its_text(name)
                if register and readable:  # what's in it, unless it keeps that to itself
                    value = " ".join(self._editor_text(editor, element, 400, 0.3).split())[:80]
                name = editor_name(name)
                control_type = "Code editor"
            else:
                if register:
                    value = " ".join(self._value(element).split())[:80]
                control_type = CONTROL_TYPES.get(kind, "Edit")
            places.append(
                PlaceTarget(
                    "field",
                    control_type,
                    name,
                    rect,
                    window.hwnd,
                    app,
                    window.title,
                    value=value,
                    multiline=editor is not None or self._multiline(element, rect),
                    focused=focused is not None
                    and bool(_safe(lambda element=element: uia.CompareElements(focused, element), False)),
                    token=token,
                    editor=editor is not None,
                    class_name=_safe(lambda element=element: element.CurrentClassName, "") or "",
                    readable=readable,
                )
            )
        return places

    def _clickable_condition(self, kinds: Collection[int] = CLICKABLE_TYPES) -> Any:
        uia = self._uia
        conditions = [uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, kind) for kind in kinds]
        either = conditions[0]
        for condition in conditions[1:]:
            either = uia.CreateOrCondition(either, condition)
        return uia.CreateAndCondition(either, uia.CreatePropertyCondition(UIA_IS_OFFSCREEN_PROPERTY, False))

    def _window_controls(
        self,
        window: win32.WindowInfo,
        app: str,
        root: Any,
        steps: list[str],
        limit: int,
        fallback_limit: int,
        deadline: float,
        see_through: frozenset[int] = frozenset(),
        register: bool = True,
        taken: list[Rect] | None = None,
    ) -> list[PlaceTarget]:
        """The buttons, links, tabs ... that ``steps`` name, best match first; when none matches, the first ones on
        show (up to ``fallback_limit``), for the model to pick from the screenshot."""
        uia = self._uia
        request = uia.CreateCacheRequest()
        for prop in (UIA_NAME_PROPERTY, UIA_CONTROL_TYPE_PROPERTY, UIA_BOUNDING_RECTANGLE_PROPERTY):
            request.AddProperty(prop)
        condition = self._clickable_condition()
        found = _safe(lambda: root.FindAllBuildCache(TREE_SCOPE_DESCENDANTS, condition, request))
        count = min((_safe(lambda: found.Length, 0) or 0) if found else 0, CONTROLS_SCAN_LIMIT)
        candidates: list[tuple[int, int, Any, str, int, Rect]] = []
        for index in range(count):
            if time.monotonic() > deadline:
                break
            element = _safe(lambda index=index: found.GetElement(index))
            if element is None:
                continue
            r = _safe(lambda element=element: element.CachedBoundingRectangle)
            if r is None or r.right - r.left < 6 or r.bottom - r.top < 6:
                continue
            name = " ".join((_safe(lambda element=element: element.CachedName, "") or "").split())
            kind = _safe(lambda element=element: element.CachedControlType, 0) or 0
            rect = Rect.from_ltrb(r.left, r.top, r.right, r.bottom)
            candidates.append((control_score(name, steps), index, element, name, kind, rect))
        matched = sorted((c for c in candidates if c[0] > 0), key=lambda c: (-c[0], c[1]))
        chosen, cap = (matched, limit) if matched else ([c for c in candidates if c[3]], fallback_limit)
        places: list[PlaceTarget] = []
        for _score, _index, element, name, kind, rect in chosen:
            if len(places) >= cap:
                break
            cx, cy = rect.center
            if win32.root_window_at(cx, cy, see_through) != window.hwnd:
                continue  # covered by another window
            if any(rect == other for other in taken or []) or any(
                name == place.name and (rect.intersected(place.rect) in (rect, place.rect)) for place in places
            ):
                continue  # a field's own box, or the same control twice (a link inside a list item)
            token = 0
            if register:
                self._next_token += 1
                token = self._next_token
                self._places[token] = element
                self._place_specs[token] = PlaceSpec(window.hwnd, app, "control", kind, name, rect)
            places.append(
                PlaceTarget(
                    "control", CONTROL_TYPES.get(kind, "Button"), name, rect, window.hwnd, app, window.title, token=token
                )
            )
        return places

    # ---- what a computer-use step can act on ---------------------------------------------------------------------

    def _list_elements(self, windows: list[int], see_through: frozenset[int]) -> list[PlaceTarget]:
        self._places.clear()
        self._place_editors.clear()
        self._place_specs.clear()
        self._refind_failed.clear()
        wanted = set(windows)
        found = [w for w in win32.top_level_windows() if w.hwnd in wanted]  # the one in front first
        condition = self._editable_condition()
        focused = _safe(lambda: self._uia.GetFocusedElement())
        deadline = time.monotonic() + AGENT_BUDGET_S
        fields: list[PlaceTarget] = []
        controls: list[PlaceTarget] = []
        for window in found:
            if time.monotonic() >= deadline:
                break
            app = win32.process_name(window.pid)
            root = self._window_root(window.hwnd, app)
            if root is None and is_browser(app):  # a browser's pop-up (a menu, a drop-down list) has no page in it
                root = _safe(lambda window=window: self._uia.ElementFromHandle(window.hwnd))
            if root is None:
                continue
            fields += self._window_places(
                window, app, root, condition, focused, AGENT_FIELDS - len(fields), deadline, see_through
            )
            taken = [place.rect for place in fields]
            controls += self._agent_controls(
                window, app, root, AGENT_CONTROLS - len(controls), deadline, see_through, taken
            )
        return fields + controls

    def _agent_controls(
        self,
        window: win32.WindowInfo,
        app: str,
        root: Any,
        limit: int,
        deadline: float,
        see_through: frozenset[int],
        taken: list[Rect],
    ) -> list[PlaceTarget]:
        """The controls on show in a window, in the order the app lists them, with their state."""
        if limit <= 0:
            return []
        uia = self._uia
        request = uia.CreateCacheRequest()
        for prop in (
            UIA_NAME_PROPERTY, UIA_CONTROL_TYPE_PROPERTY, UIA_BOUNDING_RECTANGLE_PROPERTY, UIA_CLASS_NAME_PROPERTY,
            UIA_IS_ENABLED_PROPERTY, UIA_VALUE_PROPERTY, UIA_TOGGLE_STATE_PROPERTY,
            UIA_SELECTION_ITEM_IS_SELECTED_PROPERTY, UIA_EXPAND_COLLAPSE_STATE_PROPERTY,
            UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY, UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY,
            UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY,
        ):
            request.AddProperty(prop)
        condition = self._clickable_condition(AGENT_CLICKABLE_TYPES)
        found = _safe(lambda: root.FindAllBuildCache(TREE_SCOPE_DESCENDANTS, condition, request))
        count = min((_safe(lambda: found.Length, 0) or 0) if found else 0, CONTROLS_SCAN_LIMIT)
        places: list[PlaceTarget] = []
        for index in range(count):
            if len(places) >= limit or time.monotonic() > deadline:
                break
            element = _safe(lambda index=index: found.GetElement(index))
            if element is None:
                continue
            r = _safe(lambda element=element: element.CachedBoundingRectangle)
            if r is None or r.right - r.left < 6 or r.bottom - r.top < 6:
                continue
            rect = Rect.from_ltrb(r.left, r.top, r.right, r.bottom)
            if any(rect == other for other in taken):
                continue  # a field's own box
            if win32.root_window_at(*rect.center, see_through) != window.hwnd:
                continue  # covered by another window
            name = " ".join((_safe(lambda element=element: element.CachedName, "") or "").split())
            if any(name == place.name and rect.intersected(place.rect) in (rect, place.rect) for place in places):
                continue  # the same control twice (a link inside a list item)
            kind = _safe(lambda element=element: element.CachedControlType, 0) or 0

            def cached(prop: int, element: Any = element) -> Any:
                return _safe(lambda: element.GetCachedPropertyValue(prop))

            def supports(pattern_available: int, prop: int) -> Any:
                # Chromium answers every control's toggle state ("mixed" for a plain button): only ask controls that
                # really have the pattern.
                return cached(prop) if cached(pattern_available) is True else None

            value = cached(UIA_VALUE_PROPERTY)
            value = " ".join(value.split())[:120] if isinstance(value, str) and kind in (50003, 50005) else ""
            class_name = cached(UIA_CLASS_NAME_PROPERTY)
            token = self._register_place(element, PlaceSpec(window.hwnd, app, "control", kind, name, rect))
            places.append(
                PlaceTarget(
                    "control", CONTROL_TYPES.get(kind, "Button"), name, rect, window.hwnd, app, window.title,
                    value=value, token=token, class_name=class_name if isinstance(class_name, str) else "",
                    state=control_state(
                        kind,
                        enabled=cached(UIA_IS_ENABLED_PROPERTY),
                        toggle=supports(UIA_IS_TOGGLE_PATTERN_AVAILABLE_PROPERTY, UIA_TOGGLE_STATE_PROPERTY),
                        selected=supports(
                            UIA_IS_SELECTION_ITEM_PATTERN_AVAILABLE_PROPERTY, UIA_SELECTION_ITEM_IS_SELECTED_PROPERTY
                        ),
                        expanded=supports(
                            UIA_IS_EXPAND_COLLAPSE_PATTERN_AVAILABLE_PROPERTY, UIA_EXPAND_COLLAPSE_STATE_PROPERTY
                        ),
                    ),
                )
            )
        return places

    def _register_place(self, element: Any, spec: PlaceSpec) -> int:
        self._next_token += 1
        self._places[self._next_token] = element
        self._place_specs[self._next_token] = spec
        return self._next_token

    def _focused_element(self) -> FocusedElement | None:
        element = _safe(lambda: self._uia.GetFocusedElement())
        if element is None:
            return None
        editable = self._field_state(element) == "editable"
        return FocusedElement(
            name=" ".join((_safe(lambda: element.CurrentName, "") or "").split())[:200],
            control_type=CONTROL_TYPES.get(_safe(lambda: element.CurrentControlType, 0), "Element"),
            class_name=_safe(lambda: element.CurrentClassName, "") or "",
            editable=editable,
            password=bool(_safe(lambda: element.CurrentIsPassword, False)),
            multiline=editable and self._multiline(element, self._rect(element)),
            pid=_safe(lambda: element.CurrentProcessId, 0) or 0,
            in_page=self._inside_document(element, _safe(lambda: self._uia.GetRootElement())),
        )

    def _window_text(self, hwnd: int, max_chars: int) -> str:
        if is_browser(win32.process_name(win32.window_pid(hwnd))):
            page = self._read_page(hwnd, max_chars)
            if page is not None:
                return page.text
        root = _safe(lambda: self._uia.ElementFromHandle(hwnd))
        return tidy_text(self._visible_text(root, max_chars, 2.0))[:max_chars] if root is not None else ""

    @staticmethod
    def _find_all(root: Any, condition: Any, *, retry: bool = False) -> Any:
        found = _safe(lambda: root.FindAll(TREE_SCOPE_DESCENDANTS, condition))
        if retry and not ((_safe(lambda: found.Length, 0) or 0) if found else 0):
            time.sleep(0.3)  # Chromium builds its accessibility tree on the first request
            found = _safe(lambda: root.FindAll(TREE_SCOPE_DESCENDANTS, condition))
        return found

    def _adopt_place(self, token: int) -> FieldInfo | None:
        element = self._places.get(token)
        editor = self._place_editors.get(token)
        stale = element is None or self._rect(element) is None or (editor is not None and self._rect(editor) is None)
        if stale:
            found = self._refind_place(token)  # the page rebuilt it (or it's gone)
            if found is None:
                return None
            element, editor = found
        rect = self._rect(editor if editor is not None else element)
        if rect is None:
            return None
        return self._field_info(element, *rect.center, 2500, editor=editor)

    def _place_rect(self, token: int) -> Rect | None:
        element = self._place_editors.get(token) or self._places.get(token)
        own = self._places.get(token)
        if element is None or own is None:
            return None
        if self._rect(own) is None:  # gone from the page: look for its new self (now and then, not on every tick)
            failed_at = self._refind_failed.get(token)
            if failed_at is not None and time.monotonic() - failed_at < REFIND_RETRY_S:
                return None
            found = self._refind_place(token)
            if found is None:
                self._refind_failed[token] = time.monotonic()
                return None
            element = found[1] if found[1] is not None else found[0]
        if _safe(lambda: element.CurrentIsOffscreen, True):
            return None
        rect = self._rect(element)
        spec = self._place_specs.get(token)
        if rect is not None and spec is not None:
            spec.rect = rect  # follow it as it moves: a rebuilt place is looked for where it was last
        return rect

    def _refind_place(self, token: int) -> tuple[Any, Any] | None:
        """A listed place whose element went stale (pages often rebuild their boxes): the one element with the same
        kind and name near where it was, now (element, code-editor area); registered under the same token. None when
        there's nothing to tell it by (no name), or more than one candidate: then it's never a guess."""
        spec = self._place_specs.get(token)
        if spec is None or not spec.name or not win32.is_window(spec.hwnd):
            return None
        root = self._window_root(spec.hwnd, spec.app)
        if root is None:
            return None
        if spec.kind == "field":
            condition = self._editable_condition()
        else:
            condition = self._clickable_condition((spec.control_type,))
        found = self._find_all(root, condition)
        count = min((_safe(lambda: found.Length, 0) or 0) if found else 0, CONTROLS_SCAN_LIMIT)
        deadline = time.monotonic() + REFIND_BUDGET_S
        matches: list[tuple[Any, Any]] = []
        cx, cy = spec.rect.center
        for index in range(count):
            if time.monotonic() > deadline:
                return None
            element = _safe(lambda index=index: found.GetElement(index))
            if element is None:
                continue
            editor = None
            if spec.kind == "field":
                if self._field_state(element) != "editable":
                    continue
                editor = self._editor_area(element)
                if (editor is not None) != spec.editor:
                    continue
                name = self._place_name(element)
            else:
                name = " ".join((_safe(lambda element=element: element.CurrentName, "") or "").split())
            if name != spec.name:
                continue
            rect = self._rect(editor if editor is not None else element)
            if rect is None:
                continue
            x, y = rect.center
            if math.hypot(x - cx, y - cy) < REFIND_MAX_PX:
                matches.append((element, editor))
        if len(matches) != 1:
            return None
        element, editor = matches[0]
        self._places[token] = element
        if editor is not None:
            self._place_editors[token] = editor
        else:
            self._place_editors.pop(token, None)
        self._refind_failed.pop(token, None)
        log.info("Found the place again after the page rebuilt it")
        return element, editor

    # ---- browser tabs -------------------------------------------------------------------------------------

    def _list_tabs(self, windows: list[tuple[int, str, bool]]) -> list[BrowserTab]:
        uia = self._uia
        self._tabs.clear()
        condition = uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, TAB_ITEM)
        tabs: list[BrowserTab] = []
        for number, (hwnd, app, minimized) in enumerate(windows, 1):
            root = _safe(lambda hwnd=hwnd: uia.ElementFromHandle(hwnd))
            if root is None:
                continue
            items = self._browser_tabs(root, condition)
            if not items:  # no tab strip, e.g. an app window: its page is the only one
                self._next_token += 1
                self._tabs[self._next_token] = (None, hwnd)
                tabs.append(BrowserTab(self._next_token, hwnd, app, win32.window_title(hwnd), True, number, minimized))
                continue
            for item in items[: MAX_TABS - len(tabs)]:
                self._next_token += 1
                self._tabs[self._next_token] = (item, hwnd)
                title = tab_title(_safe(lambda item=item: item.CurrentName, "") or "")
                selected = bool(_safe(lambda item=item: item.GetCurrentPropertyValue(UIA_SELECTION_ITEM_IS_SELECTED_PROPERTY), False))
                tabs.append(BrowserTab(self._next_token, hwnd, app, title, selected, number, minimized))
        return tabs

    def _browser_tabs(self, root: Any, condition: Any) -> list[Any]:
        """The browser's own tabs, not the tabs inside web pages."""
        deadline = time.monotonic() + 1.5
        while True:
            found = _safe(lambda: root.FindAll(TREE_SCOPE_DESCENDANTS, condition))
            count = (_safe(lambda found=found: found.Length, 0) or 0) if found else 0
            if count or time.monotonic() > deadline:
                break
            time.sleep(0.25)  # Chromium builds its accessibility tree on the first request
        items = []
        for index in range(min(count, 200)):
            item = _safe(lambda index=index, found=found: found.GetElement(index))
            if item is None or not (_safe(lambda item=item: item.CurrentName, "") or "").strip():
                continue
            if not self._inside_document(item, root):
                items.append(item)
        return items

    def _inside_document(self, element: Any, root: Any) -> bool:
        walker = self._uia.ControlViewWalker
        current = element
        for _ in range(40):
            parent = _safe(lambda current=current: walker.GetParentElement(current))
            if parent is None or _safe(lambda parent=parent: self._uia.CompareElements(parent, root), True):
                return False
            if _safe(lambda parent=parent: parent.CurrentControlType, 0) == DOCUMENT:
                return True
            current = parent
        return False

    def _read_tab(self, token: int, max_chars: int) -> PageText | None:
        entry = self._tabs.get(token)
        if entry is None:
            return None
        item, hwnd = entry
        if item is None or _safe(lambda: item.GetCurrentPropertyValue(UIA_SELECTION_ITEM_IS_SELECTED_PROPERTY), False):
            return self._read_page(hwnd, max_chars)
        root = _safe(lambda: self._uia.ElementFromHandle(hwnd))
        if root is None:
            return None
        condition = self._uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, TAB_ITEM)
        previous = next(
            (tab for tab in self._browser_tabs(root, condition)
             if _safe(lambda tab=tab: tab.GetCurrentPropertyValue(UIA_SELECTION_ITEM_IS_SELECTED_PROPERTY), False)),
            None,
        )
        documents = self._uia.CreatePropertyCondition(UIA_CONTROL_TYPE_PROPERTY, DOCUMENT)
        before = self._main_document(_safe(lambda: root.FindAll(TREE_SCOPE_DESCENDANTS, documents)))
        if not self._select_tab(item):
            return None
        try:
            deadline = time.monotonic() + TAB_SWITCH_WAIT_S
            while time.monotonic() < deadline:  # until the window shows the other page
                time.sleep(0.2)
                now = self._main_document(_safe(lambda: root.FindAll(TREE_SCOPE_DESCENDANTS, documents)))
                if now is not None and (before is None or not _safe(lambda now=now: self._uia.CompareElements(now, before), False)):
                    break
            page = self._read_page(hwnd, max_chars)
            for _ in range(3):  # a page that was asleep is still filling in
                time.sleep(0.4)
                again = self._read_page(hwnd, max_chars)
                if again is None or page is not None and len(again.text) <= len(page.text) * 1.02:
                    break
                page = again
            return page
        finally:
            if previous is not None:
                self._select_tab(previous)

    def _select_tab(self, item: Any) -> bool:
        mod = self._mod
        for pattern_id, interface, action in (
            (UIA_SELECTION_ITEM_PATTERN, mod.IUIAutomationSelectionItemPattern, "Select"),
            (UIA_INVOKE_PATTERN, mod.IUIAutomationInvokePattern, "Invoke"),
            (UIA_LEGACY_PATTERN, mod.IUIAutomationLegacyIAccessiblePattern, "DoDefaultAction"),
        ):
            pattern = _safe(lambda pattern_id=pattern_id: item.GetCurrentPattern(pattern_id))
            typed = _safe(lambda pattern=pattern, interface=interface: pattern.QueryInterface(interface)) if pattern else None
            if typed is not None and _safe(lambda typed=typed, action=action: (getattr(typed, action)(), True)[1], False):
                return True
        return False
