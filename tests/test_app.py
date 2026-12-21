"""Tests run without the model: a synthetic video of white blocks on a grey road, and a stand-in detector that finds them.

The real detector is tested only for its maths (decoding, NMS, tiling), and with the model when it is installed.
"""

from __future__ import annotations

import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import analyze, detect, jobs
from app.geometry import ZoneMask, crossing, inside, to_px
from app.track import Tracker, iou

W, H, FPS = 320, 240, 10


def make_video(path, seconds=6, vehicles=None):
    """vehicles: (start second, x, y0, y1, w, h, speed px per frame). Blocks move between y0 and y1."""
    vehicles = vehicles or [(0.0, 60, 10, 220, 30, 24, 6), (1.5, 230, 220, 10, 30, 24, 6), (3.0, 120, 10, 220, 50, 30, 5)]
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    for i in range(int(seconds * FPS)):
        f = np.full((H, W, 3), 90, np.uint8)
        for start, x, y0, y1, w, h, sp in vehicles:
            k = i - int(start * FPS)
            if k < 0:
                continue
            step = sp if y1 > y0 else -sp
            y = y0 + k * step
            if (step > 0 and y > y1) or (step < 0 and y < y1):
                continue
            cv2.rectangle(f, (x, int(y)), (x + w, int(y) + h), (255, 255, 255), -1)
        out.write(f)
    out.release()
    return path


def fake_detect(frame, conf=0.3, tiled=False):
    """Bright blocks are vehicles: wide ones are trucks, the rest cars."""
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    n, _, stats, _ = cv2.connectedComponentsWithStats((g > 200).astype(np.uint8))
    rows = [[x, y, x + w, y + h, 0.9, 7 if w > 40 else 2] for x, y, w, h, a in stats[1:] if a > 50]
    return np.array(rows, np.float32).reshape(-1, 6)


SETUP = {
    "line": {"a": [0.0, 0.5], "b": [1.0, 0.5], "names": ["Down", "Up"]},
    "zones": [{"name": "Left", "points": [[0, 0], [0.5, 0], [0.5, 1], [0, 1]]},
              {"name": "Right", "points": [[0.5, 0], [1, 0], [1, 1], [0.5, 1]]}],
    "fps": 5, "window": 5,
}


@pytest.fixture()
def video(tmp_path):
    return make_video(tmp_path / "road.mp4")


@pytest.fixture()
def fake(monkeypatch):
    monkeypatch.setattr(detect, "detect", fake_detect)


# ---------- geometry ----------

def test_crossing_direction_and_segment():
    a, b = (0, 50), (100, 50)
    assert crossing(a, b, (50, 40), (50, 60)) == 1  # downwards: onto the positive side
    assert crossing(a, b, (50, 60), (50, 40)) == -1
    assert crossing(a, b, (50, 40), (50, 45)) == 0  # doesn't reach the line
    assert crossing(a, b, (150, 40), (150, 60)) == 0  # passes beyond the end of the segment


def test_zone_inside_and_occupancy():
    poly = to_px([[0, 0], [0.5, 0], [0.5, 1], [0, 1]], 200, 100)
    assert inside(poly, (50, 50)) and not inside(poly, (150, 50))
    mask = ZoneMask(poly, 200, 100, scale=1)
    assert mask.occupancy(np.zeros((0, 4))) == 0
    assert mask.occupancy(np.array([[0, 0, 49, 99]])) == pytest.approx(0.5, abs=0.03)
    assert mask.occupancy(np.array([[102, 0, 199, 99]])) == 0  # outside the zone


# ---------- tracking ----------

def test_iou():
    m = iou(np.array([[0, 0, 10, 10]], float), np.array([[0, 0, 10, 10], [5, 0, 15, 10], [20, 20, 30, 30]], float))
    assert m[0, 0] == pytest.approx(1) and m[0, 1] == pytest.approx(1 / 3) and m[0, 2] == 0


