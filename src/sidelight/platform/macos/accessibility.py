"""The macOS Accessibility API, doing for Sidelight what UI Automation does on Windows: what's under the pointer,
the fields of a form, the buttons and links of a window, the text of a web page, browser tabs.

:class:`MacAccessibilityService` has the methods of :class:`sidelight.platform.uia.UIAutomationService` and returns
the same types. Every request runs on one worker thread and answers with a Future, so the GUI never waits on an app
that's slow to answer (each request also gives up after :data:`sidelight.platform.macos.ax.MESSAGING_TIMEOUT_S`).

Accessibility roles are reported with UI Automation's control-type names ("Edit", "Button", "Hyperlink", …), which
the rest of Sidelight understands. Secure text fields (passwords) are never listed and never filled. Browsers built
on Chromium (Chrome, Edge, Brave, Arc…) and Electron apps (VS Code, Slack…) only build their accessibility tree when
asked: the first look at one sets ``AXEnhancedUserInterface`` / ``AXManualAccessibility`` and waits a moment.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections.abc import Collection, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from sidelight.actions.steps import control_score
from sidelight.geometry import Rect
from sidelight.platform.apps import is_browser
from sidelight.platform.macos import ax
from sidelight.platform.macos import desktop as mac
from sidelight.platform.uia import (
    BrowserTab,
    FieldInfo,
    FocusedElement,
    PageText,
    PlaceSpec,
    PlaceTarget,
    PointedElement,
    UIElementInfo,
    control_state,
    editor_name,
    hides_its_text,
    is_terminal_input,
    tab_title,
    tidy_text,
)

log = logging.getLogger(__name__)

# Accessibility roles (and subroles) as UI Automation's control types.
ROLE_TYPES = {
    "AXButton": "Button", "AXMenuButton": "Button", "AXPopUpButton": "ComboBox", "AXComboBox": "ComboBox",
    "AXCheckBox": "CheckBox", "AXRadioButton": "RadioButton", "AXLink": "Hyperlink", "AXMenuItem": "MenuItem",
    "AXMenuBarItem": "MenuItem", "AXRow": "DataItem", "AXCell": "DataItem", "AXTextField": "Edit",
    "AXTextArea": "Edit", "AXStaticText": "Text", "AXHeading": "Text", "AXWebArea": "Document", "AXGroup": "Group",
    "AXScrollArea": "Pane", "AXSplitGroup": "Pane", "AXLayoutArea": "Pane", "AXWindow": "Window", "AXSheet": "Window",
    "AXDrawer": "Window", "AXImage": "Image", "AXSlider": "Slider", "AXIncrementor": "Spinner", "AXStepper": "Spinner",
    "AXList": "List", "AXTable": "DataGrid", "AXOutline": "Tree", "AXBrowser": "Tree", "AXToolbar": "ToolBar",
    "AXTabGroup": "Tab", "AXDisclosureTriangle": "Button", "AXProgressIndicator": "ProgressBar",
    "AXBusyIndicator": "ProgressBar", "AXMenu": "Menu", "AXMenuBar": "MenuBar", "AXColorWell": "Button",
    "AXScrollBar": "ScrollBar", "AXValueIndicator": "Thumb", "AXSplitter": "Separator", "AXApplication": "Window",
    "AXDateField": "Edit", "AXTimeField": "Edit",
}
SUBROLE_TYPES = {
    "AXTabButton": "TabItem", "AXOutlineRow": "TreeItem", "AXSwitch": "CheckBox", "AXToggle": "CheckBox",
    "AXSearchField": "Edit", "AXSecureTextField": "Edit",
}
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXDateField", "AXTimeField"}
SECURE = "AXSecureTextField"
# What a step may tell the user to click (Show where), and what a task can act on (Do it): as on Windows.
STEP_CONTROL_TYPES = {
    "Button", "CheckBox", "ComboBox", "Hyperlink", "ListItem", "MenuItem", "RadioButton", "TabItem", "TreeItem",
    "SplitButton",
}
AGENT_CONTROL_TYPES = STEP_CONTROL_TYPES | {"DataItem"}
NOT_TEXT_INPUTS = {"Calendar", "CheckBox", "RadioButton", "Slider"}
SELECTION_ITEMS = {"ListItem", "TreeItem", "DataItem"}
LEAF_TEXT_TYPES = {"Text", "Hyperlink", "Button", "ListItem", "MenuItem", "TreeItem", "DataItem", "TabItem"}
NOISE_ROLES = {"AXScrollBar", "AXValueIndicator", "AXGrowArea", "AXMenuBar"}
WINDOW_BUTTONS = {"AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton", "AXToolbarButton"}
SCROLLING_ROLES = {"AXScrollArea", "AXWebArea"}  # what they show is cut to their frame
CONTROL_WORDS_STATE_CHECKBOX = 50002  # control_state words a check box's toggle as "checked"
ATTRIBUTES = [
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPosition", "AXSize", "AXEnabled", "AXFocused",
    "AXPlaceholderValue", "AXHelp", "AXDOMClassList", "AXSelected", "AXExpanded", "AXChildren",
]
# Code editors on web pages and in Electron apps (Monaco, Ace, CodeMirror), as on Windows (see uia.py).
EDITOR_CLASSES = ("monaco-editor", "ace_editor", "cm-editor", "codemirror")
EDITOR_INPUT_CLASSES = ("inputarea", "native-edit-context", "ace_text-input", "cm-content")
CHROMIUM_BUNDLES = (
    "com.google.Chrome", "com.microsoft.edgemac", "com.brave.Browser", "com.vivaldi.Vivaldi", "com.operasoftware.Opera",
    "company.thebrowser.Browser", "org.chromium.Chromium",
)
WAKE_WAIT_S = 0.6  # Chromium and Electron build their accessibility tree when first asked
MULTILINE_MIN_HEIGHT = 60  # points
NEAREST_FIELD_PT = 120
MAX_PLACE_WINDOWS = 12
MAX_PLACE_FIELDS = 60
PLACES_PER_WINDOW = 30
PLACES_BUDGET_S = 4.0
MAX_PLACE_CONTROLS = 30
CONTROLS_PER_WINDOW = 12
CONTROLS_FALLBACK = 30
CONTROLS_BUDGET_S = 2.0
WALK_NODES = 3000  # elements looked at per window
AGENT_FIELDS = 60
AGENT_CONTROLS = 250
AGENT_BUDGET_S = 5.0
TEXT_NODES = 1500
PAGE_NODES = 20000
PAGE_WARMUP_S = 3.0
REFIND_MAX_PT = 300
REFIND_RETRY_S = 5.0
MAX_TABS = 80
TAB_SWITCH_WAIT_S = 6.0


@dataclass
class Seen:
    """What an element is, from one batched request."""

    node: ax.Node
    role: str = ""
    subrole: str = ""
    title: str = ""
    description: str = ""
    value: Any = None
    rect: Rect | None = None
    enabled: bool = True
    focused: bool = False
    placeholder: str = ""
    help: str = ""
    classes: str = ""
    selected: Any = None
    expanded: Any = None
    children: list = field(default_factory=list)

    @property
    def control_type(self) -> str:
        return SUBROLE_TYPES.get(self.subrole) or ROLE_TYPES.get(self.role, "Custom")

    @property
    def name(self) -> str:
        return " ".join((self.title or self.description or "").split())

    @property
    def text(self) -> str:
        return self.value if isinstance(self.value, str) else ""


def look(node: ax.Node) -> Seen:
    values = node.get_many(ATTRIBUTES)
    classes = values.get("AXDOMClassList")
    return Seen(
        node,
        role=str(values.get("AXRole") or ""),
        subrole=str(values.get("AXSubrole") or ""),
        title=str(values.get("AXTitle") or ""),
        description=str(values.get("AXDescription") or ""),
        value=values.get("AXValue"),
        rect=ax.frame_of(values.get("AXPosition"), values.get("AXSize")),
        enabled=values.get("AXEnabled", True) is not False,
        focused=values.get("AXFocused") is True,
        placeholder=str(values.get("AXPlaceholderValue") or ""),
        help=str(values.get("AXHelp") or ""),
        classes=" ".join(str(c) for c in classes) if isinstance(classes, list) else str(classes or ""),
        selected=values.get("AXSelected"),
        expanded=values.get("AXExpanded"),
        children=[c for c in values.get("AXChildren") or [] if isinstance(c, ax.Node)],
    )


def field_state(seen: Seen) -> str:
    """"editable", "locked" (a text box the user can't type into: disabled or read-only) or "" (not a text box)."""
    if seen.role not in TEXT_ROLES:
        return ""
    if not seen.enabled:
        return "locked"
    return "editable" if seen.node.settable("AXValue") else "locked"


def toggle_of(seen: Seen) -> int | None:
    """A check box's or switch's state as UI Automation counts it: 0 off, 1 on, 2 mixed."""
    if seen.control_type not in ("CheckBox", "RadioButton") or not isinstance(seen.value, int):
        return None  # (True and False count as 1 and 0)
    value = int(seen.value)
    return value if value in (0, 1, 2) else None


def state_of(seen: Seen) -> str:
    """How a control is set, in words: "checked", "selected, expanded", "disabled"…"""
    kind = CONTROL_WORDS_STATE_CHECKBOX if seen.control_type == "CheckBox" else 0
    return control_state(
        kind,
        enabled=False if not seen.enabled else None,
        toggle=toggle_of(seen),
        selected=True if seen.selected is True and seen.control_type in SELECTION_ITEMS | {"TabItem"} else None,
        expanded=(1 if seen.expanded else 0) if isinstance(seen.expanded, bool) else None,
    )


def utf16_length(text: str) -> int:
    """A text's length as the Accessibility API counts it (UTF-16 units)."""
    return len(text.encode("utf-16-le")) // 2


class MacAccessibilityService:
    """See :class:`sidelight.platform.uia.UIAutomationService`: the same requests, answered from the macOS
    Accessibility API."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sidelight-ax")
        self._fields: dict[int, ax.Node] = {}
        self._field_editors: dict[int, ax.Node] = {}
        self._next_token = 0
        self._places: dict[int, ax.Node] = {}
        self._place_editors: dict[int, ax.Node] = {}
        self._place_specs: dict[int, PlaceSpec] = {}
        self._refind_failed: dict[int, float] = {}
        self._tabs: dict[int, tuple[ax.Node | None, int]] = {}
        self._woken: set[int] = set()

    # ---- the requests (each answers with a Future) -----------------------------------------------------------------

    def inspect(
        self,
        x: int,
        y: int,
        *,
        min_size: tuple[int, int] = (240, 80),
        max_text_chars: int = 4000,
        text_budget_s: float = 1.2,
    ) -> Future:
        return self._executor.submit(self._inspect, x, y, min_size, max_text_chars, text_budget_s)

    def read_page(self, hwnd: int, max_chars: int = 60000) -> Future:
        return self._executor.submit(self._read_page, hwnd, max_chars)

    def inspect_field(self, x: int, y: int, max_context_chars: int = 2500) -> Future:
        return self._executor.submit(self._inspect_field, x, y, max_context_chars)

    def prepare_fill(self, token: int, select_all: bool, insert: bool = False) -> Future:
        return self._executor.submit(self._prepare_fill, token, select_all, insert)

    def set_field_value(self, token: int, text: str) -> Future:
        return self._executor.submit(self._set_field_value, token, text)

    def field_value(self, token: int) -> Future:
        return self._executor.submit(self._field_value, token)

    def list_places(self, exclude_pid: int, windows: list[int] | None = None, steps: Sequence[str] = ()) -> Future:
        return self._executor.submit(self._list_places, exclude_pid, windows, frozenset(), True, tuple(steps))

    def field_outlines(self, exclude_pid: int, see_through: Collection[int] = ()) -> Future:
        return self._executor.submit(self._list_places, exclude_pid, None, frozenset(see_through), False)

    def adopt_place(self, token: int) -> Future:
        return self._executor.submit(self._adopt_place, token)

    def place_rect(self, token: int) -> Future:
        return self._executor.submit(self._place_rect, token)

    def click_target(self, token: int, point: tuple[int, int] | None = None) -> Future:
        return self._executor.submit(self._click_target, token, point)

    def element_at(self, x: int, y: int, see_through: Collection[int] = ()) -> Future:
        return self._executor.submit(self._element_at, x, y, frozenset(see_through))

    def list_tabs(self, windows: list[tuple[int, str, bool]]) -> Future:
        return self._executor.submit(self._list_tabs, windows)

    def read_tab(self, token: int, max_chars: int = 60000) -> Future:
        return self._executor.submit(self._read_tab, token, max_chars)

    def list_elements(self, windows: list[int], see_through: Collection[int] = ()) -> Future:
        return self._executor.submit(self._list_elements, list(windows), frozenset(see_through))

    def focused_element(self) -> Future:
        return self._executor.submit(self._focused_element)

    def window_text(self, hwnd: int, max_chars: int = 8000) -> Future:
        return self._executor.submit(self._window_text, hwnd, max_chars)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ---- helpers (worker thread) ------------------------------------------------------------------------------------

    def _register(self, registry: dict[int, ax.Node], node: ax.Node) -> int:
        self._next_token += 1
        registry[self._next_token] = node
        return self._next_token

    @staticmethod
    def _chain(node: ax.Node, limit: int = 64) -> list[ax.Node]:
        """``node`` and its ancestors, up to (not including) the app."""
        chain = [node]
        for _ in range(limit):
            parent = chain[-1].parent()
            if parent is None or parent.get("AXRole") == "AXApplication":
                break
            chain.append(parent)
        return chain

    @staticmethod
    def _within(inner: ax.Node | None, outer: ax.Node) -> bool:
        """Whether ``inner`` is ``outer`` or inside it."""
        current = inner
        for _ in range(48):
            if current is None:
                return False
            if current == outer:
                return True
            current = current.parent()
        return False

    @staticmethod
    def _inside_document(node: ax.Node) -> bool:
        """Inside a web page (not a browser's own address bar or toolbar)."""
        current = node.parent()
        for _ in range(48):
            if current is None:
                return False
            role = current.get("AXRole")
            if role == "AXWebArea":
                return True
            if role in ("AXWindow", "AXApplication"):
                return False
            current = current.parent()
        return False

    @staticmethod
    def _app_at(x: int, y: int, see_through: frozenset[int] = frozenset()) -> int:
        """The app whose window shows at (x, y), from Quartz (no Accessibility request); 0 for none, or for Sidelight
        itself (its own windows are never asked off the main thread, see :func:`ax.element_at`)."""
        pid = mac.window_pid(mac.root_window_at(x, y, see_through))
        return 0 if pid == os.getpid() else pid

    def _wake(self, pid: int) -> bool:
        """Ask a Chromium browser or an Electron app to build its accessibility tree; whether it was asked now."""
        if pid in self._woken or pid == os.getpid():
            return False
        self._woken.add(pid)
        app = ax.application(pid)
        bundle = ""
        running = mac._running_app(pid)
        if running is not None:
            bundle = str(running.bundleIdentifier() or "")
        app.set("AXManualAccessibility", True)  # Electron
        if bundle.startswith(CHROMIUM_BUNDLES):
            app.set("AXEnhancedUserInterface", True)  # Chromium browsers
        return True

    def _window_node(self, hwnd: int) -> ax.Node | None:
        window = mac._info(hwnd)
        return mac._ax_window(window) if window is not None else None

    def _web_area(self, window: ax.Node, pid: int) -> ax.Node | None:
        """The page a browser window shows: its largest web area."""
        for attempt in range(2):
            best, best_area, seen = None, 0, 0
            queue = [window]
            while queue and seen < 1500:
                node = queue.pop(0)
                seen += 1
                element = look(node)
                if element.role == "AXWebArea":
                    area = element.rect.area if element.rect is not None else 0
                    if area > best_area:
                        best, best_area = node, area
                    continue  # its frames are inside it
                queue.extend(element.children)
            if best is not None or attempt or not self._wake(pid):
                return best
            time.sleep(WAKE_WAIT_S)
        return None

    def _window_root(self, hwnd: int, app: str) -> ax.Node | None:
        """Where to look in a window: the page itself in a browser (never its address bar or toolbars)."""
        window = self._window_node(hwnd)
        if window is None or not is_browser(app):
            return window
        return self._web_area(window, mac.window_pid(hwnd))

    def _editor_area(self, node: ax.Node, seen: Seen | None = None) -> ax.Node | None:
        """The visible area of the code editor ``node`` is the hidden input of, or None."""
        seen = seen or look(node)
        classes = seen.classes.lower()
        tiny = seen.rect is None or seen.rect.w < 16 or seen.rect.h < 10
        if not tiny and not any(marker in classes for marker in EDITOR_INPUT_CLASSES):
            return None
        current = node
        for _ in range(6):
            current = current.parent()
            if current is None:
                return None
            area = look(current)
            if any(marker in area.classes.lower() for marker in EDITOR_CLASSES):
                return current if area.rect is not None and area.rect.w >= 60 and area.rect.h >= 24 else None
        return None

    def _editor_input(self, area: ax.Node) -> ax.Node | None:
        """The writable hidden input of a code editor."""
        stack, seen_count = list(reversed(look(area).children)), 0
        while stack and seen_count < 400:
            node = stack.pop()
            seen_count += 1
            element = look(node)
            if field_state(element) == "editable":
                return node
            stack.extend(reversed(element.children))
        return None

    def _label(self, seen: Seen) -> str:
        """A field's label: its title, description or the text of the element that labels it."""
        if seen.name:
            return seen.name
        label = seen.node.get("AXTitleUIElement")
        if isinstance(label, ax.Node):
            labelled = look(label)
            return " ".join((labelled.title or labelled.text or labelled.description).split())
        return ""

    def _multiline(self, seen: Seen) -> bool:
        if is_terminal_input(seen.classes, seen.name):
            return False  # a line break would run the line
        if seen.role == "AXTextArea":
            return True
        if seen.role == "AXTextField":
            return False
        return seen.rect is not None and seen.rect.h >= MULTILINE_MIN_HEIGHT

    def _descendant_text(self, root: ax.Node, max_chars: int, budget: float, max_nodes: int = TEXT_NODES) -> str:
        """The text below ``root`` in reading order, within a time and size budget."""
        deadline = time.monotonic() + budget
        first = look(root)
        lines: list[str] = []
        total, visited, last = 0, 0, first.name
        stack = list(reversed(first.children))
        while stack and visited < max_nodes and total < max_chars and time.monotonic() < deadline:
            node = stack.pop()
            visited += 1
            seen = look(node)
            if seen.role in NOISE_ROLES or seen.subrole in WINDOW_BUTTONS:
                continue
            if seen.role == "AXStaticText":
                text = seen.text or seen.name
            elif seen.role in TEXT_ROLES:
                value = seen.text.strip() if seen.subrole != SECURE else ""
                label = self._label(seen) if not seen.name else seen.name
                text = f"{label}: {value}" if label and value and label != value else (value or label)
            elif seen.role in ("AXImage", "AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXMenuItem"):
                text = seen.name if not seen.children else ""
            else:
                text = seen.title if seen.title and not seen.children else ""
            text = " ".join(text.split())[:500]
            if text and text != last:
                lines.append(text)
                total += len(text) + 1
                last = text
            stack.extend(reversed(seen.children))
        return "\n".join(lines)[:max_chars]

    # ---- what's under the pointer ------------------------------------------------------------------------------------

    def _info(self, seen: Seen, pid: int) -> UIElementInfo:
        value = seen.text if seen.subrole != SECURE else ""
        return UIElementInfo(seen.name, seen.control_type, seen.classes or seen.role, seen.rect, value[:2000], pid)

    def _inspect(self, x: int, y: int, min_size: tuple[int, int], max_chars: int, budget: float) -> PointedElement:
        app = self._app_at(x, y)
        leaf = ax.element_at(x, y, app) if app else None
        if leaf is None:
            raise LookupError("No accessibility element at the pointer (is Sidelight allowed in Accessibility?)")
        pid = leaf.pid()
        if pid and self._wake(pid) and look(leaf).role in ("AXWindow", "AXGroup"):
            time.sleep(WAKE_WAIT_S)  # a Chromium or Electron window builds its tree on first use
            leaf = ax.element_at(x, y, app) or leaf
        chain = self._chain(leaf)
        seen = [look(node) for node in chain]
        infos = [self._info(element, pid) for element in seen]
        min_w, min_h = min_size
        target_index = next(
            (i for i, info in enumerate(infos) if info.rect and info.rect.w >= min_w and info.rect.h >= min_h),
            len(chain) - 1,
        )
        text_at_point = self._text_at_point(seen[: target_index + 1], x, y)
        if not text_at_point and infos[0].control_type in LEAF_TEXT_TYPES:
            text_at_point = infos[0].name or infos[0].value
        visible_text = self._descendant_text(chain[target_index], max_chars, budget) or seen[target_index].text
        return PointedElement(
            point=(x, y),
            leaf=infos[0],
            target=infos[target_index],
            path=[info.label() for info in reversed(infos[target_index:])],
            text_at_point=" ".join(text_at_point.split())[:1000],
            visible_text=visible_text.strip()[:max_chars],
        )

    @staticmethod
    def _text_at_point(chain: list[Seen], x: int, y: int) -> str:
        """The line of text under the pointer, from the first text element that can say where its lines are."""
        for element in chain[:4]:
            if element.role not in TEXT_ROLES and element.role not in ("AXStaticText", "AXWebArea"):
                continue
            index = element.node.param("AXRangeForPosition", (float(x), float(y)))
            if not isinstance(index, tuple):
                continue
            line = element.node.param("AXLineForIndex", index[0])
            if isinstance(line, int):
                line_range = element.node.param("AXRangeForLine", line)
                text = element.node.param("AXStringForRange", line_range) if isinstance(line_range, tuple) else None
                if isinstance(text, str) and len(text.strip()) >= 3:
                    return text.strip()
            if element.role == "AXStaticText" and element.text:
                return element.text
        return ""

    # ---- web pages ---------------------------------------------------------------------------------------------------

    def _read_page(self, hwnd: int, max_chars: int) -> PageText | None:
        window = self._window_node(hwnd)
        if window is None:
            return None
        pid = mac.window_pid(hwnd)
        deadline = time.monotonic() + PAGE_WARMUP_S
        page = self._web_area(window, pid)
        while page is None and time.monotonic() < deadline:
            time.sleep(0.25)
            page = self._web_area(window, pid)
        if page is None:
            return None
        values = page.get_many(["AXTitle", "AXDescription", "AXURL"])
        title = str(values.get("AXTitle") or values.get("AXDescription") or mac.window_title(hwnd) or "").strip()
        url = str(values.get("AXURL") or "").strip()
        if "://" not in url[:16] and not url.startswith(("about:", "edge:", "chrome:", "file:")):
            url = ""
        raw = self._descendant_text(page, max_chars + 1, 4.0, PAGE_NODES)
        return PageText(title, url, tidy_text(raw)[:max_chars], truncated=len(raw) > max_chars)

    # ---- form fields -------------------------------------------------------------------------------------------------

    def _inspect_field(self, x: int, y: int, max_chars: int) -> FieldInfo | None:
        app = self._app_at(x, y)
        leaf = ax.element_at(x, y, app) if app else None
        if leaf is None:
            return None
        pid = leaf.pid()
        if pid and self._wake(pid) and look(leaf).role in ("AXWindow", "AXGroup"):
            time.sleep(WAKE_WAIT_S)
            leaf = ax.element_at(x, y, app) or leaf
        chain = self._chain(leaf, 10)
        seen = [look(node) for node in chain]
        for element in seen[:8]:
            if field_state(element):  # a locked field is reported too: the filler refuses it
                editor = self._editor_area(element.node, element)
                return self._field_info(element, x, y, max_chars, editor=editor)
            if any(marker in element.classes.lower() for marker in EDITOR_CLASSES):  # the text of a code editor
                hidden = self._editor_input(element.node)
                if hidden is not None:
                    return self._field_info(look(hidden), x, y, max_chars, editor=element.node)
        types = [element.control_type for element in seen[:2]]
        if types[0] in NOT_TEXT_INPUTS | SELECTION_ITEMS or (len(types) > 1 and types[1] in NOT_TEXT_INPUTS):
            return None  # a check box, slider or list item: not a text field, nor the label of one
        nearest = self._nearest_field(chain, x, y)  # e.g. pointing at a field's label
        return self._field_info(nearest, x, y, max_chars) if nearest is not None else None

    def _nearest_field(self, chain: list[ax.Node], x: int, y: int) -> Seen | None:
        """The text box closest to the pointer (locked ones too: pointing at a read-only field's label must refuse,
        not fill its neighbour)."""
        for container in chain[1:5]:  # one level wider at a time
            best, best_distance = None, float(NEAREST_FIELD_PT)
            stack, visited = list(look(container).children), 0
            while stack and visited < 300:
                node = stack.pop()
                visited += 1
                element = look(node)
                if field_state(element) and element.rect is not None:
                    r = element.rect
                    distance = math.hypot(max(r.x - x, 0, x - r.right), max(r.y - y, 0, y - r.bottom))
                    if distance < best_distance:
                        best, best_distance = element, distance
                    continue
                stack.extend(element.children)
            if best is not None:
                return best
        return None

    def _field_info(self, seen: Seen, x: int, y: int, max_chars: int, *, editor: ax.Node | None = None) -> FieldInfo:
        token = self._register(self._fields, seen.node)
        if editor is not None:
            self._field_editors[token] = editor
        for stale in sorted(self._fields)[:-8]:
            del self._fields[stale]
            self._field_editors.pop(stale, None)
        name = self._label(seen)
        rect = seen.rect
        readable = True
        if editor is not None:
            readable = not hides_its_text(name)
            value = self._editor_text(editor, seen, 4000, 0.6) if readable else ""
            name = editor_name(name)
            rect = editor.frame() or rect
        else:
            value = seen.text if seen.subrole != SECURE else ""
        return FieldInfo(
            point=(x, y),
            name=name or ("Code editor" if editor is not None else ""),
            control_type="Code editor" if editor is not None else seen.control_type,
            value=value,
            hint=" ".join((seen.placeholder or seen.help).split()),
            rect=rect,
            multiline=editor is not None or self._multiline(seen),
            is_password=seen.subrole == SECURE,
            read_only=field_state(seen) != "editable",
            pid=seen.node.pid(),
            context=self._form_context(editor if editor is not None else seen.node, max_chars),
            token=token,
            editor=editor is not None,
            readable=readable,
            class_name=seen.classes or seen.role,
            in_page=self._inside_document(seen.node),
        )

    def _editor_text(self, editor: ax.Node, field_input: Seen | None, max_chars: int, budget: float) -> str:
        label = " ".join(field_input.name.split())[:500] if field_input is not None else ""
        text = self._descendant_text(editor, max_chars, budget)
        return "\n".join(line for line in text.splitlines() if line != label) if label else text

    def _form_context(self, node: ax.Node, max_chars: int) -> str:
        """The text of the form around a field: labels, headings, other fields."""
        container = node
        for _ in range(6):
            parent = container.parent()
            if parent is None or parent.get("AXRole") == "AXApplication":
                break
            container = parent
            rect = container.frame()
            if rect is not None and rect.w >= 500 and rect.h >= 220:
                break
        return self._descendant_text(container, max_chars, 1.0)

    def _has_focus(self, node: ax.Node) -> bool:
        return self._within(ax.focused(), node)

    def _prepare_fill(self, token: int, select_all: bool, insert: bool = False) -> dict[str, bool]:
        node = self._fields.get(token)
        if node is None:
            return {"focused": False, "selected": False}
        clicked_into = insert and self._has_focus(node)  # the user put the caret there before clicking Put
        node.set("AXFocused", True)
        time.sleep(0.12)
        focused = self._has_focus(node)
        if token in self._field_editors:
            # The editor's own ⌘A (sent with the paste) and ⌘↓ do it right; its hidden input isn't its text.
            return {"focused": focused, "selected": False, "to_end": focused and insert and not clicked_into}
        selected = False
        if focused and (select_all or insert):
            value = node.get("AXValue", "")
            length = node.get("AXNumberOfCharacters")
            length = length if isinstance(length, int) else utf16_length(value if isinstance(value, str) else "")
            if select_all:
                selected = node.set("AXSelectedTextRange", (0, length))
            elif not clicked_into:
                node.set("AXSelectedTextRange", (length, 0))  # the caret after the text: an insert goes at the end
        return {"focused": focused, "selected": selected}

    def _set_field_value(self, token: int, text: str) -> bool:
        if token in self._field_editors:
            return False  # a code editor's hidden input isn't its text: setting it would garble the editor
        node = self._fields.get(token)
        if node is None or look(node).subrole == SECURE:
            return False
        return node.set("AXValue", text)

    def _field_value(self, token: int) -> str:
        editor = self._field_editors.get(token)
        node = self._fields.get(token)
        if editor is not None:
            return self._editor_text(editor, look(node) if node is not None else None, 20000, 1.0)
        value = node.get("AXValue", "") if node is not None else ""
        return value if isinstance(value, str) else ""

    # ---- places where text can go, and controls to click -------------------------------------------------------------

    def _walk(self, root: ax.Node, deadline: float, limit: int = WALK_NODES):
        """(element, the part of the screen its scroll areas show) below ``root``, in reading order."""
        stack: list[tuple[ax.Node, Rect | None]] = [(root, None)]
        visited = 0
        while stack and visited < limit and time.monotonic() < deadline:
            node, clip = stack.pop()
            visited += 1
            seen = look(node)
            if seen.role in NOISE_ROLES:
                continue
            if seen.role in SCROLLING_ROLES and seen.rect is not None:
                clip = seen.rect if clip is None else (clip.intersected(seen.rect) or Rect(0, 0, 0, 0))
            yield seen, clip
            stack.extend((child, clip) for child in reversed(seen.children))

    @staticmethod
    def _on_show(rect: Rect | None, clip: Rect | None, hwnd: int, see_through: Collection[int]) -> bool:
        """Whether an element's middle is on show: inside what its scroll areas show, and not under another window."""
        if rect is None:
            return False
        cx, cy = rect.center
        if clip is not None and not clip.contains(cx, cy):
            return False
        return mac.root_window_at(cx, cy, see_through) == hwnd

    def _list_places(
        self,
        exclude_pid: int,
        windows: list[int] | None,
        see_through: frozenset[int] = frozenset(),
        register: bool = True,
        steps: tuple[str, ...] = (),
    ) -> list[PlaceTarget]:
        if register:
            self._places.clear()
            self._place_editors.clear()
            self._place_specs.clear()
            self._refind_failed.clear()
        found_windows = [w for w in mac.top_level_windows(exclude_pid=exclude_pid) if w.title]
        if windows is not None:
            found_windows = [w for w in found_windows if w.hwnd in windows]
        focused = ax.focused()
        deadline = time.monotonic() + PLACES_BUDGET_S + (CONTROLS_BUDGET_S if steps else 0.0)
        fields: list[PlaceTarget] = []
        controls: list[PlaceTarget] = []
        whole_windows: list[PlaceTarget] = []
        for window in found_windows[:MAX_PLACE_WINDOWS]:
            r = window.rect
            probes = [(r.x + r.w // 2, r.y + min(12, r.h // 2)), r.center]  # title bar, middle
            if not any(mac.root_window_at(x, y, see_through) == window.hwnd for x, y in probes):
                continue  # hidden behind other windows
            app = mac.process_name(window.pid)
            whole_windows.append(PlaceTarget("window", "Window", window.title, r, window.hwnd, app, window.title))
            if time.monotonic() >= deadline:
                continue
            root = self._window_root(window.hwnd, app)
            if root is None:
                continue
            room = min(MAX_PLACE_FIELDS - len(fields), PLACES_PER_WINDOW)
            candidates: list[tuple[Seen, Rect | None]] = []
            places = self._window_fields(window, app, root, focused, room, deadline, see_through, register, candidates)
            fields += places
            room = MAX_PLACE_CONTROLS - len(controls)
            if steps and room > 0 and time.monotonic() < deadline:
                taken = [place.rect for place in places]
                controls += self._window_controls(
                    window, app, candidates, list(steps), min(room, CONTROLS_PER_WINDOW), room, see_through, register, taken
                )
        return fields + controls + whole_windows

    def _window_fields(
        self,
        window: Any,
        app: str,
        root: ax.Node,
        focused: ax.Node | None,
        limit: int,
        deadline: float,
        see_through: Collection[int],
        register: bool,
        controls: list[tuple[Seen, Rect | None]] | None = None,
    ) -> list[PlaceTarget]:
        """The editable, unobscured text boxes and editors in a window (never password fields); the controls met on
        the way go to ``controls``."""
        places: list[PlaceTarget] = []
        for seen, clip in self._walk(root, deadline):
            if controls is not None and seen.control_type in AGENT_CONTROL_TYPES and seen.role not in TEXT_ROLES:
                controls.append((seen, clip))
            if len(places) >= limit or field_state(seen) != "editable" or seen.subrole == SECURE:
                continue
            editor = self._editor_area(seen.node, seen)
            rect = editor.frame() if editor is not None else seen.rect
            if rect is None or rect.w < 16 or rect.h < 10:
                continue
            if any(rect.intersected(place.rect) == rect for place in places):
                continue  # inside a field already listed (a combo box's own text box)
            if not self._on_show(rect, clip, window.hwnd, see_through):
                continue
            name = self._label(seen)
            token, value = 0, ""
            if register:
                token = self._register(self._places, seen.node)
                if editor is not None:
                    self._place_editors[token] = editor
                self._place_specs[token] = PlaceSpec(window.hwnd, app, "field", 0, name, rect, editor is not None)
            readable = True
            if editor is not None:
                readable = not hides_its_text(name)
                if register and readable:
                    value = " ".join(self._editor_text(editor, seen, 400, 0.3).split())[:80]
                name, control_type = editor_name(name), "Code editor"
            else:
                value = " ".join(seen.text.split())[:80] if register else ""
                control_type = seen.control_type
            places.append(
                PlaceTarget(
                    "field", control_type, name, rect, window.hwnd, app, window.title, value=value,
                    multiline=editor is not None or self._multiline(seen),
                    focused=focused is not None and focused == seen.node, token=token, editor=editor is not None,
                    class_name=seen.classes or seen.role, readable=readable,
                )
            )
        return places

    def _window_controls(
        self,
        window: Any,
        app: str,
        candidates: list[tuple[Seen, Rect | None]],
        steps: list[str],
        limit: int,
        fallback_limit: int,
        see_through: Collection[int],
        register: bool,
        taken: list[Rect],
    ) -> list[PlaceTarget]:
        """The buttons, links, tabs… that ``steps`` name, best match first; none matching: the first ones on show."""
        scored = [
            (control_score(seen.name, steps), index, seen, clip)
            for index, (seen, clip) in enumerate(candidates)
            if seen.control_type in STEP_CONTROL_TYPES and seen.rect is not None and seen.rect.w >= 6 and seen.rect.h >= 6
        ]
        matched = sorted((c for c in scored if c[0] > 0), key=lambda c: (-c[0], c[1]))
        chosen, cap = (matched, limit) if matched else ([c for c in scored if c[2].name], fallback_limit)
        places: list[PlaceTarget] = []
        for _score, _index, seen, clip in chosen:
            if len(places) >= cap:
                break
            rect = seen.rect
            if any(rect == other for other in taken) or any(
                seen.name == place.name and rect.intersected(place.rect) in (rect, place.rect) for place in places
            ):
                continue
            if not self._on_show(rect, clip, window.hwnd, see_through):
                continue
            token = 0
            if register:
                token = self._register(self._places, seen.node)
                self._place_specs[token] = PlaceSpec(window.hwnd, app, "control", 0, seen.name, rect)
            places.append(
                PlaceTarget("control", seen.control_type, seen.name, rect, window.hwnd, app, window.title, token=token)
            )
        return places

    # ---- what a computer-use step can act on -------------------------------------------------------------------------

    def _list_elements(self, windows: list[int], see_through: frozenset[int]) -> list[PlaceTarget]:
        self._places.clear()
        self._place_editors.clear()
        self._place_specs.clear()
        self._refind_failed.clear()
        wanted = set(windows)
        found = [w for w in mac.top_level_windows() if w.hwnd in wanted]  # the one in front first
        focused = ax.focused()
        deadline = time.monotonic() + AGENT_BUDGET_S
        fields: list[PlaceTarget] = []
        controls: list[PlaceTarget] = []
        for window in found:
            if time.monotonic() >= deadline:
                break
            app = mac.process_name(window.pid)
            root = self._window_root(window.hwnd, app)
            if root is None and is_browser(app):  # a browser's menu or pop-up has no page in it
                root = self._window_node(window.hwnd)
            if root is None:
                continue
            candidates: list[tuple[Seen, Rect | None]] = []
            fields += self._window_fields(
                window, app, root, focused, AGENT_FIELDS - len(fields), deadline, see_through, True, candidates
            )
            taken = [place.rect for place in fields]
            controls += self._agent_controls(window, app, candidates, AGENT_CONTROLS - len(controls), see_through, taken)
        return fields + controls

    def _agent_controls(
        self,
        window: Any,
        app: str,
        candidates: list[tuple[Seen, Rect | None]],
        limit: int,
        see_through: Collection[int],
        taken: list[Rect],
    ) -> list[PlaceTarget]:
        """The controls on show in a window, in the order the app lists them, with their state."""
        places: list[PlaceTarget] = []
        for seen, clip in candidates:
            if len(places) >= limit:
                break
            rect = seen.rect
            if rect is None or rect.w < 6 or rect.h < 6 or any(rect == other for other in taken):
                continue
            if not self._on_show(rect, clip, window.hwnd, see_through):
                continue
            if any(seen.name == place.name and rect.intersected(place.rect) in (rect, place.rect) for place in places):
                continue  # the same control twice (a link inside a list item)
            value = ""
            if seen.control_type == "Hyperlink":
                url = seen.node.get("AXURL")
                value = " ".join(str(url).split())[:120] if url else ""
            elif seen.control_type == "ComboBox":
                value = " ".join(seen.text.split())[:120]
            token = self._register(self._places, seen.node)
            self._place_specs[token] = PlaceSpec(window.hwnd, app, "control", 0, seen.name, rect)
            places.append(
                PlaceTarget(
                    "control", seen.control_type, seen.name, rect, window.hwnd, app, window.title, value=value,
                    token=token, class_name=seen.classes or seen.role, state=state_of(seen),
                )
            )
        return places

    def _focused_element(self) -> FocusedElement | None:
        node = ax.focused()
        if node is None:
            return None
        seen = look(node)
        editable = field_state(seen) == "editable"
        return FocusedElement(
            name=seen.name[:200],
            control_type=seen.control_type,
            class_name=seen.classes or seen.role,
            editable=editable,
            password=seen.subrole == SECURE,
            multiline=editable and self._multiline(seen),
            pid=node.pid(),
            in_page=self._inside_document(node),
        )

    def _window_text(self, hwnd: int, max_chars: int) -> str:
        if is_browser(mac.process_name(mac.window_pid(hwnd))):
            page = self._read_page(hwnd, max_chars)
            if page is not None:
                return page.text
        window = self._window_node(hwnd)
        return tidy_text(self._descendant_text(window, max_chars, 2.0))[:max_chars] if window is not None else ""

    def _adopt_place(self, token: int) -> FieldInfo | None:
        node = self._places.get(token)
        editor = self._place_editors.get(token)
        if node is None or node.frame() is None or (editor is not None and editor.frame() is None):
            found = self._refind_place(token)  # the page rebuilt it (or it's gone)
            if found is None:
                return None
            node, editor = found
        rect = (editor or node).frame()
        if rect is None:
            return None
        return self._field_info(look(node), *rect.center, 2500, editor=editor)

    def _place_rect(self, token: int) -> Rect | None:
        own = self._places.get(token)
        node = self._place_editors.get(token) or own
        if node is None or own is None:
            return None
        if own.frame() is None:  # gone from the page: look for its new self (now and then)
            failed_at = self._refind_failed.get(token)
            if failed_at is not None and time.monotonic() - failed_at < REFIND_RETRY_S:
                return None
            found = self._refind_place(token)
            if found is None:
                self._refind_failed[token] = time.monotonic()
                return None
            node = found[1] if found[1] is not None else found[0]
        rect = node.frame()
        spec = self._place_specs.get(token)
        if rect is not None and spec is not None:
            spec.rect = rect
        return rect

    def _refind_place(self, token: int) -> tuple[ax.Node, ax.Node | None] | None:
        """A listed place whose element went stale: the one element of the same kind and name near where it was
        (never a guess: None when there are two)."""
        spec = self._place_specs.get(token)
        if spec is None or not spec.name or not mac.is_window(spec.hwnd):
            return None
        root = self._window_root(spec.hwnd, spec.app)
        if root is None:
            return None
        cx, cy = spec.rect.center
        matches = []
        for seen, _clip in self._walk(root, time.monotonic() + 1.5):
            is_field = field_state(seen) == "editable"
            if (spec.kind == "field") != is_field or (spec.kind == "control" and seen.control_type not in AGENT_CONTROL_TYPES):
                continue
            editor = self._editor_area(seen.node, seen) if is_field else None
            if is_field and (editor is not None) != spec.editor:
                continue
            name = self._label(seen) if is_field else seen.name
            rect = editor.frame() if editor is not None else seen.rect
            if name == spec.name and rect is not None and math.hypot(rect.center[0] - cx, rect.center[1] - cy) < REFIND_MAX_PT:
                matches.append((seen.node, editor))
        if len(matches) != 1:
            return None
        node, editor = matches[0]
        self._places[token] = node
        if editor is not None:
            self._place_editors[token] = editor
        else:
            self._place_editors.pop(token, None)
        self._refind_failed.pop(token, None)
        log.info("Found the place again after the page rebuilt it")
        return node, editor

    def _click_target(self, token: int, point: tuple[int, int] | None = None) -> tuple[Rect | None, bool]:
        rect = self._place_rect(token)
        node = self._place_editors.get(token) or self._places.get(token)
        if rect is None or node is None:
            return None, False
        x, y = point if point is not None else rect.center
        app = self._app_at(x, y)
        hit = ax.element_at(x, y, app) if app and app == node.pid() else None  # another app's window: covered
        return rect, hit is not None and (self._within(hit, node) or self._within(node, hit))

    def _element_at(self, x: int, y: int, see_through: frozenset[int] = frozenset()) -> PlaceTarget | None:
        app = self._app_at(x, y, see_through)
        leaf = ax.element_at(x, y, app) if app else None
        if leaf is None or leaf.pid() == os.getpid():
            return None
        seen = look(leaf)
        current = seen
        for _ in range(6):  # the control the point is on: the words of a link are part of the link
            if current.control_type in AGENT_CONTROL_TYPES or field_state(current) == "editable":
                seen = current
                break
            parent = current.node.parent()
            if parent is None:
                break
            current = look(parent)
        editable = field_state(seen) == "editable"
        hwnd = mac.root_window_at(x, y, see_through)
        app = mac.process_name(mac.window_pid(hwnd))
        rect = seen.rect or Rect(x - 14, y - 14, 28, 28)
        name = (self._label(seen) if editable else seen.name)[:200]
        value = ""
        if seen.control_type == "Hyperlink":
            url = seen.node.get("AXURL")
            value = str(url)[:300] if url else ""
        token = self._register(self._places, seen.node)
        self._place_specs[token] = PlaceSpec(hwnd, app, "field" if editable else "control", 0, name, rect)
        return PlaceTarget(
            "field" if editable else "control", seen.control_type, name, rect, hwnd, app, mac.window_title(hwnd),
            value=value, token=token, class_name=seen.classes or seen.role,
        )

    # ---- browser tabs ------------------------------------------------------------------------------------------------

    def _browser_tabs(self, window: ax.Node) -> list[Seen]:
        """The browser's own tabs (its tab bar), not tabs inside the page."""
        found, queue, visited = [], [window], 0
        while queue and visited < 1200:
            node = queue.pop(0)
            visited += 1
            seen = look(node)
            if seen.role == "AXWebArea":
                continue
            if seen.role == "AXTabGroup":
                tabs = seen.node.get("AXTabs")
                items = [look(t) for t in tabs if isinstance(t, ax.Node)] if isinstance(tabs, list) and tabs else [
                    look(child) for child in seen.children
                ]
                found += [item for item in items if item.role == "AXRadioButton" and (item.name or item.text)]
                continue
            queue.extend(seen.children)
        return found

    @staticmethod
    def _tab_selected(seen: Seen) -> bool:
        return seen.value in (1, True) or seen.selected is True

    def _list_tabs(self, windows: list[tuple[int, str, bool]]) -> list[BrowserTab]:
        self._tabs.clear()
        tabs: list[BrowserTab] = []
        for number, (hwnd, app, minimized) in enumerate(windows, 1):
            window = self._window_node(hwnd)
            if window is None:
                continue
            items = self._browser_tabs(window)
            if not items and self._wake(mac.window_pid(hwnd)):
                time.sleep(WAKE_WAIT_S)
                items = self._browser_tabs(window)
            if not items:  # no tab bar: the window's page is the only one
                token = self._register_tab(None, hwnd)
                tabs.append(BrowserTab(token, hwnd, app, mac.window_title(hwnd), True, number, minimized))
                continue
            for item in items[: MAX_TABS - len(tabs)]:
                token = self._register_tab(item.node, hwnd)
                title = tab_title(item.name or item.text)
                tabs.append(BrowserTab(token, hwnd, app, title, self._tab_selected(item), number, minimized))
        return tabs

    def _register_tab(self, node: ax.Node | None, hwnd: int) -> int:
        self._next_token += 1
        self._tabs[self._next_token] = (node, hwnd)
        return self._next_token

    def _read_tab(self, token: int, max_chars: int) -> PageText | None:
        entry = self._tabs.get(token)
        if entry is None:
            return None
        item, hwnd = entry
        if item is None or self._tab_selected(look(item)):
            return self._read_page(hwnd, max_chars)
        window = self._window_node(hwnd)
        if window is None:
            return None
        previous = next((tab.node for tab in self._browser_tabs(window) if self._tab_selected(tab)), None)
        pid = mac.window_pid(hwnd)
        before = self._web_area(window, pid)
        if not item.perform("AXPress"):
            return None
        try:
            deadline = time.monotonic() + TAB_SWITCH_WAIT_S
            while time.monotonic() < deadline:  # until the window shows the other page
                time.sleep(0.2)
                now = self._web_area(window, pid)
                if now is not None and (before is None or now != before):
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
                previous.perform("AXPress")
