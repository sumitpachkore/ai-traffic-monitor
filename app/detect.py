"""Vehicle detection with YOLOX-s (Apache-2.0), run through ONNX Runtime on the CPU.

The model is pre-trained on COCO. We keep its five road-vehicle classes. Vehicles in traffic footage are often small, so a
wide frame can be cut into overlapping square tiles; each tile is scaled to the model's 640×640 input, and the boxes are
merged back with non-maximum suppression.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODEL = Path(os.getenv("MODEL_PATH") or ROOT / "models" / "yolox_s.onnx")
SIZE = 640
# COCO class index → our label. Bicycles are kept: they share the road.
VEHICLES = {1: "bicycle", 2: "car", 3: "motorbike", 5: "bus", 7: "truck"}


class ModelMissing(RuntimeError):
    pass


@lru_cache(maxsize=1)
def session():
    if not MODEL.exists():
        raise ModelMissing(f"The model file is missing: {MODEL}. Run: python -m app.get_model")
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, (os.cpu_count() or 2) - 1)
    return ort.InferenceSession(str(MODEL), opts, providers=["CPUExecutionProvider"])


@lru_cache(maxsize=1)
def _grid():
    grids, strides = [], []
    for s in (8, 16, 32):
        n = SIZE // s
        ys, xs = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        grids.append(np.stack((xs, ys), 2).reshape(-1, 2))
        strides.append(np.full((n * n, 1), s))
    return np.concatenate(grids).astype(np.float32), np.concatenate(strides).astype(np.float32)


def _prep(img: np.ndarray) -> tuple[np.ndarray, float]:
    """Letterbox to 640×640 with grey padding, as YOLOX was trained (BGR, 0–255, no normalisation)."""
    h, w = img.shape[:2]
    r = min(SIZE / h, SIZE / w)
    out = np.full((SIZE, SIZE, 3), 114, np.uint8)
    out[: int(h * r), : int(w * r)] = cv2.resize(img, (int(w * r), int(h * r)), interpolation=cv2.INTER_LINEAR)
    return out.transpose(2, 0, 1)[None].astype(np.float32), r


def _decode(raw: np.ndarray, r: float, conf: float) -> np.ndarray:
    """Rows of x1, y1, x2, y2, score, class in the tile's own pixels."""
    grid, stride = _grid()
    p = raw[0]
    xy = (p[:, :2] + grid) * stride
    wh = np.exp(p[:, 2:4]) * stride
    cls_scores = p[:, 5:][:, list(VEHICLES)]
    cls_idx = cls_scores.argmax(1)
    score = p[:, 4] * cls_scores[np.arange(len(p)), cls_idx]
    keep = score >= conf
    if not keep.any():
        return np.zeros((0, 6), np.float32)
    xy, wh, score, cls_idx = xy[keep], wh[keep], score[keep], cls_idx[keep]
    boxes = np.concatenate([xy - wh / 2, xy + wh / 2], 1) / r
    labels = np.array(list(VEHICLES))[cls_idx]
    return np.concatenate([boxes, score[:, None], labels[:, None]], 1).astype(np.float32)


def nms(dets: np.ndarray, iou: float = 0.5) -> np.ndarray:
    """Class-agnostic: one vehicle shouldn't come out as both a car and a truck."""
    if len(dets) == 0:
        return dets
    boxes = [[float(x1), float(y1), float(x2 - x1), float(y2 - y1)] for x1, y1, x2, y2 in dets[:, :4]]
    idx = cv2.dnn.NMSBoxes(boxes, dets[:, 4].tolist(), 0.0, iou)
    return dets[np.array(idx).reshape(-1)] if len(idx) else dets[:0]


def tiles(w: int, h: int) -> list[tuple[int, int, int, int]]:
    """Square tiles of the frame's height, overlapping by at least 15%; one tile if the frame is about square."""
    if w <= h * 1.2:
        return [(0, 0, w, h)]
    side = h
    n = int(np.ceil((w - side * 0.15) / (side * 0.85)))
    step = (w - side) / max(1, n - 1)
    return [(int(round(i * step)), 0, side, h) for i in range(n)]


def detect(frame: np.ndarray, conf: float = 0.3, tiled: bool = True) -> np.ndarray:
    """Vehicle boxes in frame pixels: x1, y1, x2, y2, score, coco_class."""
    h, w = frame.shape[:2]
    sess = session()
    name = sess.get_inputs()[0].name
    out = []
    for x, y, tw, th in (tiles(w, h) if tiled else [(0, 0, w, h)]):
        inp, r = _prep(frame[y:y + th, x:x + tw])
        d = _decode(sess.run(None, {name: inp})[0], r, conf)
        if len(d):
            d[:, [0, 2]] += x
            d[:, [1, 3]] += y
            out.append(d)
    if not out:
        return np.zeros((0, 6), np.float32)
    d = nms(np.concatenate(out))
    d[:, [0, 2]] = d[:, [0, 2]].clip(0, w - 1)
    d[:, [1, 3]] = d[:, [1, 3]].clip(0, h - 1)
    return d