def test_tracker_keeps_identity_and_votes_on_class():
    tr = Tracker(min_hits=2)
    ids = set()
    for i in range(10):
        cls = 7 if i == 4 else 2  # one wrong label
        live = tr.step(np.array([[10, 10 + i * 8, 40, 34 + i * 8, 0.9, cls]], np.float32), i * 0.2)
        ids |= {t.id for t in live}
    assert ids == {1}
    assert tr.tracks[0].label == 2


def test_tracker_refuses_to_jump():
    tr = Tracker(min_hits=1)
    tr.step(np.array([[10, 10, 40, 34, 0.9, 2]], np.float32), 0)
    tr.step(np.array([[10, 18, 40, 42, 0.9, 2]], np.float32), 0.2)
    tr.step(np.array([[250, 200, 280, 224, 0.9, 2]], np.float32), 0.4)  # far away: a different vehicle
    assert sorted(t.id for t in tr.tracks) == [1, 2]


def test_tracker_drops_lost_tracks():
    tr = Tracker(max_missed=2)
    tr.step(np.array([[10, 10, 40, 34, 0.9, 2]], np.float32), 0)
    for k in range(1, 5):
        tr.step(np.zeros((0, 6), np.float32), k * 0.2)
    assert tr.tracks == []


# ---------- setup and congestion rules ----------

def test_clean_setup_defaults_and_errors():
    s = analyze.clean_setup({})
    assert s["fps"] == 5 and len(s["zones"]) == 1 and s["line"]["names"] == ["Direction A", "Direction B"]
    s = analyze.clean_setup({"line": {"a": [0, 0.5], "b": [1, 0.5], "names": ["  ", "North"]}, "zones": []})
    assert s["line"]["names"] == ["Direction A", "North"] and s["zones"] == []
    for bad in ({"line": {"a": [0.5, 0.5], "b": [0.51, 0.5]}},
                {"line": {"a": [0, 1.5], "b": [1, 0.5]}},
                {"zones": [{"points": [[0, 0], [1, 1]]}]},
                {"zones": [{"points": [[0, 0], [0.01, 0], [0, 0.01]]}]},
                {"fps": 7}, {"window": 3}, {"conf": 0.05}):
        with pytest.raises(ValueError):
            analyze.clean_setup(bad)
    many = {"zones": [{"points": [[0, 0], [1, 0], [1, 1]]}] * 6}
    assert len(analyze.clean_setup(many)["zones"]) == 4


def test_levels():
    assert analyze.level_for(0.05, [1.0, 1.1, 0.9], 1.0) == "free"
    assert analyze.level_for(0.20, [1.0, 1.1, 0.9], 1.0) == "moderate"  # busy but moving
    assert analyze.level_for(0.50, [], None) == "jammed"  # most of the road covered
    assert analyze.level_for(0.05, [0.5, 0.5, 0.5], 1.0) == "moderate"  # half the normal speed
    assert analyze.level_for(0.05, [0.3, 0.3, 0.3], 1.0) == "heavy"
    assert analyze.level_for(0.05, [0.05, 0.05, 1.0], 1.0) == "jammed"  # two of three vehicles stopped
    assert analyze.level_for(0.05, [0.2, 0.2, 0.2], 0.2) == "heavy"  # the whole video is a crawl


def test_reference_speed_needs_enough_vehicles():
    assert analyze.reference_speed([1, 1, 1]) is None
    assert analyze.reference_speed([0.01] * 10) is None  # stopped vehicles don't count
    assert analyze.reference_speed([1, 2, 3, 4, 5, 6]) == pytest.approx(5.25)


# ---------- the full analysis on a synthetic video ----------

def test_run_counts_each_vehicle_once(video, fake):
    r = analyze.run(str(video), analyze.clean_setup(SETUP))
    t = r["totals"]
    assert t["vehicles"] == 3
    assert t["by_direction"] == [2, 1]
    assert t["by_class"] == {"car": 2, "truck": 1}
    assert len({e["id"] for e in r["events"]}) == 3
    assert [round(e["t"]) for e in r["events"]] == sorted(round(e["t"]) for e in r["events"])
    assert len(r["windows"]) == 2 and sum(sum(w["flow"]) for w in r["windows"]) == 3
    assert [z["name"] for z in r["zones"]] == ["Left", "Right"]
    assert r["meta"]["sample_fps"] == 5 and r["frames"]
    assert r["summary"][0].startswith("3 vehicles crossed the line")


