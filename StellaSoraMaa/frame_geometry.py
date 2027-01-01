"""Normalize any windowed Maa capture to the established 1280x720 model space.

Maa FramePool returns a BGR frame whose width follows the game window's client
aspect while its height is 720.  The game is responsive outside 16:9: HUD
buttons may even sit on top of dark margins.  Cropping dark rows therefore
removed real controls in real 800x600 captures.

Instead, perception gets the whole frame resampled in memory to 1280x720;
input coordinates are mapped back through the exact inverse transform.  OCR
and the established offline policy continue to consume their proven canonical
coordinate space.  No window is moved, resized, activated or minimized here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np


TARGET_WIDTH = 1280
TARGET_HEIGHT = 720
MIN_NORMALIZABLE_HEIGHT = 240
MIN_NORMALIZABLE_WIDTH = 320


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


@dataclass(frozen=True)
class FrameGeometry:
    """Geometry of one Maa frame and its bijection to 1280x720."""

    native_width: int
    native_height: int
    mode: str  # "identity", "pad" or "fit"

    @classmethod
    def from_frame(cls, frame: Any) -> "FrameGeometry | None":
        a = np.asarray(frame)
        if a.ndim not in (2, 3) or a.shape[0] <= 0 or a.shape[1] <= 0:
            return None
        h, w = int(a.shape[0]), int(a.shape[1])
        if h < MIN_NORMALIZABLE_HEIGHT or w < MIN_NORMALIZABLE_WIDTH:
            return None
        if h == TARGET_HEIGHT and w == TARGET_WIDTH:
            return cls(w, h, "identity")
        # Avoid an unnecessary resample on the very common 1279x720 capture.
        if abs(h - TARGET_HEIGHT) <= 2 and abs(w - TARGET_WIDTH) <= 2:
            return cls(w, h, "pad")
        return cls(w, h, "fit")

    @property
    def canonical(self) -> bool:
        return self.mode == "identity"

    def normalize(self, frame: Any) -> np.ndarray:
        """Return the whole captured frame as a 1280x720 BGR view."""
        a = np.asarray(frame)
        if self.mode == "identity":
            return a
        if self.mode == "pad":
            shape = (TARGET_HEIGHT, TARGET_WIDTH) + a.shape[2:]
            out = np.empty(shape, dtype=a.dtype)
            hh = min(self.native_height, TARGET_HEIGHT)
            ww = min(self.native_width, TARGET_WIDTH)
            out[:hh, :ww] = a[:hh, :ww]
            if hh < TARGET_HEIGHT:
                out[hh:, :ww] = out[hh - 1:hh, :ww]
            if ww < TARGET_WIDTH:
                out[:, ww:] = out[:, ww - 1:ww]
            return np.ascontiguousarray(out)

        import cv2

        interpolation = cv2.INTER_AREA if self.native_width > TARGET_WIDTH else cv2.INTER_LINEAR
        out = cv2.resize(np.ascontiguousarray(a), (TARGET_WIDTH, TARGET_HEIGHT), interpolation=interpolation)
        return np.ascontiguousarray(out)

    def to_capture(self, x: float, y: float) -> tuple[int, int]:
        """Canonical 1280x720 input coordinate -> pixel in the Maa frame."""
        if self.mode in ("identity", "pad"):
            return _clamp(int(round(x)), 0, self.native_width - 1), _clamp(int(round(y)), 0, self.native_height - 1)
        return (
            _clamp(int(round(float(x) * self.native_width / TARGET_WIDTH)), 0, self.native_width - 1),
            _clamp(int(round(float(y) * self.native_height / TARGET_HEIGHT)), 0, self.native_height - 1),
        )

    def to_canonical(self, x: float, y: float) -> tuple[int, int]:
        """A pixel in the Maa frame -> canonical 1280x720 coordinate."""
        if self.mode in ("identity", "pad"):
            return _clamp(int(round(x)), 0, TARGET_WIDTH - 1), _clamp(int(round(y)), 0, TARGET_HEIGHT - 1)
        return (
            _clamp(int(round(float(x) * TARGET_WIDTH / self.native_width)), 0, TARGET_WIDTH - 1),
            _clamp(int(round(float(y) * TARGET_HEIGHT / self.native_height)), 0, TARGET_HEIGHT - 1),
        )
