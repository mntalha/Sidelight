"""The pyobjc frameworks, loaded the first time they're used; tests put fakes in their place."""

from __future__ import annotations

import importlib
from functools import cache
from typing import Any


@cache
def _load(name: str) -> Any:
    return importlib.import_module(name)


def quartz() -> Any:
    """Quartz: window lists, events, screen capture permission."""
    return _load("Quartz")


def appkit() -> Any:
    """AppKit: running apps, screens, windows, the pasteboard."""
    return _load("AppKit")


def services() -> Any:
    """ApplicationServices: the Accessibility API (AXUIElement…)."""
    return _load("ApplicationServices")


def objc() -> Any:
    return _load("objc")


@cache
def available() -> str:
    """"" when pyobjc's Quartz, AppKit and ApplicationServices load; otherwise what's missing."""
    missing = []
    for name in ("objc", "Quartz", "AppKit", "ApplicationServices"):
        try:
            _load(name)
        except ImportError:
            missing.append(name)
    if missing:
        return "pyobjc isn't installed (pip install pyobjc-framework-Quartz pyobjc-framework-ApplicationServices)"
    return ""
