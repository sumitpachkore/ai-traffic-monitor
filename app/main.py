"""Web server: upload a traffic video, set a counting line and zones, run the analysis, read the results."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import analyze, jobs
from app.detect import MODEL, ROOT

MAX_UPLOAD = int(os.getenv("MAX_UPLOAD_MB") or 300) * 1024 * 1024
TYPES = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv"}

def _cleaner():
    while True:
        try:
            jobs.cleanup()
        except Exception:
            pass
        time.sleep(1800)


@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=_cleaner, daemon=True, name="cleanup").start()
    yield


app = FastAPI(title="Traffic monitor", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.middleware("http")
async def headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self'; script-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.headers.get("x-forwarded-proto", request.url.scheme) == "https":
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    return resp


@app.get("/api/health")
def health():
    return {"ok": True, "model": MODEL.exists(), "sample": jobs.SAMPLE.exists()}


def _meta(vid: str) -> dict:
    try:
        m = jobs.meta(vid)
    except analyze.VideoProblem as e:
        raise HTTPException(422, str(e))
    if not m:
        raise HTTPException(404, "This video isn't here any more. Upload it again.")
    return m


@app.get("/api/sample")
def sample():
    if not jobs.SAMPLE.exists():
        raise HTTPException(404, "The sample video isn't installed on this server.")
    return {"video": _meta("sample"), "setup": analyze.clean_setup(jobs.SAMPLE_SETUP)}


@app.post("/api/videos")
async def upload(file: UploadFile):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in TYPES:
        raise HTTPException(415, "Use a video file: MP4, MOV, WebM, AVI or MKV.")
    fd, tmp = tempfile.mkstemp(suffix=ext)
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, f"The video is larger than {MAX_UPLOAD // (1024 * 1024)} MB.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(422, "The file is empty.")
        info = jobs.add_video(Path(tmp), file.filename or "")
    except analyze.VideoProblem as e:
        raise HTTPException(422, str(e))
    finally:
        Path(tmp).unlink(missing_ok=True)
    w, h = info["width"], info["height"]
    return {"video": info, "setup": analyze.default_setup() | {"tiled": w / h > 2.2}}


@app.get("/api/videos/{vid}")
def video(vid: str):
    return _meta(vid)


@app.get("/api/videos/{vid}/frame.jpg")
def frame(vid: str):
    _meta(vid)
    return FileResponse(jobs.frame_path(vid), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/videos/{vid}/file")
def video_file(vid: str):
    p = jobs.video_path(vid)
    if not p:
        raise HTTPException(404, "This video isn't here any more.")
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})


@app.delete("/api/videos/{vid}")
def remove(vid: str):
    if vid == "sample":
        raise HTTPException(400, "The sample can't be deleted.")
    for j in list(jobs.runner.jobs.values()):
        if j.video == vid:
            jobs.runner.cancel(j)
    if not jobs.delete_video(vid):
        raise HTTPException(404, "This video isn't here any more.")
    return {"deleted": True}


@app.post("/api/videos/{vid}/jobs")
def start(vid: str, setup: dict = Body(...)):
    _meta(vid)
    try:
        clean = analyze.clean_setup(setup)
    except (ValueError, TypeError) as e:
        raise HTTPException(422, str(e) or "The setup isn't valid.")
    if not MODEL.exists():
        raise HTTPException(503, "The detector model isn't installed on this server.")
    try:
        job = jobs.runner.submit(vid, clean)
    except OverflowError as e:
        raise HTTPException(429, str(e))
    return job.view(jobs.runner.position(job))


def _job(jid: str) -> jobs.Job:
    job = jobs.runner.jobs.get(jid)
    if not job:
        raise HTTPException(404, "This analysis isn't running any more.")
    return job


@app.get("/api/jobs/{jid}")
def job_status(jid: str):
    job = _job(jid)
    out = job.view(jobs.runner.position(job))
    if job.status == "done":
        out["result"] = jobs.runner.result(job)
    return out


@app.delete("/api/jobs/{jid}")
def job_cancel(jid: str):
    job = _job(jid)
    jobs.runner.cancel(job)
    return job.view()


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
