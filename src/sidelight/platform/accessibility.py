"""What's inside other apps' windows, the same way on every OS: the element, field, place and page types every
backend reports, and :func:`create_service`, the service that finds them.

The service runs on a worker thread of its own and answers with Futures; its methods are those of
:class:`sidelight.platform.uia.UIAutomationService` (Windows UI Automation), which
:class:`sidelight.platform.macos.accessibility.MacAccessibilityService` (the macOS Accessibility API) mirrors.
The types are defined with the Windows backend, in :mod:`sidelight.platform.uia`, for the code that imports them
from there.
"""

from __future__ import annotations

from typing import Any

from sidelight.platform import BACKEND
from sidelight.platform.uia import (
    CONTROL_WORDS,
    TAB_SWITCH_WAIT_S,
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

__all__ = [
    "CONTROL_WORDS", "TAB_SWITCH_WAIT_S", "BrowserTab", "FieldInfo", "FocusedElement", "PageText", "PlaceSpec",
    "PlaceTarget", "PointedElement", "UIElementInfo", "control_state", "create_service", "editor_name",
    "hides_its_text", "is_terminal_input", "service_name", "tab_title", "tidy_text",
]


def service_name() -> str:
    """The accessibility API Sidelight uses here; "" when there's none."""
    if BACKEND == "windows":
        return "UI Automation"
    if BACKEND == "macos":
        from sidelight.platform.macos import api

        return "" if api.available() else "macOS Accessibility"
    return ""


def create_service() -> Any:
    """The accessibility service of this OS: UI Automation on Windows, the Accessibility API on a Mac (it needs
    pyobjc); None on Linux for now. Shared by pointing, page reading, Fill, Show where and Do it."""
    if BACKEND == "windows":
        from sidelight.platform.uia import UIAutomationService

        return UIAutomationService()
    if BACKEND == "macos" and service_name():
        from sidelight.platform.macos.accessibility import MacAccessibilityService

        return MacAccessibilityService()
    return None