def test_run_with_no_crossings(video, fake):
    s = analyze.clean_setup({**SETUP, "line": {"a": [0.0, 0.5], "b": [0.1, 0.5]}})  # a short line nobody crosses
    r = analyze.run(str(video), s)
    assert r["totals"]["vehicles"] == 0
    assert r["summary"][0] == "No vehicles crossed the counting line."


def test_run_can_be_cancelled(video, fake):
    with pytest.raises(InterruptedError):
        analyze.run(str(video), analyze.clean_setup(SETUP), cancelled=lambda: True)


def test_probe_rejects_bad_and_long_videos(tmp_path, video, monkeypatch):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    with pytest.raises(analyze.VideoProblem):
        analyze.probe(str(junk))
    monkeypatch.setattr(analyze, "MAX_SECONDS", 3)
    with pytest.raises(analyze.VideoProblem, match="minutes"):
        analyze.probe(str(video))


# ---------- detector maths ----------

def test_tiles_cover_the_frame_with_overlap():
    assert detect.tiles(640, 640) == [(0, 0, 640, 640)]
    t = detect.tiles(1920, 600)
    assert t[0][0] == 0 and t[-1][0] + t[-1][2] == 1920
    for (x1, _, w1, _), (x2, _, _, _) in zip(t, t[1:]):
        assert x1 + w1 - x2 >= 0.15 * 600


def test_decode_and_nms():
    grid, _ = detect._grid()
    raw = np.zeros((1, len(grid), 85), np.float32)
    raw[0, :, 4] = 0.0
    i = 0  # first cell, stride 8: centre (0 + 2) * 8 = 16
    raw[0, i, :2] = 2
    raw[0, i, 2:4] = np.log(4)  # 32 px wide and high
    raw[0, i, 4] = 0.9
    raw[0, i, 5 + 2] = 0.9  # car
    d = detect._decode(raw, 0.5, 0.3)  # the frame was scaled by half
    assert d.shape == (1, 6)
    assert d[0, :4].tolist() == pytest.approx([0, 0, 64, 64])
    assert d[0, 5] == 2 and d[0, 4] == pytest.approx(0.81)
    two = np.array([[0, 0, 10, 10, 0.9, 2], [1, 1, 11, 11, 0.8, 7], [50, 50, 60, 60, 0.7, 2]], np.float32)
    kept = detect.nms(two)
    assert len(kept) == 2 and kept[0, 5] == 2  # the truck duplicate of the car is dropped


@pytest.mark.skipif(not detect.MODEL.exists(), reason="model not downloaded")
def test_real_model_runs():
    d = detect.detect(np.full((360, 640, 3), 120, np.uint8), tiled=False)
    assert d.shape[1] == 6 and len(d) == 0  # an empty grey frame has no vehicles


# ---------- web app ----------

@pytest.fixture()
def client(tmp_path, monkeypatch, fake):
    monkeypatch.setattr(jobs, "DATA", tmp_path / "data")
    monkeypatch.setattr(jobs, "VIDEOS", tmp_path / "data" / "videos")
    monkeypatch.setattr(jobs, "RESULTS", tmp_path / "data" / "results")
    monkeypatch.setattr(jobs, "SAMPLE", make_video(tmp_path / "sample.mp4"))
    monkeypatch.setattr(jobs, "runner", jobs.Runner())
    from app import main
    return TestClient(main.app)


def wait(client, jid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.2)
    raise AssertionError("job didn't finish")


def test_security_headers(client):
    r = client.get("/api/health")
    assert r.json()["sample"] is True
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/").status_code == 200


