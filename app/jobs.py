"""Videos and analysis jobs. One worker thread runs one analysis at a time, since the detector already uses every core.

Uploaded videos stay on this server's disk and are deleted after VIDEO_TTL_HOURS (default 24). Results are cached on disk
by video and setup, so the same analysis is never run twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2

from app import analyze
from app.detect import ROOT

DATA = Path(os.getenv("DATA_DIR") or ROOT / "data")
VIDEOS = DATA / "videos"
RESULTS = DATA / "results"
# Results made at build time (python -m app.precompute), read-only. Lets a small demo server show the sample at once.
PRECOMPUTED = Path(os.getenv("PRECOMPUTED_DIR") or ROOT / "precomputed")
SAMPLE = Path(os.getenv("SAMPLE_PATH") or ROOT / "samples" / "highway.mp4")
VIDEO_TTL = float(os.getenv("VIDEO_TTL_HOURS") or 24) * 3600
MAX_QUEUE = int(os.getenv("MAX_QUEUE") or 4)
VERSION = "2"  # bump when the analysis changes, so cached results are not reused

SAMPLE_SETUP = {
    "line": {"a": [0.0, 0.62], "b": [1.0, 0.62], "names": ["Towards the camera", "Away from the camera"]},
    "zones": [
        {"name": "Left carriageway", "points": [[0.27, 0.28], [0.42, 0.28], [0.40, 1.0], [0.0, 1.0], [0.0, 0.85]]},
        {"name": "Right carriageway", "points": [[0.43, 0.28], [0.53, 0.28], [1.0, 0.80], [1.0, 1.0], [0.62, 1.0]]},
    ],
}

_lock = threading.Lock()


def _dirs():
    VIDEOS.mkdir(parents=True, exist_ok=True)
    RESULTS.mkdir(parents=True, exist_ok=True)


def valid_id(vid: str) -> bool:
    return vid == "sample" or (len(vid) == 32 and all(c in "0123456789abcdef" for c in vid))


def video_path(vid: str) -> Path | None:
    if not valid_id(vid):
        return None
    p = SAMPLE if vid == "sample" else VIDEOS / f"{vid}.mp4"
    return p if p.exists() else None


def frame_path(vid: str) -> Path:
    return VIDEOS / f"{vid}.jpg"


def meta(vid: str) -> dict | None:
    p = video_path(vid)
    if not p:
        return None
    m = VIDEOS / f"{vid}.json"
    if m.exists():
        return json.loads(m.read_text("utf-8"))
    info = analyze.probe(str(p))  # raises VideoProblem
    _dirs()
    cv2.imwrite(str(frame_path(vid)), info.pop("first"), [cv2.IMWRITE_JPEG_QUALITY, 88])
    info.update(id=vid, name="Sample: double-lane highway" if vid == "sample" else "Your video", created=time.time(),
                sample=vid == "sample")
    m.write_text(json.dumps(info), "utf-8")
    return info


def add_video(tmp: Path, name: str) -> dict:
    """Take an uploaded file (already on disk), check it, and keep it. Raises VideoProblem."""
    _dirs()
    vid = secrets.token_hex(16)
    dest = VIDEOS / f"{vid}.mp4"
    shutil.move(str(tmp), dest)
    try:
        info = analyze.probe(str(dest))
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    cv2.imwrite(str(frame_path(vid)), info.pop("first"), [cv2.IMWRITE_JPEG_QUALITY, 88])
    info.update(id=vid, name=(Path(name).stem or "Your video")[:80], created=time.time(), sample=False)
    (VIDEOS / f"{vid}.json").write_text(json.dumps(info), "utf-8")
    return info


def delete_video(vid: str) -> bool:
    if vid == "sample" or not valid_id(vid):
        return False
    found = False
    for p in VIDEOS.glob(f"{vid}.*"):
        p.unlink(missing_ok=True)
        found = True
    for p in RESULTS.glob(f"{vid}-*.json"):
        p.unlink(missing_ok=True)
    return found


def cleanup(now: float | None = None) -> int:
    """Delete uploads older than the TTL. Returns how many videos were removed."""
    now = now or time.time()
    gone = 0
    for m in VIDEOS.glob("*.json") if VIDEOS.exists() else []:
        vid = m.stem
        if vid == "sample":
            continue
        try:
            created = json.loads(m.read_text("utf-8")).get("created", 0)
        except (OSError, ValueError):
            created = 0
        if now - created > VIDEO_TTL:
            gone += delete_video(vid)
    return gone


def result_key(vid: str, setup: dict) -> str:
    blob = json.dumps([VERSION, setup], sort_keys=True).encode()
    return f"{vid}-{hashlib.sha256(blob).hexdigest()[:20]}"


def result_file(key: str) -> Path | None:
    for d in (RESULTS, PRECOMPUTED):
        p = d / f"{key}.json"
        if p.exists():
            return p
    return None


@dataclass
class Job:
    id: str
    video: str
    setup: dict
    key: str
    status: str = "queued"  # queued, running, done, failed, cancelled
    progress: float = 0.0
    error: str | None = None
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)

    def view(self, position: int | None = None) -> dict:
        out = {"id": self.id, "video": self.video, "status": self.status, "progress": round(self.progress, 3),
               "error": self.error, "position": position}
        if self.started and self.status == "running" and self.progress > 0.04:
            spent = time.time() - self.started
            out["remaining"] = round(spent / self.progress * (1 - self.progress))
        return out


class Runner:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.q: queue.Queue[str] = queue.Queue()
        self.thread: threading.Thread | None = None

    def start(self):
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._work, daemon=True, name="analysis")
            self.thread.start()

    def waiting(self) -> list[Job]:
        return sorted((j for j in self.jobs.values() if j.status == "queued"), key=lambda j: j.created)

    def position(self, job: Job) -> int | None:
        if job.status != "queued":
            return None
        return [j.id for j in self.waiting()].index(job.id) + 1

    def submit(self, vid: str, setup: dict) -> Job:
        key = result_key(vid, setup)
        with _lock:
            for j in self.jobs.values():  # the same analysis already queued or running
                if j.key == key and j.status in ("queued", "running"):
                    return j
            job = Job(secrets.token_hex(8), vid, setup, key)
            if result_file(key):
                job.status, job.progress, job.finished = "done", 1.0, time.time()
            else:
                active = [j for j in self.jobs.values() if j.status in ("queued", "running")]
                if len(active) >= MAX_QUEUE:
                    raise OverflowError("The server is busy with other videos. Try again in a few minutes.")
                self.q.put(job.id)
            self.jobs[job.id] = job
            # Forget finished jobs after an hour; their results stay cached on disk.
            for jid in [k for k, j in self.jobs.items() if j.finished and time.time() - j.finished > 3600]:
                del self.jobs[jid]
        self.start()
        return job

    def result(self, job: Job) -> dict | None:
        p = result_file(job.key)
        return json.loads(p.read_text("utf-8")) if job.status == "done" and p else None

    def cancel(self, job: Job) -> None:
        if job.status in ("queued", "running"):
            job.cancel.set()
            if job.status == "queued":
                job.status, job.finished = "cancelled", time.time()

    def _work(self):
        while True:
            jid = self.q.get()
            job = self.jobs.get(jid)
            if not job or job.status != "queued":
                continue
            path = video_path(job.video)
            if not path:
                job.status, job.error, job.finished = "failed", "The video is no longer here.", time.time()
                continue
            job.status, job.started = "running", time.time()
            try:
                def progress(p):
                    job.progress = p

                result = analyze.run(str(path), job.setup, progress=progress, cancelled=job.cancel.is_set)
                _dirs()
                tmp = RESULTS / f"{job.key}.tmp"
                tmp.write_text(json.dumps(result, separators=(",", ":")), "utf-8")
                tmp.replace(RESULTS / f"{job.key}.json")
                job.status, job.progress = "done", 1.0
            except InterruptedError:
                job.status = "cancelled"
            except analyze.VideoProblem as e:
                job.status, job.error = "failed", str(e)
            except Exception as e:  # keep the worker alive whatever happens
                job.status, job.error = "failed", f"The analysis stopped: {type(e).__name__}."
            job.finished = time.time()


runner = Runner()
