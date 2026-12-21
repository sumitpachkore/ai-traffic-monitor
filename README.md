# Lanewatch: traffic counting and congestion from ordinary video

Upload a clip from a fixed traffic camera, draw a counting line and the stretches of road you care about, and get:

- **vehicle counts** at the line, by direction and by type (car, truck, bus, motorbike, bicycle);
- **density per zone**: how many vehicles are in each zone and how much of its road surface they cover;
- **congestion level per zone over time** (free flow, moderate, heavy, jammed), worked out from occupancy, stopped
  vehicles and speed compared with that zone's normal speed;
- a playback view with the detections drawn on the video, a counter that ticks as each vehicle crosses, a chart of flow
  and congestion over time, a list of every crossing, and CSV/JSON downloads.

Everything runs on the CPU, on your own server. No video is sent to any other service.

## How it works

```
video ──► frames (5 or 10 a second)
            │
            ▼
      YOLOX-s detector (ONNX Runtime, CPU) ──► vehicle boxes
            │
            ▼
      tracker (constant-velocity prediction, overlap + distance matching, class vote) ──► one track per vehicle
            │
            ├──► counting line: a track's road contact point crossing the segment = one vehicle, direction from the side
            └──► zones: vehicles inside, share of road covered, speed in vehicle sizes per second
                       │
                       ▼
                 time steps (5 s to 1 min) ──► congestion level per zone, summary sentences
```

- **Detection** (`app/detect.py`): YOLOX-s, pre-trained on COCO, decoded and filtered to the five road-vehicle
  classes, with class-agnostic non-maximum suppression so one vehicle isn't both a car and a truck. Wide frames can be cut
  into overlapping square tiles to find small, distant vehicles.
- **Tracking** (`app/track.py`): written for this project. Each track predicts where its box will be, matches the new
  detections greedily by overlap (falling back on centre distance for small fast vehicles), refuses matches that would
  make a track jump, and takes its class by majority vote across frames.
- **Counting** (`app/geometry.py`, `app/analyze.py`): a vehicle is counted once, when the bottom centre of its box (where
  it touches the road) crosses the line segment. Which side it crosses to gives the direction.
- **Congestion**: speed in pixels means nothing without camera calibration, and even "vehicle lengths per second" is
  distorted by perspective along the road. So a zone's level is the worst of three signals that don't need calibration:
  occupancy (15% / 30% / 45% of the road covered), the share of vehicles that are stopped, and the zone's speed compared
  with its own normal speed over the video (the 85th percentile).
- **Web app** (`app/main.py`, `app/jobs.py`, `static/`): FastAPI with a single worker thread, a queue limit and results
  cached by video and setup. Plain HTML, CSS and JavaScript, no build step.

## Checked on real footage

The sample is a 30-second clip of a two-carriageway motorway from a fixed camera on a bridge
([Pexels video 4261446](https://www.pexels.com/video/a-double-lane-highway-for-road-travelers-4261446/)).

- **Counts: 11 vehicles (10 cars, 1 truck), 7 towards the camera and 4 away.** To check this without trusting the
  pipeline, I stacked the counting row of every frame into one image (a slit-scan), where each vehicle that crosses
  leaves one smear. It shows exactly 11 crossings, each matched to one counted vehicle: none missed, none counted twice.
  Crops of every counted vehicle confirmed the types and directions.
- Checking 5 frames a second gave the same counts, directions and congestion levels as 12.5 frames a second.
- Congestion reads free flow for most of the clip, with one moderate stretch while the truck and two cars pass together,
  which matches the video.
- Speed: about 0.3 s per analysed frame on a 14-core laptop CPU, so a 30-second clip takes roughly a minute.

This is one clip of light traffic. It is not a benchmark, and busier or night-time footage will do worse.

## Limits

- The camera must stay still. Drones, dashcams and panning cameras break counting lines and zones.
- COCO has no class for auto-rickshaws, tractors or carts. They're usually detected as cars, trucks or motorbikes, or
  missed. Fine-tuning the detector on local traffic would fix this.
- Heavily overlapping vehicles in dense, slow traffic can merge or swap tracks. Lower the line so it crosses where
  vehicles are largest and most separated.
- Speeds are relative, not km/h.
- One analysis runs at a time; a CPU-only server is slow for long videos (the limit is 3 minutes, 300 MB).

## Run it

Needs Python 3.12 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt     # Windows: .venv\Scripts\pip
.venv/bin/python -m app.get_model                 # YOLOX-s, 36 MB, checked against its SHA-256
.venv/bin/python -m app.get_sample                # optional: the 7 MB sample clip from Pexels
.venv/bin/python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

With Docker:

```bash
docker build -t lanewatch .                 # add --build-arg SAMPLE=1 to include the sample clip
docker run -p 8000:8000 -v lanewatch-data:/data lanewatch
```

Settings (environment variables): `DATA_DIR` (uploads and results), `VIDEO_TTL_HOURS` (default 24), `MAX_UPLOAD_MB`
(default 300), `MAX_QUEUE` (default 4), `MODEL_PATH`, `SAMPLE_PATH`.

## Tests

```bash
.venv/bin/python -m pytest
```

23 tests. They don't need the model: they make synthetic videos of blocks moving across a road and use a stand-in
detector, then check counts, directions, classes, cancellation, the congestion rules, the setup checks, the detector's
decoding and tiling maths, uploads, caching, deletion, the queue limit and the 24-hour clean-up. One more test runs the
real model when it's installed.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/sample` | the sample video and its setup |
| POST | `/api/videos` | upload a video (multipart `file`) |
| GET | `/api/videos/{id}` | video details |
| GET | `/api/videos/{id}/frame.jpg` | first frame |
| GET | `/api/videos/{id}/file` | the video |
| DELETE | `/api/videos/{id}` | delete a video and its results |
| POST | `/api/videos/{id}/jobs` | start an analysis with a setup (line, zones, fps, window, conf, tiled) |
| GET | `/api/jobs/{id}` | progress, and the result when done |
| DELETE | `/api/jobs/{id}` | cancel |

## Privacy

Videos are processed on the server that runs this app and nowhere else. Uploads and results are deleted after 24 hours,
or straight away from the results page. Traffic footage can show number plates and people, so only upload video you're
allowed to use, and tell people when a camera records them where the law requires it.

## Credits and licences

- Detector: [YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) by Megvii, Apache-2.0. The model file is downloaded,
  not stored in this repository.
- Sample clip: from Pexels under the [Pexels licence](https://www.pexels.com/license/). It is downloaded by
  `app/get_sample.py`, not stored in this repository.