def test_sample_flow_and_cache(client):
    s = client.get("/api/sample").json()
    assert s["video"]["id"] == "sample" and s["video"]["width"] == W
    assert client.get("/api/videos/sample/frame.jpg").headers["content-type"] == "image/jpeg"
    job = client.post("/api/videos/sample/jobs", json=SETUP).json()
    done = wait(client, job["id"])
    assert done["status"] == "done" and done["result"]["totals"]["vehicles"] == 3
    again = client.post("/api/videos/sample/jobs", json=SETUP).json()
    assert again["status"] == "done"  # cached
    assert client.delete("/api/videos/sample").status_code == 400


def test_upload_analyse_delete(client, tmp_path):
    path = make_video(tmp_path / "mine.mp4")
    r = client.post("/api/videos", files={"file": ("Junction cam.mp4", path.read_bytes(), "video/mp4")})
    assert r.status_code == 200
    v = r.json()["video"]
    assert v["name"] == "Junction cam" and len(v["id"]) == 32
    assert client.get(f"/api/videos/{v['id']}/file").status_code == 200
    job = client.post(f"/api/videos/{v['id']}/jobs", json=SETUP).json()
    assert wait(client, job["id"])["result"]["totals"]["by_direction"] == [2, 1]
    assert client.delete(f"/api/videos/{v['id']}").json() == {"deleted": True}
    assert client.get(f"/api/videos/{v['id']}").status_code == 404
    assert not list(jobs.RESULTS.glob(f"{v['id']}-*"))


def test_upload_rejections(client):
    assert client.post("/api/videos", files={"file": ("notes.txt", b"hello", "text/plain")}).status_code == 415
    assert client.post("/api/videos", files={"file": ("x.mp4", b"", "video/mp4")}).status_code == 422
    r = client.post("/api/videos", files={"file": ("x.mp4", b"not a video at all", "video/mp4")})
    assert r.status_code == 422 and "video" in r.json()["detail"]
    assert not list(jobs.VIDEOS.glob("*.mp4"))  # nothing kept


def test_bad_ids_and_setups(client):
    assert client.get("/api/videos/../../etc").status_code == 404
    assert client.get("/api/videos/" + "z" * 32).status_code == 404
    assert client.get("/api/jobs/nope").status_code == 404
    r = client.post("/api/videos/sample/jobs", json={"line": {"a": [0, 0], "b": [0, 0.01]}})
    assert r.status_code == 422 and "short" in r.json()["detail"]


def test_queue_limit(client, monkeypatch):
    monkeypatch.setattr(jobs, "MAX_QUEUE", 0)
    r = client.post("/api/videos/sample/jobs", json={**SETUP, "window": 10})
    assert r.status_code == 429


def test_cleanup_removes_old_uploads(client, tmp_path):
    path = make_video(tmp_path / "old.mp4", seconds=2)
    vid = client.post("/api/videos", files={"file": ("old.mp4", path.read_bytes(), "video/mp4")}).json()["video"]["id"]
    client.get("/api/videos/sample")
    assert jobs.cleanup(time.time()) == 0
    assert jobs.cleanup(time.time() + jobs.VIDEO_TTL + 10) == 1
    assert jobs.video_path(vid) is None and jobs.video_path("sample") is not None


# ---------- junction gates ----------

def make_route_video(path, routes, seconds=8):
    """routes: (start second, [(x, y), ...] waypoints in pixels, px per frame). A 24×20 block follows each route."""
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    paths = []
    for start, pts, sp in routes:
        trail = []
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            n = max(1, int(np.hypot(x1 - x0, y1 - y0) / sp))
            trail += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(n)]
        paths.append((int(start * FPS), trail))
    for i in range(int(seconds * FPS)):
        f = np.full((H, W, 3), 90, np.uint8)
        for s0, trail in paths:
            k = i - s0
            if 0 <= k < len(trail):
                x, y = trail[k]
                cv2.rectangle(f, (int(x) - 12, int(y) - 10), (int(x) + 12, int(y) + 10), (255, 255, 255), -1)
        out.write(f)
    out.release()
    return path


