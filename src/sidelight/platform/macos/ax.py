"""The macOS Accessibility API (AXUIElement), wrapped so the rest of the backend reads plainly and tests can fake it.

Every call here needs Sidelight (or the Terminal that runs it) to be allowed in System Settings → Privacy &
Security → Accessibility; without that the API answers "disabled" and these functions return nothing.
"""

from __future__ import annotations

import os
from typing import Any

from sidelight.geometry import Rect
from sidelight.platform.macos import api

SUCCESS = 0
API_DISABLED = -25211  # Sidelight isn't allowed to use the Accessibility API
MESSAGING_TIMEOUT_S = 1.5  # an app that doesn't answer an accessibility request in time is skipped
_ERROR = object()  # an attribute that has no value (in a batch request)


def _ax() -> Any:
    return api.services()


def trusted(prompt: bool = False) -> bool:
    """Whether Sidelight may use the Accessibility API. ``prompt`` also asks macOS to show its "allow" dialog (it
    adds Sidelight, or the Terminal it runs in, to the list in System Settings)."""
    try:
        ax = _ax()
        if prompt:
            return bool(ax.AXIsProcessTrustedWithOptions({ax.kAXTrustedCheckOptionPrompt: True}))
        return bool(ax.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001 - pyobjc missing or broken: not trusted
        return False


def convert(value: Any) -> Any:
    """An attribute's value as Python: elements become :class:`Node`, points/sizes/ranges tuples, text ``str``."""
    if value is None:
        return None
    ax = _ax()
    if isinstance(value, ax.AXUIElementRef):
        return Node(value)
    if isinstance(value, ax.AXValueRef):
        kind = ax.AXValueGetType(value)
        if kind == ax.kAXValueAXErrorType:
            return _ERROR
        ok, data = ax.AXValueGetValue(value, kind, None)
        if not ok:
            return None
        if kind in (ax.kAXValueCGPointType, ax.kAXValueCGSizeType):
            return float(data[0]), float(data[1])
        if kind == ax.kAXValueCFRangeType:
            return int(data[0]), int(data[1])
        if kind == getattr(ax, "kAXValueCGRectType", None):
            return float(data[0][0]), float(data[0][1]), float(data[1][0]), float(data[1][1])
        return None
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return str(value)
    if hasattr(value, "absoluteString"):  # NSURL
        return str(value.absoluteString())
    if hasattr(value, "string") and callable(value.string):  # NSAttributedString
        return str(value.string())
    if isinstance(value, (list, tuple)) or (hasattr(value, "count") and hasattr(value, "objectAtIndex_")):
        return [convert(item) for item in value]
    return value


class Node:
    """An accessibility element of some app: a window, a button, a text field…"""

    __slots__ = ("ref",)

    def __init__(self, ref: Any) -> None:
        self.ref = ref

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Node) and bool(self.ref == other.ref)

    def __hash__(self) -> int:
        return hash(self.ref)

    def __repr__(self) -> str:
        return f"Node({self.get('AXRole', '?')} {self.get('AXTitle', '')!r})"

    def get(self, name: str, default: Any = None) -> Any:
        try:
            error, value = _ax().AXUIElementCopyAttributeValue(self.ref, name, None)
        except Exception:  # noqa: BLE001 - a stale element, an app that went away
            return default
        if error != SUCCESS:
            return default
        value = convert(value)
        return default if value is None or value is _ERROR else value

    def get_many(self, names: list[str]) -> dict[str, Any]:
        """Several attributes in one request (much quicker than one by one); those without a value are left out."""
        try:
            error, values = _ax().AXUIElementCopyMultipleAttributeValues(self.ref, list(names), 0, None)
        except Exception:  # noqa: BLE001
            return {}
        if error != SUCCESS or values is None:
            return {}
        found = {}
        for name, value in zip(names, values, strict=False):
            value = convert(value)
            if value is not None and value is not _ERROR:
                found[name] = value
        return found

    def set(self, name: str, value: Any) -> bool:
        ax = _ax()
        if isinstance(value, tuple) and name in ("AXPosition", "AXSize", "AXSelectedTextRange"):
            value = _ax_value(name, value)
        try:
            return ax.AXUIElementSetAttributeValue(self.ref, name, value) == SUCCESS
        except Exception:  # noqa: BLE001
            return False

    def settable(self, name: str) -> bool:
        try:
            error, settable = _ax().AXUIElementIsAttributeSettable(self.ref, name, None)
        except Exception:  # noqa: BLE001
            return False
        return error == SUCCESS and bool(settable)

    def perform(self, action: str) -> bool:
        try:
            return _ax().AXUIElementPerformAction(self.ref, action) == SUCCESS
        except Exception:  # noqa: BLE001
            return False

    def param(self, name: str, argument: Any) -> Any:
        """A parameterized attribute, e.g. ("AXStringForRange", (start, length))."""
        ax = _ax()
        if isinstance(argument, tuple):
            argument = _ax_value("AXPosition" if name.endswith("ForPosition") else "AXSelectedTextRange", argument)
        try:
            error, value = ax.AXUIElementCopyParameterizedAttributeValue(self.ref, name, argument, None)
        except Exception:  # noqa: BLE001
            return None
        value = convert(value) if error == SUCCESS else None
        return None if value is _ERROR else value

    def children(self) -> list[Node]:
        return [child for child in self.get("AXChildren", []) or [] if isinstance(child, Node)]

    def parent(self) -> Node | None:
        parent = self.get("AXParent")
        return parent if isinstance(parent, Node) else None

    def pid(self) -> int:
        try:
            error, pid = _ax().AXUIElementGetPid(self.ref, None)
        except Exception:  # noqa: BLE001
            return 0
        return int(pid) if error == SUCCESS else 0

    def frame(self) -> Rect | None:
        values = self.get_many(["AXPosition", "AXSize"])
        return frame_of(values.get("AXPosition"), values.get("AXSize"))


