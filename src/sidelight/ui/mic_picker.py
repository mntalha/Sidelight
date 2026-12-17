"""Pick the microphone for dictation where you dictate: a small popup above the mic button lists every microphone
with a live level, so the one that hears you is easy to spot. Levels are only measured while the popup is open, and
no audio is kept.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QWidget

from sidelight.platform import DEFAULT_MIC, OS_NAME
from sidelight.ui.popup_list import ChoiceRow, PopupList
from sidelight.ui.theme import PALETTE
from sidelight.voice.audio import (
    Microphone,
    Recorder,
    default_microphone,
    meter_level,
    microphones,
    refresh_devices,
)

log = logging.getLogger(__name__)

LEVEL_SHAPE = (0.45, 0.75, 1.0, 0.75, 0.45)
HEARD = 0.22  # a meter level that means "this microphone hears something"


def draw_level_bars(painter: QPainter, rect: QRectF, level: float, color: QColor) -> None:
    """Five little bars, centred in ``rect`` (26x18 or so), that grow with ``level`` (0..1)."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    height = rect.height()
    for index, weight in enumerate(LEVEL_SHAPE):
        bar = max(3.0, height * min(1.0, 0.15 + level * weight))
        painter.drawRoundedRect(QRectF(rect.x() + index * 5 + 1, rect.y() + (height - bar) / 2, 3, bar), 1.5, 1.5)


def list_devices() -> tuple[list[Microphone], str]:
    """The microphones (re-read, so ones plugged in since Sidelight started show up) and the Windows default's name."""
    refresh_devices()
    return microphones(), default_microphone()


class MicMonitor(QObject):
    """Looks up the microphones and measures how loud each one is, all on one worker thread.

    The audio is only measured (``keep=False``), never stored. Results that belong to an earlier request (the picker
    was closed or reopened meanwhile) are dropped.
    """

    found = Signal(object, str)  # list[Microphone], the Windows default's name
    level = Signal(str, float)  # microphone name ("" = the default device), level 0..1
    failed = Signal(str)  # a microphone that couldn't be opened

    _found = Signal(int, object, str)
    _level = Signal(int, str, float)
    _failed = Signal(int, str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        lister: Callable[[], tuple[list[Microphone], str]] = list_devices,
        recorder_factory: Callable[[Callable[[float], None], str], object] | None = None,
    ) -> None:
        super().__init__(parent)
        self._lister = lister
        self._factory = recorder_factory or (lambda on_level, name: Recorder(on_level, name, keep=False))
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sidelight-mics")
        self._recorders: list = []  # worker thread only
        self._generation = 0
        queued = Qt.ConnectionType.QueuedConnection
        self._found.connect(self._on_found, queued)
        self._level.connect(self._on_level, queued)
        self._failed.connect(self._on_failed, queued)

    def lookup(self) -> None:
        """List the microphones (``found``). Anything being measured is closed first: re-reading needs that."""
        self._generation += 1
        self._submit(self._lookup, self._generation)

    def start(self, names: list[str]) -> None:
        """Measure these microphones ("" = the default device) until :meth:`stop`; levels come as ``level``."""
        self._submit(self._open, self._generation, list(names))

    def stop(self) -> None:
        self._generation += 1
        self._submit(self._close)

    def shutdown(self) -> None:
        self.stop()
        self._worker.shutdown(wait=False)

    def _submit(self, fn: Callable, *args) -> None:
        with contextlib.suppress(RuntimeError):  # already shut down
            self._worker.submit(fn, *args)

    # ---- worker thread -----------------------------------------------------------------------------------------

    def _lookup(self, generation: int) -> None:
        self._close()
        if generation != self._generation:
            return
        try:
            mics, default = self._lister()
        except Exception:  # noqa: BLE001 - no PortAudio
            log.warning("Could not list the microphones", exc_info=True)
            mics, default = [], ""
        self._found.emit(generation, mics, default)

    def _open(self, generation: int, names: list[str]) -> None:
        self._close()
        for name in names:
            if generation != self._generation:
                break
            recorder = self._factory(lambda value, name=name: self._level.emit(generation, name, value), name)
            try:
                recorder.start()
            except Exception as exc:  # noqa: BLE001 - unplugged, busy, blocked by the privacy settings
                log.info("Could not open the microphone %r: %s", name or "(default)", exc)
                self._failed.emit(generation, name)
                continue
            self._recorders.append(recorder)
        if generation != self._generation:
            self._close()

    def _close(self) -> None:
        recorders, self._recorders = self._recorders, []
        for recorder in recorders:
            with contextlib.suppress(Exception):
                recorder.stop()

    # ---- GUI thread --------------------------------------------------------------------------------------------

    def _on_found(self, generation: int, mics: list[Microphone], default: str) -> None:
        if generation == self._generation:
            self.found.emit(mics, default)

    def _on_level(self, generation: int, name: str, value: float) -> None:
        if generation == self._generation:
            self.level.emit(name, meter_level(value))

    def _on_failed(self, generation: int, name: str) -> None:
        if generation == self._generation:
            self.failed.emit(name)