JUNCTION = {
    "line": {"a": [0.0, 0.5], "b": [0.3, 0.5]},
    "zones": [],
    "gates": [{"name": "North", "a": [0.3, 0.2], "b": [0.7, 0.2]},
              {"name": "East", "a": [0.8, 0.3], "b": [0.8, 0.7]},
              {"name": "South", "a": [0.3, 0.8], "b": [0.7, 0.8]}],
    "fps": 5, "window": 5,
}


def test_junction_turning_counts(tmp_path, fake):
    video = make_route_video(tmp_path / "junction.mp4", [
        (0.0, [(160, 0), (160, 120), (320, 120)], 8),  # north, then turns east
        (1.0, [(150, 0), (150, 240)], 8),               # north, straight on to south
        (4.5, [(320, 110), (170, 110), (170, 240)], 8),  # east, then turns south
        (6.0, [(110, 240), (110, 150)], 8),             # from the south, still inside the junction at the end
    ], seconds=10)
    r = analyze.run(str(video), analyze.clean_setup(JUNCTION))
    j = r["junction"]
    assert j["names"] == ["North", "East", "South"]
    assert j["matrix"] == [[0, 1, 1], [0, 0, 1], [0, 0, 0]]
    assert len(j["trips"]) == 3 and j["one_gate"][2] == 1
    assert sum(w["trips"] for w in r["windows"]) == 3
    assert any("busiest movement" in s for s in r["summary"])


def test_gate_rules():
    assert analyze.clean_setup({})["gates"] == []
    with pytest.raises(ValueError, match="two gates"):
        analyze.clean_setup({"gates": [{"a": [0, 0], "b": [0.5, 0]}]})
    with pytest.raises(ValueError, match="short"):
        analyze.clean_setup({"gates": [{"a": [0, 0], "b": [0.01, 0]}, {"a": [0, 1], "b": [1, 1]}]})
    s = analyze.clean_setup({"gates": [{"a": [0, 0], "b": [0.5, 0]}, {"name": " ", "a": [0, 1], "b": [1, 1]}]})
    assert [g["name"] for g in s["gates"]] == ["Arm 1", "Arm 2"]


def test_engine_forgets_old_time_steps(video, fake):
    s = analyze.clean_setup(SETUP)
    cap = cv2.VideoCapture(str(video))
    eng = analyze.Engine(s, W, H, keep_frames=False, max_windows=1)
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if i % 2 == 0:
            eng.feed(frame, i / FPS)
        i += 1
    rep = eng.report(i / FPS)
    assert len(rep["windows"]) == 1 and rep["windows"][0]["start"] == 5
    assert rep["frames"] == []
    assert all(e["t"] >= 5 for e in rep["events"])


# ---------- live cameras ----------

def test_stream_address_rules(monkeypatch):
    from app import live
    monkeypatch.delenv("LIVE_STREAMS", raising=False)
    assert live.check_url("sample") == "sample"
    with pytest.raises(live.StreamProblem, match="turned off"):
        live.check_url("rtsp://camera.example.com/stream")
    monkeypatch.setenv("LIVE_STREAMS", "1")
    monkeypatch.delenv("ALLOW_PRIVATE_STREAMS", raising=False)
    for bad in ("file:///etc/passwd", "ftp://x.example.com/a", "rtsp://", "javascript:alert(1)"):
        with pytest.raises(live.StreamProblem):
            live.check_url(bad)
    for private in ("rtsp://127.0.0.1/cam", "http://192.168.1.20/video", "http://169.254.169.254/latest", "rtsp://[::1]/x"):
        with pytest.raises(live.StreamProblem, match="private"):
            live.check_url(private)
    monkeypatch.setenv("ALLOW_PRIVATE_STREAMS", "1")
    assert live.check_url("rtsp://192.168.1.20/cam") == "rtsp://192.168.1.20/cam"


def test_masked_hides_passwords():
    from app import live
    assert live.masked("rtsp://admin:secret@cam.example.com:554/live?token=abc") == "rtsp://admin:•••@cam.example.com:554/live"
    assert "secret" not in live.masked("rtsp://u:secret@h/x")


