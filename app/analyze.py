"""Turns a traffic video and a setup (one counting line, up to four zones) into counts, density and congestion over time.

For each sampled frame: detect vehicles (app/detect.py), update the tracker (app/track.py), count tracks whose road
contact point crosses the line, and measure each zone. Results are grouped into time windows.

Congestion uses three signals, none of which needs a calibrated camera:
- occupancy: the share of a zone's road surface covered by vehicles;
- stopped vehicles: a vehicle whose road contact point moves less than a fraction of its own size per second;
- relative speed: a zone's typical speed in a window compared with that zone's normal speed over the whole video.
Speeds are in vehicle sizes per second (movement divided by box height), which removes some perspective but is not km/h
and isn't comparable between zones, which is why speed is only compared with the same zone.
"""

from __future__ import annotations

import statistics
import time
from collections import Counter, defaultdict

import cv2
import numpy as np

from app import detect as det
from app.geometry import ZoneMask, crossing, inside, to_px
from app.track import Tracker

MAX_SECONDS = 180
LEVELS = ["free", "moderate", "heavy", "jammed"]
LEVEL_TEXT = {"free": "Free flow", "moderate": "Moderate", "heavy": "Heavy", "jammed": "Jammed"}
# A zone's level in a window is the worst level any signal gives.
OCCUPANCY_LIMITS = [(0.45, "jammed"), (0.30, "heavy"), (0.15, "moderate")]  # share of the zone covered, at or above which
STOPPED_SPEED = 0.12  # sizes per second; below this a vehicle counts as stopped
STOPPED_LIMITS = [(0.5, "jammed"), (0.25, "heavy")]  # share of vehicles stopped, at or above which
RELATIVE_LIMITS = [(0.35, "heavy"), (0.6, "moderate")]  # speed ÷ the zone's normal speed, below which
CRAWL_REFERENCE = 0.25  # if a zone's normal speed is below this, the whole video is a crawl: at least heavy


class VideoProblem(ValueError):
    pass


def default_setup() -> dict:
    return {
        "line": {"a": [0.05, 0.75], "b": [0.95, 0.75], "names": ["Direction A", "Direction B"]},
        "zones": [{"name": "Road", "points": [[0.0, 0.45], [1.0, 0.45], [1.0, 1.0], [0.0, 1.0]]}],
        "fps": 5, "window": 5, "conf": 0.3, "tiled": False,
    }


def clean_setup(s: dict | None) -> dict:
    """Validate a setup from the web app. Raises ValueError with a readable message."""
    base = default_setup()
    s = s or {}

    def pt(p):
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError("Each point needs an x and a y.")
        x, y = float(p[0]), float(p[1])
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("Points must be inside the frame.")
        return [round(x, 4), round(y, 4)]

    line = s.get("line") or base["line"]
    a, b = pt(line.get("a")), pt(line.get("b"))
    if np.hypot(a[0] - b[0], a[1] - b[1]) < 0.05:
        raise ValueError("The counting line is too short.")
    names = [str(n or "").strip()[:40] for n in (line.get("names") or [])][:2]
    names = [n or d for n, d in zip(names + ["", ""], base["line"]["names"])]
    zones = []
    for z in (s.get("zones") if s.get("zones") is not None else base["zones"])[:4]:
        pts = [pt(p) for p in (z.get("points") or [])][:20]
        if len(pts) < 3:
            raise ValueError("A zone needs at least three corners.")
        if cv2.contourArea(np.array(pts, np.float32)) < 0.005:
            raise ValueError("A zone is too small.")
        zones.append({"name": (str(z.get("name") or "").strip() or f"Zone {len(zones) + 1}")[:40], "points": pts})
    fps = int(s.get("fps") or base["fps"])
    window = int(s.get("window") or base["window"])
    conf = float(s.get("conf") or base["conf"])
    if fps not in (5, 10, 15) or window not in (5, 10, 15, 30, 60) or not 0.15 <= conf <= 0.8:
        raise ValueError("Unsupported analysis settings.")
    return {"line": {"a": a, "b": b, "names": names}, "zones": zones, "fps": fps, "window": window,
            "conf": round(conf, 2), "tiled": bool(s.get("tiled"))}


def probe(path: str) -> dict:
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            raise VideoProblem("This file couldn't be read as a video. Try an MP4.")
        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        ok, frame = cap.read()
        if not ok or fps <= 0 or w < 160 or h < 120:
            raise VideoProblem("This video has no readable frames.")
        duration = n / fps if n > 0 else 0
        if duration > MAX_SECONDS:
            raise VideoProblem(f"The video is {duration / 60:.1f} minutes long. Use a clip of {MAX_SECONDS // 60} minutes or less.")
        return {"fps": round(fps, 3), "frames": n, "width": w, "height": h, "duration": round(duration, 2), "first": frame}
    finally:
        cap.release()


