"""Turns traffic video and a setup into counts, turning movements, density and congestion over time.

A setup has one counting line, up to four zones and optionally two to six junction gates. For each sampled frame: detect
vehicles (app/detect.py), update the tracker (app/track.py), count tracks whose road contact point crosses the line,
note which gates each track crosses, and measure each zone. Results are grouped into time steps.

Gates: a vehicle's trip runs from the first gate it crosses to the last different one. With a gate on each arm of a
junction that gives an origin–destination table (left turns, right turns, straight on) without knowing the layout.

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
WINDOWS = (5, 10, 15, 30, 60, 300, 900)  # time-step lengths in seconds; the long ones are for live cameras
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
    gates = []
    for g in (s.get("gates") or [])[:6]:
        ga, gb = pt(g.get("a")), pt(g.get("b"))
        if np.hypot(ga[0] - gb[0], ga[1] - gb[1]) < 0.03:
            raise ValueError("A gate is too short.")
        gates.append({"name": (str(g.get("name") or "").strip() or f"Arm {len(gates) + 1}")[:40], "a": ga, "b": gb})
    if len(gates) == 1:
        raise ValueError("Add at least two gates to count turns, or remove the gate.")
    fps = int(s.get("fps") or base["fps"])
    window = int(s.get("window") or base["window"])
    conf = float(s.get("conf") or base["conf"])
    if fps not in (2, 5, 10, 15) or window not in WINDOWS or not 0.15 <= conf <= 0.8:
        raise ValueError("Unsupported analysis settings.")
    return {"line": {"a": a, "b": b, "names": names}, "zones": zones, "gates": gates, "fps": fps, "window": window,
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


class Engine:
    """Feed it frames one at a time; ask it for a report whenever you like. Used for whole videos and live cameras."""

    def __init__(self, setup: dict, w: int, h: int, keep_frames: bool = True, max_windows: int | None = None):
        self.setup, self.w, self.h = setup, w, h
        self.keep_frames, self.max_windows = keep_frames, max_windows
        self.a, self.b = to_px([setup["line"]["a"], setup["line"]["b"]], w, h)
        self.zones = [(z["name"], to_px(z["points"], w, h)) for z in setup["zones"]]
        self.masks = [ZoneMask(p, w, h) for _, p in self.zones]
        self.gates = [(g["name"], *to_px([g["a"], g["b"]], w, h)) for g in setup.get("gates", [])]
        self.tracker = Tracker()
        self.frames: list[dict] = []
        self.events: list[dict] = []
        self.counted: set[int] = set()
        self.samples = defaultdict(lambda: {"vehicles": [], "occupancy": [], "speeds": defaultdict(list)})  # (window, zone)
        self.track_info: dict[int, dict] = {}
        self.analysed = 0
        self.last_t = 0.0
        self.live: list = []

    def _box(self, tr) -> list[float]:
        x1, y1, x2, y2 = (float(v) for v in tr.box)
        return [round(x1 / self.w, 4), round(y1 / self.h, 4), round(x2 / self.w, 4), round(y2 / self.h, 4)]

    def feed(self, frame: np.ndarray, t: float) -> list:
        setup = self.setup
        dets = det.detect(frame, conf=setup["conf"], tiled=setup["tiled"])
        live = self.tracker.step(dets, t)
        self.live, self.last_t = live, t
        self.analysed += 1
        win = int(t // setup["window"])
        row = []
        for tr in live:
            box = self._box(tr)
            row.append([tr.id, tr.label, *box])
            ti = self.track_info.setdefault(tr.id, {"first": round(t, 2), "gates": []})
            ti["last"] = round(t, 2)
            ti["label"] = tr.label
            if len(tr.path) < 2:
                continue
            moves = list(zip(tr.path[-3:-1], tr.path[-2:]))  # every move since confirmation, so fast vehicles can't skip
            if tr.id not in self.counted:
                for (_, ax, ay), (_, bx, by) in moves:
                    d = crossing(self.a, self.b, (ax, ay), (bx, by))
                    if d:
                        self.counted.add(tr.id)
                        self.events.append({"t": round(t, 2), "id": tr.id, "label": det.VEHICLES[tr.label],
                                            "direction": 0 if d > 0 else 1, "box": box})
                        break
            seen = {g for _, g in ti["gates"]}
            for gi, (_, ga, gb) in enumerate(self.gates):
                if gi in seen:
                    continue
                if any(crossing(ga, gb, (ax, ay), (bx, by)) for (_, ax, ay), (_, bx, by) in moves):
                    ti["gates"].append((round(t, 2), gi))
        if self.keep_frames:
            self.frames.append({"t": round(t, 2), "v": row})
        boxes = np.array([tr.box for tr in live]).reshape(-1, 4)
        for zi, (_, poly) in enumerate(self.zones):
            in_zone = [i for i, tr in enumerate(live) if inside(poly, tr.anchor())]
            s = self.samples[(win, zi)]
            s["vehicles"].append(len(in_zone))
            s["occupancy"].append(self.masks[zi].occupancy(boxes[in_zone]))
            for i in in_zone:
                tr = live[i]
                sp = track_speed(tr.path, tr.box[3] - tr.box[1])
                if sp is not None:
                    s["speeds"][tr.id].append(sp)
        if self.max_windows:  # live: forget old time steps and old vehicles
            old = win - self.max_windows
            for key in [k for k in self.samples if k[0] < old]:
                del self.samples[key]
            horizon = (old + 1) * setup["window"]
            self.events = [e for e in self.events if e["t"] >= horizon]
            for tid in [k for k, v in self.track_info.items() if v["last"] < horizon]:
                del self.track_info[tid]
                self.counted.discard(tid)
        return live

    def trips(self) -> list[dict]:
        """Vehicles that crossed two different gates: from the first gate to the last."""
        out = []
        for tid, ti in self.track_info.items():
            gates = ti["gates"]
            if len(gates) >= 2 and gates[0][1] != gates[-1][1]:
                out.append({"id": tid, "label": det.VEHICLES[ti["label"]], "from": gates[0][1], "to": gates[-1][1],
                            "t_in": gates[0][0], "t_out": gates[-1][0]})
        return sorted(out, key=lambda x: x["t_out"])

    def report(self, duration: float, meta: dict | None = None) -> dict:
        setup, zones, events = self.setup, self.zones, self.events
        win_s = setup["window"]
        last_win = max(0, int(np.ceil(duration / win_s)) - 1) if duration > 0 else 0
        first_win = max(0, last_win - self.max_windows + 1) if self.max_windows else 0
        refs = []
        for zi in range(len(zones)):
            per_track = defaultdict(list)
            for (wi, z), s in self.samples.items():
                if z == zi:
                    for tid, v in s["speeds"].items():
                        per_track[tid] += v
            refs.append(reference_speed([float(statistics.median(v)) for v in per_track.values()]))
        trips = self.trips()
        windows = []
        for wi in range(first_win, last_win + 1):
            start, end = wi * win_s, min(duration, (wi + 1) * win_s)
            flow = [sum(1 for e in events if e["direction"] == d and start <= e["t"] < end) for d in (0, 1)]
            zrows = []
            for zi, (name, _) in enumerate(zones):
                s = self.samples.get((wi, zi), {"vehicles": [], "occupancy": [], "speeds": {}})
                veh = float(np.mean(s["vehicles"])) if s["vehicles"] else 0.0
                occ = float(np.mean(s["occupancy"])) if s["occupancy"] else 0.0
                per_vehicle = [float(statistics.median(v)) for v in s["speeds"].values()]
                spd = float(statistics.median(per_vehicle)) if per_vehicle else None
                zrows.append({"name": name, "vehicles": round(veh, 2), "occupancy": round(occ, 4),
                              "speed": None if spd is None else round(spd, 2),
                              "stopped": sum(v < STOPPED_SPEED for v in per_vehicle),
                              "level": level_for(occ, per_vehicle, refs[zi])})
            overall = max((z["level"] for z in zrows), key=LEVELS.index, default="free")
            row = {"start": round(start, 2), "end": round(end, 2), "flow": flow, "zones": zrows, "level": overall}
            if self.gates:
                row["trips"] = sum(1 for tp in trips if start <= tp["t_out"] < end)
            windows.append(row)

        names = setup["line"]["names"]
        by_class = Counter(e["label"] for e in events)
        by_dir = [sum(1 for e in events if e["direction"] == d) for d in (0, 1)]
        peak = max(windows, key=lambda x: sum(x["flow"])) if windows else None
        span = (duration - first_win * win_s) if self.max_windows else duration
        minutes = max(span / 60, 1e-9)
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
            "meta": {"width": self.w, "height": self.h, "duration": round(duration, 2), "frames_analysed": self.analysed,
                     "model": "YOLOX-s (COCO)", "classes": {str(k): v for k, v in det.VEHICLES.items()}, **(meta or {})},
            "setup": setup,
            "frames": self.frames,
            "events": events,
            "windows": windows,
            "totals": {"vehicles": len(events), "by_direction": by_dir, "names": names, "by_class": dict(by_class.most_common()),
                       "per_minute": round(len(events) / minutes, 1), "tracks_seen": len(self.track_info),
                       "peak": peak and {"start": peak["start"], "end": peak["end"], "count": sum(peak["flow"])}},
            "zones": zone_summary,
        }
        if self.gates:
            result["junction"] = junction(self.gates, trips, self.track_info)
        result["summary"] = summarise(result)
        return result


def junction(gates, trips: list[dict], track_info: dict) -> dict:
    names = [g[0] for g in gates]
    n = len(names)
    matrix = [[0] * n for _ in range(n)]
    by_class = [[Counter() for _ in range(n)] for _ in range(n)]
    for tp in trips:
        matrix[tp["from"]][tp["to"]] += 1
        by_class[tp["from"]][tp["to"]][tp["label"]] += 1
    crossings = [0] * n
    one_gate = [0] * n  # crossed one gate only: came in or left while out of view
    for ti in track_info.values():
        for _, gi in ti["gates"]:
            crossings[gi] += 1
        if len({gi for _, gi in ti["gates"]}) == 1:
            one_gate[ti["gates"][0][1]] += 1
    return {"names": names, "matrix": matrix, "trips": trips, "crossings": crossings, "one_gate": one_gate,
            "by_class": [[dict(c) for c in row] for row in by_class]}


def run(path: str, setup: dict, progress=None, cancelled=lambda: False) -> dict:
    started = time.time()
    info = probe(path)
    w, h, src_fps = info["width"], info["height"], info["fps"]
    step = max(1, round(src_fps / setup["fps"]))
    engine = Engine(setup, w, h)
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
            if i % step == 0:
                engine.feed(frame, i / src_fps)
                if progress and engine.analysed % 5 == 0:
                    progress(min(0.99, i / total))
            i += 1
    finally:
        cap.release()
    duration = info["duration"] or (i / src_fps)
    return engine.report(duration, {"fps": src_fps, "sample_fps": round(src_fps / step, 2),
                                    "seconds": round(time.time() - started, 1)})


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
    j = r.get("junction")
    if j:
        n = len(j["trips"])
        if n:
            flows = sorted(((j["matrix"][a][b], a, b) for a in range(len(j["names"])) for b in range(len(j["names"])) if a != b),
                           reverse=True)
            top = flows[0]
            out.append(f"{n} vehicles went through the junction. The busiest movement was {j['names'][top[1]]} to "
                       f"{j['names'][top[2]]}, with {top[0]}.")
        else:
            out.append("No vehicle was seen crossing two different gates.")
    for z in r["zones"]:
        worst = LEVEL_TEXT[z["worst"]].lower()
        free = z["levels"].get("free", 0)
        out.append(f"{z['name']}: {'free-flowing' if free == 1 else f'free-flowing {free:.0%} of the time, at worst {worst}'}, "
                   f"{z['vehicles']:g} vehicles on average, {z['occupancy']:.0%} of the road covered.")
    return out