def test_live_sample_counts_in_real_time(client, monkeypatch):
    from app import live
    monkeypatch.setattr(live, "registry", live.Registry())
    r = client.post("/api/live", json={"url": "sample"})
    assert r.status_code == 200
    mid = r.json()["monitor"]["id"]
    assert client.get(f"/api/live/{mid}/first.jpg").headers["content-type"] == "image/jpeg"
    assert client.post(f"/api/live/{mid}/start", json={**SETUP, "window": 5}).status_code == 200
    assert client.post(f"/api/live/{mid}/start", json=SETUP).status_code == 409  # already running
    time.sleep(4.5)
    v = client.get(f"/api/live/{mid}").json()
    assert v["status"] == "live" and v["report"]["totals"]["vehicles"] >= 1
    assert v["report"]["frames"] if "frames" in v["report"] else True
    assert client.get(f"/api/live/{mid}/frame.jpg").headers["cache-control"] == "no-store"
    assert client.post(f"/api/live/{mid}/stop").json()["status"] == "stopped"


def test_live_refused_when_off(client, monkeypatch):
    monkeypatch.delenv("LIVE_STREAMS", raising=False)
    r = client.post("/api/live", json={"url": "rtsp://camera.example.com/x"})
    assert r.status_code == 422 and "turned off" in r.json()["detail"]
    assert client.get("/api/live/nope").status_code == 404


def test_live_stops_when_nobody_watches(client, monkeypatch):
    from app import live
    monkeypatch.setattr(live, "registry", live.Registry())
    monkeypatch.setattr(live, "IDLE_SECONDS", 1.0)
    mid = client.post("/api/live", json={"url": "sample"}).json()["monitor"]["id"]
    client.post(f"/api/live/{mid}/start", json=SETUP)
    time.sleep(2.5)
    m = live.registry.get(mid)
    assert m.status == "stopped" and "nobody" in m.error


# ---------- accuracy evaluation ----------

def test_match_scores_counts_against_a_hand_count():
    from app.evaluate import match
    truth = [{"t": 1.0, "direction": 0, "label": "car"}, {"t": 2.0, "direction": 1, "label": "truck"},
             {"t": 5.0, "direction": 0, "label": "car"}]
    found = [{"t": 1.3, "direction": 0, "label": "car"}, {"t": 2.2, "direction": 1, "label": "car"},
             {"t": 5.1, "direction": 1, "label": "car"},  # right time, wrong direction: doesn't count
             {"t": 9.0, "direction": 0, "label": "car"}]
    s = match(found, truth)
    assert (s["matched"], s["extra"], s["missed"]) == (2, 2, 1)
    assert s["precision"] == 0.5 and s["recall"] == pytest.approx(0.667, abs=0.001)
    assert s["missed_times"] == [5.0] and s["extra_times"] == [5.1, 9.0]
    assert s["type_agreement"] == 0.5 and s["type_mismatches"][0]["truth"] == "truck"
    assert match([], [])["recall"] == 1.0


def test_slit_scan_and_score_cli(video, fake, tmp_path):
    import json as _json
    from app import evaluate
    (tmp_path / "setup.json").write_text(_json.dumps(SETUP))
    info = evaluate.slit_scan(str(video), analyze.clean_setup(SETUP), str(tmp_path / "slit.jpg"))
    img = cv2.imread(str(tmp_path / "slit.jpg"))
    assert info["frames"] == 60 and img.shape[0] >= 60
    r = analyze.run(str(video), analyze.clean_setup(SETUP))
    truth = {"crossings": [{"t": e["t"], "direction": e["direction"], "label": e["label"]} for e in r["events"]]}
    (tmp_path / "truth.json").write_text(_json.dumps(truth))
    evaluate.main(["score", str(video), str(tmp_path / "setup.json"), str(tmp_path / "truth.json"), "--json", str(tmp_path / "s.json")])
    assert _json.loads((tmp_path / "s.json").read_text())["recall"] == 1.0