def worse(a: str, b: str) -> str:
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def reference_speed(speeds: list[float]) -> float | None:
    """A zone's normal speed: the 85th percentile of its moving vehicles' speeds. None if too few were seen."""
    moving = [v for v in speeds if v >= STOPPED_SPEED]
    return float(np.percentile(moving, 85)) if len(moving) >= 5 else None


def level_for(occupancy: float, speeds: list[float], reference: float | None) -> str:
    """speeds: one typical speed per vehicle seen in the zone during the window."""
    lvl = "free"
    for limit, name in OCCUPANCY_LIMITS:
        if occupancy >= limit:
            lvl = worse(lvl, name)
            break
    if len(speeds) >= 2:
        stopped = sum(v < STOPPED_SPEED for v in speeds) / len(speeds)
        for limit, name in STOPPED_LIMITS:
            if stopped >= limit:
                lvl = worse(lvl, name)
                break
    if reference is not None and len(speeds) >= 3:
        if reference < CRAWL_REFERENCE:
            lvl = worse(lvl, "heavy")
        ratio = statistics.median(speeds) / reference
        for limit, name in RELATIVE_LIMITS:
            if ratio < limit:
                lvl = worse(lvl, name)
                break
    return lvl


def track_speed(path: list, box_h: float, span: float = 1.0) -> float | None:
    """Lengths per second over the last `span` seconds of a track."""
    if len(path) < 2 or box_h <= 4:
        return None
    t1, x1, y1 = path[-1]
    older = [p for p in path if t1 - p[0] >= span * 0.5]
    if not older:
        return None
    t0, x0, y0 = min(older, key=lambda p: abs(t1 - p[0] - span))
    if t1 - t0 <= 0:
        return None
    return float(np.hypot(x1 - x0, y1 - y0) / (t1 - t0) / box_h)