class MicRow(ChoiceRow):
    """One microphone: a radio dot, its name and its live level."""

    def __init__(
        self, name: str, title: str, detail: str = "", *, listen: str | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(name, title, detail, radio=True, parent=parent)
        self.name = name  # what gets saved ("" = the Windows default)
        self.listen = listen  # the measured microphone whose level this row shows; None: no meter
        self.level = 0.0
        self.unavailable = False

    def set_level(self, level: float) -> None:
        self.level = max(float(level), self.level * 0.7)  # quick attack, gentle decay
        self.update()

    def set_unavailable(self) -> None:
        self.unavailable = True
        self.update()

    def paint_trailing(self, painter: QPainter, right: float, center_y: float) -> float:
        faint = QColor(PALETTE.text_faint)
        if self.unavailable:
            small = QFont(self.font())
            small.setPointSizeF(small.pointSizeF() * 0.9)
            painter.setFont(small)
            painter.setPen(faint)
            align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            painter.drawText(QRectF(right - 90, center_y - 10, 90, 20), align, "unavailable")
            return 90.0
        if self.listen is not None:
            color = QColor(PALETTE.accent) if self.level >= HEARD else faint
            draw_level_bars(painter, QRectF(right - 26, center_y - 9, 26, 18), self.level, color)
            return 26.0
        return 0.0


class MicPicker(PopupList):
    """The microphones with live levels; clicking one chooses it (``chosen(name)``)."""

    settings_requested = Signal()

    def __init__(self, current: str, monitor: MicMonitor, parent: QWidget | None = None) -> None:
        footer = (
            "Speak: the bars move for the microphones that hear you. Nothing is recorded. "
            + PopupList.link("settings", "Voice settings…")
        )
        super().__init__("Microphone for dictation", parent, footer=footer)
        self.current = current
        self._monitor = monitor
        self.link_activated.connect(lambda _href: self.settings_requested.emit())
        self.set_status("Looking for microphones…")
        monitor.found.connect(self._on_found)
        monitor.level.connect(self._on_level)
        monitor.failed.connect(self._on_failed)
        monitor.lookup()

    def _on_found(self, mics: list[Microphone], default: str) -> None:
        if self.is_closed:
            return
        names = [mic.name for mic in mics]
        default_listen = default if default in names else ""
        default_label = next((mic.label for mic in mics if mic.name == default), default)
        rows = [MicRow("", DEFAULT_MIC, default_label or f"The microphone {OS_NAME} uses", listen=default_listen)]
        rows += [MicRow(mic.name, mic.label, listen=mic.name) for mic in mics]
        if self.current and self.current not in names:
            rows.append(MicRow(self.current, self.current, f"Not connected: Sidelight uses the {DEFAULT_MIC}", listen=None))
        for row in rows:
            row.setChecked(row.name == self.current)
        self.set_status("" if mics else "No microphones found. Plug one in, then open this again.")
        self.set_rows(rows)
        if mics:
            self._monitor.start(names + ([""] if not default_listen else []))

    def _on_level(self, name: str, level: float) -> None:
        for row in self.rows:
            if isinstance(row, MicRow) and row.listen == name:
                row.set_level(level)

    def _on_failed(self, name: str) -> None:
        for row in self.rows:
            if isinstance(row, MicRow) and row.listen == name:
                row.set_unavailable()

    def on_closed(self) -> None:
        self._monitor.stop()
