"""Live monitoring of a camera stream (RTSP, RTMP, HTTP or HLS), using the same engine as recorded videos.

A reader thread keeps only the newest frame, so a slow analysis never falls behind the camera: it skips frames instead.
Counts are kept per time step for the last MAX_WINDOWS steps. If the stream drops, the monitor reconnects with back-off.

Opening a URL from a visitor is risky on a public server: it could be pointed at addresses inside the server's own
network. So live cameras are off unless LIVE_STREAMS=1, private and local addresses are refused unless
ALLOW_PRIVATE_STREAMS=1, and only stream schemes are accepted. The built-in sample clip can always be played as a camera.
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import cv2
import numpy as np

from app import analyze, jobs

SCHEMES = {"rtsp", "rtsps", "rtmp", "http", "https"}
MAX_MONITORS = int(os.getenv("MAX_MONITORS") or 1)
MAX_WINDOWS = 96
# Stop a camera nobody has looked at for this long, so a closed browser tab doesn't keep the CPU busy forever.
# 0 keeps monitors running unattended.
IDLE_SECONDS = float(os.getenv("LIVE_IDLE_MINUTES") or 10) * 60
SAMPLE_URL = "sample"


def enabled() -> bool:
    return os.getenv("LIVE_STREAMS", "0") == "1"


def private_allowed() -> bool:
    return os.getenv("ALLOW_PRIVATE_STREAMS", "0") == "1"


class StreamProblem(ValueError):
    pass


def check_url(url: str) -> str:
    """Return the URL if it may be opened; raise StreamProblem with a readable reason if not."""
    url = (url or "").strip()
    if url == SAMPLE_URL:
        return url
    if not enabled():
        raise StreamProblem("Live cameras are turned off on this server. You can still try the sample clip as a camera.")
    if len(url) > 500:
        raise StreamProblem("That address is too long.")
    parts = urlsplit(url)
    if parts.scheme.lower() not in SCHEMES or not parts.hostname:
        raise StreamProblem("Use a camera stream address starting with rtsp://, rtmp://, http:// or https://.")
    if not private_allowed():
        try:
            infos = socket.getaddrinfo(parts.hostname, parts.port or 554, proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            raise StreamProblem("That camera address can't be found.")
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                raise StreamProblem("Cameras on private or local networks aren't allowed on this server.")
    return url


def masked(url: str) -> str:
    """The address without any password, for showing back to people."""
    if url == SAMPLE_URL:
        return "Sample clip, played as a live camera"
    p = urlsplit(url)
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    if p.username:
        host = f"{p.username}:•••@{host}"
    return urlunsplit((p.scheme, host, p.path, "", ""))


def open_capture(url: str) -> cv2.VideoCapture:
    src = str(jobs.SAMPLE) if url == SAMPLE_URL else url
    cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG)
    for prop, ms in ((getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None), 8000), (getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None), 8000)):
        if prop is not None:
            cap.set(prop, ms)
    return cap


def first_frame(url: str) -> np.ndarray:
    cap = open_capture(url)
    try:
        ok, frame = cap.read() if cap.isOpened() else (False, None)
    finally:
        cap.release()
    if not ok or frame is None:
        raise StreamProblem("No picture came from that address. Check it plays in VLC, and that the camera allows this server.")
    if frame.shape[1] < 160 or frame.shape[0] < 120:
        raise StreamProblem("The camera picture is too small.")
    return frame


class Monitor:
    def __init__(self, url: str, frame: np.ndarray):
        self.id = secrets.token_hex(16)
        self.url = url
        self.h, self.w = frame.shape[:2]
        self.first = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()
        self.setup: dict | None = None
        self.status = "ready"  # ready, connecting, live, reconnecting, stopped, failed
        self.error: str | None = None
        self.created = time.time()
        self.started: float | None = None
        self.engine: analyze.Engine | None = None
        self.snapshot: bytes = self.first
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.latest: tuple[float, np.ndarray] | None = None  # (seconds since start, frame)
        self.reconnects = 0
        self.processed_at = 0.0
        self.lag = 0.0
        self.last_seen = time.time()

    # ---- reading ----

    def _reader(self):
        delay = 1.0
        while not self.stop_flag.is_set():
            cap = open_capture(self.url)
            if not cap.isOpened():
                cap.release()
                self.status = "reconnecting"
                self.reconnects += 1
                if self.stop_flag.wait(delay):
                    break
                delay = min(delay * 2, 30)
                continue
            self.status, delay = "live", 1.0
            opened = time.time()
            paced = self.url == SAMPLE_URL or urlsplit(self.url).scheme in ("http", "https")
            while not self.stop_flag.is_set():
                ok, frame = cap.read()
                if not ok:
                    break
                if paced:  # a file served over HTTP arrives faster than real time; play it at its own speed
                    ahead = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 - (time.time() - opened)
                    if ahead > 0:
                        time.sleep(min(ahead, 1.0))
                self.latest = (time.time() - self.started, frame)
            cap.release()
            if not self.stop_flag.is_set():
                self.status = "reconnecting"
                self.reconnects += 1
                self.stop_flag.wait(delay)

    def _analyser(self):
        period = 1 / self.setup["fps"]
        done_t = -1.0
        while not self.stop_flag.is_set():
            if IDLE_SECONDS and time.time() - self.last_seen > IDLE_SECONDS:
                self.error = "Stopped because nobody was watching."
                self.stop()
                break
            item = self.latest
            if not item or item[0] == done_t:
                self.stop_flag.wait(0.05)
                continue
            t, frame = item
            done_t = t
            began = time.time()
            if frame.shape[1] != self.w or frame.shape[0] != self.h:
                frame = cv2.resize(frame, (self.w, self.h))
            try:
                with self.lock:
                    live = self.engine.feed(frame, t)
                self.snapshot = draw(frame, self.setup, live, self.engine)
            except Exception as e:  # a broken model or frame stops this monitor, not the server
                self.status, self.error = "failed", f"The analysis stopped: {type(e).__name__}."
                self.stop_flag.set()
                break
            self.processed_at = time.time()
            self.lag = (time.time() - self.started) - t
            spare = period - (time.time() - began)
            if spare > 0:
                self.stop_flag.wait(spare)

    # ---- control ----

    def start(self, setup: dict):
        self.setup = setup
        self.engine = analyze.Engine(setup, self.w, self.h, keep_frames=False, max_windows=MAX_WINDOWS)
        self.started = time.time()
        self.status = "connecting"
        threading.Thread(target=self._reader, daemon=True, name=f"live-read-{self.id[:6]}").start()
        threading.Thread(target=self._analyser, daemon=True, name=f"live-analyse-{self.id[:6]}").start()

    def stop(self):
        self.stop_flag.set()
        if self.status not in ("failed",):
            self.status = "stopped"

    def view(self) -> dict:
        self.last_seen = time.time()
        out = {"id": self.id, "source": masked(self.url), "sample": self.url == SAMPLE_URL, "status": self.status,
               "error": self.error, "width": self.w, "height": self.h, "reconnects": self.reconnects,
               "setup": self.setup}
        if self.engine:
            elapsed = time.time() - self.started
            with self.lock:
                rep = self.engine.report(max(elapsed, 0.01), {"live": True, "sample_fps": self.setup["fps"]})
            rep.pop("frames", None)
            rep["events"] = rep["events"][-50:]
            if "junction" in rep:
                rep["junction"]["trips"] = rep["junction"]["trips"][-50:]
            out.update(elapsed=round(elapsed, 1), lag=round(self.lag, 1), report=rep,
                       now=[[tr.id, tr.label] for tr in self.engine.live])
        return out


def draw(frame: np.ndarray, setup: dict, live: list, engine: analyze.Engine) -> bytes:
    """The newest analysed frame with zones, gates, the counting line and vehicle boxes, as a JPEG."""
    img = frame.copy()
    h, w = img.shape[:2]
    u = max(1, round(w / 1280 * 2))
    overlay = img.copy()
    for z in setup["zones"]:
        pts = np.array([[x * w, y * h] for x, y in z["points"]], np.int32)
        cv2.fillPoly(overlay, [pts], (138, 90, 14))
    img = cv2.addWeighted(overlay, 0.18, img, 0.82, 0)
    for g in setup.get("gates", []):
        a = (int(g["a"][0] * w), int(g["a"][1] * h))
        b = (int(g["b"][0] * w), int(g["b"][1] * h))
        cv2.line(img, a, b, (255, 255, 255), 3 * u, cv2.LINE_AA)
        cv2.line(img, a, b, (138, 90, 14), 2 * u, cv2.LINE_AA)
    la, lb = setup["line"]["a"], setup["line"]["b"]
    cv2.line(img, (int(la[0] * w), int(la[1] * h)), (int(lb[0] * w), int(lb[1] * h)), (48, 194, 242), 2 * u, cv2.LINE_AA)
    counted = engine.counted
    for tr in live:
        x1, y1, x2, y2 = (int(v) for v in tr.box)
        colour = (48, 194, 242) if tr.id in counted else (255, 255, 255)
        cv2.rectangle(img, (x1, y1), (x2, y2), colour, u + (1 if tr.id in counted else 0))
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()


class Registry:
    def __init__(self):
        self.items: dict[str, Monitor] = {}
        self.lock = threading.Lock()

    def add(self, url: str) -> Monitor:
        url = check_url(url)
        with self.lock:
            # Forget monitors that were set up but never started, or stopped, more than an hour ago.
            for k in [k for k, m in self.items.items() if m.status in ("ready", "stopped", "failed") and time.time() - m.created > 3600]:
                del self.items[k]
        frame = first_frame(url)
        m = Monitor(url, frame)
        with self.lock:
            self.items[m.id] = m
        return m

    def get(self, mid: str) -> Monitor | None:
        return self.items.get(mid)

    def running(self) -> int:
        return sum(m.status in ("connecting", "live", "reconnecting") for m in self.items.values())

    def start(self, m: Monitor, setup: dict):
        with self.lock:
            if m.status != "ready":
                raise StreamProblem("This camera is already being watched. Set it up again to change the line or zones.")
            if self.running() >= MAX_MONITORS:
                raise OverflowError("This server is already watching as many cameras as it can. Stop one first.")
            m.start(setup)


registry = Registry()
