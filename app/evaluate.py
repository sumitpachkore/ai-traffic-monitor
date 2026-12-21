"""Measure counting accuracy against a hand count.

1. Make a slit-scan of the counting line: one image where each row is the line's pixels in one frame, time running
   down. Every vehicle that crosses leaves one smear, so counting by hand takes minutes, not a re-watch of the video.

       python -m app.evaluate slit VIDEO SETUP.json OUT.jpg

2. Write down each crossing (time, direction, vehicle type) in a truth file:

       {"video": "...", "source": "...", "counted_by": "...", "crossings": [{"t": 5.2, "direction": 0, "label": "car"}]}

   Direction 0 is the line's direction A, 1 is direction B.

3. Score the app against it:

       python -m app.evaluate score VIDEO SETUP.json TRUTH.json [--fps 5] [--json OUT.json]

A counted crossing matches a true one if the direction is the same and the times are within TOLERANCE seconds; each
true crossing matches at most one counted one. Reports precision, recall, count error and vehicle-type agreement.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

from app import analyze

TOLERANCE = 1.0


def match(found: list[dict], truth: list[dict], tolerance: float = TOLERANCE) -> dict:
    """Pair counted crossings with true ones by time, closest first, same direction only."""
    pairs = sorted(
        ((abs(f["t"] - g["t"]), i, j) for i, f in enumerate(found) for j, g in enumerate(truth)
         if f["direction"] == g["direction"] and abs(f["t"] - g["t"]) <= tolerance),
        key=lambda x: x[0])
    used_f, used_t, matched = set(), set(), []
    for _, i, j in pairs:
        if i in used_f or j in used_t:
            continue
        used_f.add(i)
        used_t.add(j)
        matched.append((i, j))
    tp = len(matched)
    fp = len(found) - tp
    fn = len(truth) - tp
    labelled = [(found[i]["label"], truth[j]["label"]) for i, j in matched if truth[j].get("label")]
    same_type = sum(a == b for a, b in labelled)
    per_dir = []
    for d in (0, 1):
        per_dir.append({"truth": sum(g["direction"] == d for g in truth), "counted": sum(f["direction"] == d for f in found)})
    return {
        "truth": len(truth), "counted": len(found), "matched": tp, "extra": fp, "missed": fn,
        "precision": round(tp / len(found), 3) if found else (1.0 if not truth else 0.0),
        "recall": round(tp / len(truth), 3) if truth else 1.0,
        "count_error": len(found) - len(truth),
        "type_agreement": round(same_type / len(labelled), 3) if labelled else None,
        "by_direction": per_dir,
        "missed_times": sorted(truth[j]["t"] for j in range(len(truth)) if j not in used_t),
        "extra_times": sorted(found[i]["t"] for i in range(len(found)) if i not in used_f),
        "type_mismatches": [{"t": truth[j]["t"], "truth": truth[j]["label"], "counted": found[i]["label"]}
                            for i, j in matched if truth[j].get("label") and found[i]["label"] != truth[j]["label"]],
    }


def slit_scan(video: str, setup: dict, out: str, width: int = 1000) -> dict:
    """Sample the counting line in every frame and stack the samples, with a time mark every second."""
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    (ax, ay), (bx, by) = setup["line"]["a"], setup["line"]["b"]
    xs = np.linspace(ax * (w - 1), bx * (w - 1), width).astype(np.float32)
    ys = np.linspace(ay * (h - 1), by * (h - 1), width).astype(np.float32)
    rows = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        rows.append(cv2.remap(frame, xs[None], ys[None], cv2.INTER_LINEAR)[0])
    cap.release()
    if not rows:
        raise SystemExit("No frames could be read.")
    img = np.array(rows)
    scale = max(1, round(1500 / len(rows)))  # stretch short clips so each second is tall enough to read
    img = cv2.resize(img, (width, len(rows) * scale), interpolation=cv2.INTER_NEAREST)
    pad = np.full((img.shape[0], 60, 3), 255, np.uint8)
    for s in range(int(len(rows) / fps) + 1):
        y = int(s * fps * scale)
        cv2.line(pad, (44, y), (60, y), (0, 0, 0), 1)
        cv2.putText(pad, f"{s}s", (2, y + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 0, 0), 1, cv2.LINE_AA)
    cv2.imwrite(out, np.hstack([pad, img]))
    return {"frames": len(rows), "fps": fps, "rows_per_second": fps * scale}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.evaluate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("slit", help="make a slit-scan image of the counting line")
    s1.add_argument("video")
    s1.add_argument("setup")
    s1.add_argument("out")
    s2 = sub.add_parser("score", help="score the app against a hand count")
    s2.add_argument("video")
    s2.add_argument("setup")
    s2.add_argument("truth")
    s2.add_argument("--fps", type=int, default=5)
    s2.add_argument("--json", help="write the full report here")
    a = ap.parse_args(argv)
    setup = analyze.clean_setup(json.loads(Path(a.setup).read_text("utf-8")))
    if a.cmd == "slit":
        info = slit_scan(a.video, setup, a.out)
        print(f"Wrote {a.out}: {info['frames']} frames, {info['rows_per_second']:.0f} rows per second of video.")
        return
    truth = json.loads(Path(a.truth).read_text("utf-8"))
    result = analyze.run(a.video, setup | {"fps": a.fps})
    score = match(result["events"], truth["crossings"])
    report = {"video": truth.get("video", a.video), "fps": a.fps, "seconds": result["meta"]["seconds"], **score}
    print(json.dumps({k: v for k, v in report.items()}, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1), "utf-8")


if __name__ == "__main__":
    sys.exit(main())
