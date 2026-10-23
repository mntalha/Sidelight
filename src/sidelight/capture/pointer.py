"""Point-and-capture: grab whatever UI element is under the mouse when the hotkey is pressed."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage

from sidelight.capture.flash import HighlightFlash
from sidelight.capture.models import ScreenCapture
from sidelight.capture.screens import (
    ScreenGeom,
    crop_physical,
    encode_png,
    geom_for_physical_point,
    grab_screen,
)
from sidelight.platform import win32
from sidelight.platform.uia import PointedElement, UIAutomationService

log = logging.getLogger(__name__)

UIA_TIMEOUT_MS = 3000
MIN_TARGET_LOGICAL = (240, 80)  # walk up from the pointed element until the container is at least this big
FALLBACK_BOX_LOGICAL = (900, 560)


@dataclass
class _PointJob:
    x: int
    y: int
    geom: ScreenGeom
    image: QImage
    hwnd: int


class PointCapturer(QObject):
    captured = Signal(object)  # ScreenCapture
    failed = Signal(str)
    _resolved = Signal(object, object, object)  # job, PointedElement | None, error | None

    def __init__(self, capture_settings, parent: QObject | None = None, *, uia: UIAutomationService | None = None) -> None:
        super().__init__(parent)
        self._settings = capture_settings  # callable -> CaptureSettings
        self._owns_uia = uia is None
        self._uia = uia if uia is not None else (UIAutomationService() if win32.IS_WINDOWS else None)
        self._job: _PointJob | None = None
        self._resolved.connect(self._on_resolved, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._job is not None

    def capture(self, x: int, y: int) -> None:
        """Freeze the monitor under (x, y) now; resolve the pointed element in the background."""
        if self._job is not None:
            return
        geom = geom_for_physical_point(x, y)
        if geom is None:
            self.failed.emit("No screen found under the mouse pointer.")
            return
        job = _PointJob(x, y, geom, grab_screen(geom), win32.root_window_at(x, y))
        if self._uia is None:
            self._finish(job, None)
            return
        self._job = job
        settings = self._settings()
        future = self._uia.inspect(
            x,
            y,
            min_size=(round(MIN_TARGET_LOGICAL[0] * geom.dpr), round(MIN_TARGET_LOGICAL[1] * geom.dpr)),
            max_text_chars=settings.max_ui_text_chars,
        )
        future.add_done_callback(lambda f: self._resolved.emit(job, *_outcome(f)))
        QTimer.singleShot(UIA_TIMEOUT_MS, lambda: self._on_resolved(job, None, TimeoutError("UI Automation timed out")))

    def shutdown(self) -> None:
        if self._uia is not None:
            self._uia.shutdown()

    def _on_resolved(self, job: _PointJob, element: PointedElement | None, error: BaseException | None) -> None:
        if job is not self._job:
            return  # already handled (timeout or late result)
        self._job = None
        if error is not None:
            log.info("Pointed-element lookup failed, capturing the window instead: %s", error)
        self._finish(job, element)

    def _finish(self, job: _PointJob, element: PointedElement | None) -> None:
        own_pid = os.getpid()
        if (element is not None and element.leaf.pid == own_pid) or win32.window_pid(job.hwnd) == own_pid:
            self.failed.emit("That's Sidelight itself. Point at something else on your screen and press the hotkey.")
            return
        screen = job.geom.physical
        rect = element.target.rect if element is not None else None
        if rect is None or rect.intersected(screen) is None:
            element = None
            rect = win32.window_rect(job.hwnd) if job.hwnd else None
        if rect is None or rect.intersected(screen) is None:
            box_w, box_h = (round(v * job.geom.dpr) for v in FALLBACK_BOX_LOGICAL)
            rect = screen.centered_box(job.x, job.y, box_w, box_h)
        rect = rect.intersected(screen) or screen
        png, width, height = encode_png(crop_physical(job.image, job.geom, rect), self._settings().max_image_side)
        app, title = win32.describe_window(job.hwnd)
        kind = "element" if element is not None else "window"
        self.captured.emit(ScreenCapture(png, width, height, kind, rect, app, title, element, hwnd=job.hwnd))
        HighlightFlash.flash(job.geom.to_logical_rect(rect))


def _outcome(future) -> tuple[PointedElement | None, BaseException | None]:
    try:
        return future.result(), None
    except BaseException as exc:  # noqa: BLE001 - reported back to the GUI thread
        return None, exc