def frame_of(position: Any, size: Any) -> Rect | None:
    """A Rect (points) from an element's AXPosition and AXSize; None when it has no area."""
    if not (isinstance(position, tuple) and isinstance(size, tuple)):
        return None
    x, y = position
    w, h = size
    if w <= 0 or h <= 0:
        return None
    return Rect(round(x), round(y), round(w), round(h))


def _ax_value(name: str, value: tuple) -> Any:
    ax = _ax()
    quartz = api.quartz()
    if name == "AXPosition":
        return ax.AXValueCreate(ax.kAXValueCGPointType, quartz.CGPoint(*value))
    if name == "AXSize":
        return ax.AXValueCreate(ax.kAXValueCGSizeType, quartz.CGSize(*value))
    return ax.AXValueCreate(ax.kAXValueCFRangeType, quartz.CFRange(*value))


_system: Node | None = None


def system() -> Node:
    """The system-wide element: what's focused, what's at a point."""
    global _system
    if _system is None:
        ax = _ax()
        ref = ax.AXUIElementCreateSystemWide()
        try:
            ax.AXUIElementSetMessagingTimeout(ref, MESSAGING_TIMEOUT_S)  # for every element: no app can hang us
        except Exception:  # noqa: BLE001
            pass
        _system = Node(ref)
    return _system


def application(pid: int) -> Node:
    return Node(_ax().AXUIElementCreateApplication(pid))


def element_at(x: float, y: float, pid: int = 0) -> Node | None:
    """The element shown at (x, y) (points) in the app ``pid`` (whatever is in front of it), or in whatever app
    shows there. Never ask Sidelight's own windows this way: macOS answers a request to its own process on the
    calling thread, and Qt's accessibility must run on the main thread."""
    if pid == os.getpid():
        return None
    try:
        where = application(pid).ref if pid else system().ref
        error, ref = _ax().AXUIElementCopyElementAtPosition(where, float(x), float(y), None)
    except Exception:  # noqa: BLE001
        return None
    return Node(ref) if error == SUCCESS and ref is not None else None


def focused() -> Node | None:
    """What has the keyboard focus, in whatever app; None when that's Sidelight (see :func:`element_at`)."""
    app = system().get("AXFocusedApplication")
    if not isinstance(app, Node) or app.pid() in (0, os.getpid()):
        return None
    node = app.get("AXFocusedUIElement")
    return node if isinstance(node, Node) else None
