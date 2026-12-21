"""Counting lines and zones. Coordinates are fractions of the frame (0–1), so a setup works at any resolution."""

from __future__ import annotations

import cv2
import numpy as np


def side(p1, p2, pt) -> float:
    """Which side of the line p1→p2 a point is on: the sign of the cross product."""
    return (p2[0] - p1[0]) * (pt[1] - p1[1]) - (p2[1] - p1[1]) * (pt[0] - p1[0])


def crossing(p1, p2, a, b) -> int:
    """+1 if the move a→b crosses segment p1–p2 from its negative side to its positive side, -1 the other way, 0 if not."""
    sa, sb = side(p1, p2, a), side(p1, p2, b)
    if sa == 0 or sb == 0 or (sa > 0) == (sb > 0):
        return 0
    # The movement must cross within the segment, not on its extension.
    if (side(a, b, p1) > 0) == (side(a, b, p2) > 0):
        return 0
    return 1 if sb > 0 else -1


def to_px(points, w: int, h: int) -> np.ndarray:
    return np.array([[x * w, y * h] for x, y in points], np.float32)


def inside(poly_px: np.ndarray, pt) -> bool:
    return cv2.pointPolygonTest(poly_px.reshape(-1, 1, 2), (float(pt[0]), float(pt[1])), False) >= 0


class ZoneMask:
    """Measures how much of a zone's road surface is covered by vehicle boxes, on a quarter-size grid."""

    def __init__(self, poly_px: np.ndarray, w: int, h: int, scale: float = 0.25):
        self.scale = scale
        self.size = (max(1, int(h * scale)), max(1, int(w * scale)))
        self.mask = np.zeros(self.size, np.uint8)
        cv2.fillPoly(self.mask, [np.round(poly_px * scale).astype(np.int32)], 1)
        self.area = int(self.mask.sum())

    def occupancy(self, boxes: np.ndarray) -> float:
        if self.area == 0 or len(boxes) == 0:
            return 0.0
        cover = np.zeros(self.size, np.uint8)
        for x1, y1, x2, y2 in np.round(np.asarray(boxes)[:, :4] * self.scale).astype(int):
            cover[max(0, y1):y2 + 1, max(0, x1):x2 + 1] = 1
        return float((cover & self.mask).sum() / self.area)
