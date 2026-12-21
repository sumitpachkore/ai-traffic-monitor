"""A small multi-object tracker: constant-velocity prediction plus greedy matching on box overlap.

Each confirmed track is one vehicle. Its class is the majority vote over its detections, so a car that is called a truck
in one frame stays a car.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

import numpy as np


def iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pairwise IoU of boxes a (N×4) and b (M×4)."""
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / (area_a[:, None] + area_b[None, :] - inter + 1e-9)


@dataclass
class Track:
    id: int
    box: np.ndarray
    t: float
    vel: np.ndarray = field(default_factory=lambda: np.zeros(4))  # box change per second
    votes: Counter = field(default_factory=Counter)
    hits: int = 1
    missed: int = 0
    path: list = field(default_factory=list)  # (t, x, y) of the bottom centre: where the vehicle touches the road
    score: float = 0.0

    @property
    def label(self) -> int:
        return self.votes.most_common(1)[0][0]

    def predict(self, t: float) -> np.ndarray:
        return self.box + self.vel * (t - self.t)

    def anchor(self) -> tuple[float, float]:
        return float((self.box[0] + self.box[2]) / 2), float(self.box[3])


class Tracker:
    def __init__(self, min_iou: float = 0.15, max_missed: int = 4, min_hits: int = 3):
        self.min_iou, self.max_missed, self.min_hits = min_iou, max_missed, min_hits
        self.tracks: list[Track] = []
        self.next_id = 1

    def step(self, dets: np.ndarray, t: float) -> list[Track]:
        """Update with one frame's detections (x1, y1, x2, y2, score, class). Returns confirmed tracks seen this frame."""
        preds = np.array([tr.predict(t) for tr in self.tracks]).reshape(-1, 4)
        boxes = dets[:, :4] if len(dets) else np.zeros((0, 4))
        lasts = np.array([tr.box for tr in self.tracks]).reshape(-1, 4)
        # Match against where a track was predicted to be and where it was last seen: a vehicle that turns sharply is
        # nowhere near its straight-line prediction, but still close to its last position.
        m = np.maximum(iou(preds, boxes), iou(lasts, boxes))
        # Fall back on centre distance for small, fast vehicles whose predicted box misses the new one.
        if len(preds) and len(boxes):
            pc = (preds[:, :2] + preds[:, 2:]) / 2
            dc = (boxes[:, :2] + boxes[:, 2:]) / 2
            size = np.maximum(preds[:, 2] - preds[:, 0], preds[:, 3] - preds[:, 1])
            lc = (lasts[:, :2] + lasts[:, 2:]) / 2
            dist = np.minimum(np.linalg.norm(pc[:, None] - dc[None], axis=2),
                              np.linalg.norm(lc[:, None] - dc[None], axis=2)) / (size[:, None] + 1e-9)
            m = np.where((m < self.min_iou) & (dist < 1.0), self.min_iou + 0.01 * (1 - dist), m)
            # Never let a track jump: the new box must be near where the track was last seen or was predicted to be.
            last = np.array([(tr.box[:2] + tr.box[2:]) / 2 for tr in self.tracks])
            jump = np.minimum(np.linalg.norm(last[:, None] - dc[None], axis=2), np.linalg.norm(pc[:, None] - dc[None], axis=2))
            limit = 1.5 * size[:, None] * (1 + np.array([tr.missed for tr in self.tracks]))[:, None]
            m = np.where(jump > limit, 0, m)
        matched_t, matched_d = set(), set()
        for flat in np.argsort(-m, axis=None):
            i, j = divmod(int(flat), m.shape[1])
            if m[i, j] < self.min_iou:
                break
            if i in matched_t or j in matched_d:
                continue
            matched_t.add(i)
            matched_d.add(j)
            tr, d = self.tracks[i], dets[j]
            dt = max(t - tr.t, 1e-3)
            new_vel = (d[:4] - tr.box) / dt
            tr.vel = new_vel if tr.hits == 1 else 0.6 * new_vel + 0.4 * tr.vel
            tr.box, tr.t, tr.score = d[:4].copy(), t, float(d[4])
            tr.votes[int(d[5])] += 1
            tr.hits += 1
            tr.missed = 0
            tr.path.append((t, *tr.anchor()))
        for i, tr in enumerate(self.tracks):
            if i not in matched_t:
                tr.missed += 1
        for j, d in enumerate(dets):
            if j not in matched_d:
                tr = Track(self.next_id, d[:4].copy(), t, score=float(d[4]))
                tr.votes[int(d[5])] += 1
                tr.path.append((t, *tr.anchor()))
                self.tracks.append(tr)
                self.next_id += 1
        self.tracks = [tr for tr in self.tracks if tr.missed <= self.max_missed]
        return [tr for tr in self.tracks if tr.missed == 0 and tr.hits >= self.min_hits]
