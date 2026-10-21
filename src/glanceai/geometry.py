"""Plain integer rectangle used for physical (device-pixel) screen coordinates."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rect:
    """Axis-aligned rectangle; ``right``/``bottom`` are exclusive."""

    x: int
    y: int
    w: int
    h: int

    @classmethod
    def from_ltrb(cls, left: float, top: float, right: float, bottom: float) -> Rect:
        return cls(int(left), int(top), int(right - left), int(bottom - top))

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def is_empty(self) -> bool:
        return self.w <= 0 or self.h <= 0

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom

    def intersected(self, other: Rect) -> Rect | None:
        left, top = max(self.x, other.x), max(self.y, other.y)
        right, bottom = min(self.right, other.right), min(self.bottom, other.bottom)
        if right <= left or bottom <= top:
            return None
        return Rect.from_ltrb(left, top, right, bottom)

    def translated(self, dx: int, dy: int) -> Rect:
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def centered_box(self, px: int, py: int, w: int, h: int) -> Rect:
        """A ``w``x``h`` box centred on (px, py), shifted to stay inside this rect where possible."""
        w, h = min(w, self.w), min(h, self.h)
        x = min(max(px - w // 2, self.x), self.right - w)
        y = min(max(py - h // 2, self.y), self.bottom - h)
        return Rect(x, y, w, h)