def run(path: str, setup: dict, progress=None, cancelled=lambda: False) -> dict:
    started = time.time()
    info = probe(path)
    w, h, src_fps = info["width"], info["height"], info["fps"]
    step = max(1, round(src_fps / setup["fps"]))
    a, b = to_px([setup["line"]["a"], setup["line"]["b"]], w, h)
    zones = [(z["name"], to_px(z["points"], w, h)) for z in setup["zones"]]
    masks = [ZoneMask(p, w, h) for _, p in zones]

    tracker = Tracker()
    frames, events = [], []
    counted: set[int] = set()
    samples = defaultdict(lambda: {"vehicles": [], "occupancy": [], "speeds": defaultdict(list)})  # (window, zone)
    track_info: dict[int, dict] = {}

    cap = cv2.VideoCapture(path)
    total = info["frames"] or int(info["duration"] * src_fps) or 1
    i = 0
    try:
        while True:
            if cancelled():
                raise InterruptedError("Cancelled.")
            ok, frame = cap.read()
            if not ok:
                break
            if i % step:
                i += 1
                continue
            t = i / src_fps
            dets = det.detect(frame, conf=setup["conf"], tiled=setup["tiled"])
            live = tracker.step(dets, t)
            win = int(t // setup["window"])
            row = []
            for tr in live:
                x1, y1, x2, y2 = (float(v) for v in tr.box)
                row.append([tr.id, tr.label, round(x1 / w, 4), round(y1 / h, 4), round(x2 / w, 4), round(y2 / h, 4)])
                ti = track_info.setdefault(tr.id, {"first": round(t, 2), "labels": Counter()})
                ti["last"] = round(t, 2)
                ti["labels"][tr.label] += 1
                if tr.id not in counted and len(tr.path) >= 2:
                    # Check every move since the track was confirmed, so a fast vehicle can't skip the line.
                    for (_, ax, ay), (_, bx, by) in zip(tr.path[-3:-1], tr.path[-2:]):
                        d = crossing(a, b, (ax, ay), (bx, by))
                        if d:
                            counted.add(tr.id)
                            direction = 0 if d > 0 else 1
                            events.append({"t": round(t, 2), "id": tr.id, "label": det.VEHICLES[tr.label], "direction": direction,
                                           "box": [round(x1 / w, 4), round(y1 / h, 4), round(x2 / w, 4), round(y2 / h, 4)]})
                            ti["direction"] = direction
                            break
            frames.append({"t": round(t, 2), "v": row})
            boxes = np.array([tr.box for tr in live]).reshape(-1, 4)
            for zi, (name, poly) in enumerate(zones):
                in_zone = [tr for tr in live if inside(poly, tr.anchor())]
                s = samples[(win, zi)]
                s["vehicles"].append(len(in_zone))
                s["occupancy"].append(masks[zi].occupancy(boxes[[live.index(tr) for tr in in_zone]] if in_zone else boxes[:0]))
                for tr in in_zone:
                    sp = track_speed(tr.path, tr.box[3] - tr.box[1])
                    if sp is not None:
                        s["speeds"][tr.id].append(sp)
            if progress and len(frames) % 5 == 0:
                progress(min(0.99, i / total))
            i += 1
    finally:
        cap.release()

    duration = info["duration"] or (i / src_fps)
    names = setup["line"]["names"]
    n_win = max(1, int(np.ceil(duration / setup["window"])))
    refs = []
    for zi in range(len(zones)):
        per_track = defaultdict(list)
        for (wi, z), s in samples.items():
            if z == zi:
                for tid, v in s["speeds"].items():
                    per_track[tid] += v
        refs.append(reference_speed([float(statistics.median(v)) for v in per_track.values()]))
    windows = []
    for wi in range(n_win):
        start, end = wi * setup["window"], min(duration, (wi + 1) * setup["window"])
        flow = [sum(1 for e in events if e["direction"] == d and start <= e["t"] < end) for d in (0, 1)]
        zrows = []
        for zi, (name, _) in enumerate(zones):
            s = samples.get((wi, zi), {"vehicles": [], "occupancy": [], "speeds": {}})
            veh = float(np.mean(s["vehicles"])) if s["vehicles"] else 0.0
            occ = float(np.mean(s["occupancy"])) if s["occupancy"] else 0.0
            per_vehicle = [float(statistics.median(v)) for v in s["speeds"].values()]
            spd = float(statistics.median(per_vehicle)) if per_vehicle else None
            zrows.append({"name": name, "vehicles": round(veh, 2), "occupancy": round(occ, 4),
                          "speed": None if spd is None else round(spd, 2),
                          "stopped": sum(v < STOPPED_SPEED for v in per_vehicle),
                          "level": level_for(occ, per_vehicle, refs[zi])})
        overall = max((z["level"] for z in zrows), key=LEVELS.index, default="free")
        windows.append({"start": round(start, 2), "end": round(end, 2), "flow": flow, "zones": zrows, "level": overall})

    by_class = Counter(e["label"] for e in events)
    by_dir = [sum(1 for e in events if e["direction"] == d) for d in (0, 1)]
    peak = max(windows, key=lambda x: sum(x["flow"])) if windows else None
    minutes = max(duration / 60, 1e-9)
    zone_summary = []
    for zi, (name, _) in enumerate(zones):
        rows = [wd["zones"][zi] for wd in windows]
        speeds = [r["speed"] for r in rows if r["speed"] is not None]
        share = Counter(r["level"] for r in rows)
        zone_summary.append({
            "name": name,
            "vehicles": round(float(np.mean([r["vehicles"] for r in rows])), 2) if rows else 0,
            "occupancy": round(float(np.mean([r["occupancy"] for r in rows])), 4) if rows else 0,
            "speed": round(float(statistics.median(speeds)), 2) if speeds else None,
            "normal_speed": None if refs[zi] is None else round(refs[zi], 2),
            "levels": {lv: round(share[lv] / len(rows), 3) for lv in LEVELS} if rows else {},
            "worst": max((r["level"] for r in rows), key=LEVELS.index, default="free"),
        })

    result = {
        "meta": {"width": w, "height": h, "fps": src_fps, "duration": round(duration, 2), "sample_fps": round(src_fps / step, 2),
                 "frames_analysed": len(frames), "seconds": round(time.time() - started, 1), "model": "YOLOX-s (COCO)",
                 "classes": {str(k): v for k, v in det.VEHICLES.items()}},
        "setup": setup,
        "frames": frames,
        "events": events,
        "windows": windows,
        "totals": {"vehicles": len(events), "by_direction": by_dir, "names": names, "by_class": dict(by_class.most_common()),
                   "per_minute": round(len(events) / minutes, 1), "tracks_seen": len(track_info),
                   "peak": peak and {"start": peak["start"], "end": peak["end"], "count": sum(peak["flow"])}},
        "zones": zone_summary,
    }
    result["summary"] = summarise(result)
    return result


def _clock(s: float) -> str:
    return f"{int(s // 60)}:{int(s % 60):02d}"


def summarise(r: dict) -> list[str]:
    """Plain sentences built from the numbers; no model involved."""
    t = r["totals"]
    out = []
    if t["vehicles"]:
        classes = ", ".join(f"{n} {k}{'s' if n != 1 else ''}" for k, n in t["by_class"].items())
        out.append(f"{t['vehicles']} vehicles crossed the line in {_clock(r['meta']['duration'])} ({classes}), "
                   f"about {t['per_minute']:g} a minute.")
        a, b = t["by_direction"]
        if a + b:
            out.append(f"{t['names'][0]}: {a}. {t['names'][1]}: {b}.")
        if t["peak"] and t["peak"]["count"] > 1:
            out.append(f"Busiest stretch: {_clock(t['peak']['start'])}–{_clock(t['peak']['end'])}, {t['peak']['count']} vehicles.")
    else:
        out.append("No vehicles crossed the counting line.")
    for z in r["zones"]:
        worst = LEVEL_TEXT[z["worst"]].lower()
        free = z["levels"].get("free", 0)
        out.append(f"{z['name']}: {'free-flowing' if free == 1 else f'free-flowing {free:.0%} of the time, at worst {worst}'}, "
                   f"{z['vehicles']:g} vehicles on average, {z['occupancy']:.0%} of the road covered.")
    return out
