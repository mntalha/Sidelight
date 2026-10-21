"""UI Automation: find out *what* is under the mouse pointer.

Given a screen point, returns the exact element there (the "leaf"), a meaningful surrounding container to
screenshot (the "target"), the line of text under the pointer and the visible text of the target. All COM work
happens on one dedicated multithreaded-apartment thread so the GUI never blocks on slow UIA providers.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, TypeVar

from glanceai.geometry import Rect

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
            max_workers=1, thread_name_prefix="glance-uia", initializer=self._init_thread
        )
        self._uia: Any = None
        self._mod: Any = None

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
        comtypes.client.GetModule("UIAutomationCore.dll")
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

    def _info(self, element: Any) -> UIElementInfo:
        r = _safe(lambda: element.CurrentBoundingRectangle)
        rect = None
        if r is not None and r.right > r.left and r.bottom > r.top:
            rect = Rect.from_ltrb(r.left, r.top, r.right, r.bottom)
        return UIElementInfo(
            name=_safe(lambda: element.CurrentName, "") or "",
            control_type=CONTROL_TYPES.get(_safe(lambda: element.CurrentControlType, 0), "Element"),
            class_name=_safe(lambda: element.CurrentClassName, "") or "",
            rect=rect,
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

    def _descendant_text(self, root: Any, max_chars: int, budget: float) -> str:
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
        while stack and visited < MAX_WALK_NODES and total < max_chars and time.monotonic() < deadline:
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
