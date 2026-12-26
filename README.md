# Lanewatch: traffic counting, turning movements and congestion from ordinary video

[![tests](https://github.com/sumitpachkore/ai-traffic-monitor/actions/workflows/tests.yml/badge.svg)](https://github.com/sumitpachkore/ai-traffic-monitor/actions/workflows/tests.yml)
[![accuracy](https://github.com/sumitpachkore/ai-traffic-monitor/actions/workflows/accuracy.yml/badge.svg)](https://github.com/sumitpachkore/ai-traffic-monitor/actions/workflows/accuracy.yml)

[![Watch the 42-second demo](docs/demo.jpg)](https://black-signal-portfolio.vercel.app/work/traffic-monitoring-demo.mp4)

**[Watch the 42-second demo](https://black-signal-portfolio.vercel.app/work/traffic-monitoring-demo.mp4)** (no sound, captions on screen). It analyses a 30-second motorway clip and counts 11 vehicles, the same as a count by hand. The analysis is sped up. [Case study](https://black-signal-portfolio.vercel.app/work/traffic-monitoring)

Point it at a recorded clip or a live camera stream from a fixed traffic camera, draw a counting line, the stretches of
road you care about and (optionally) a gate on each arm of a junction, and get:

- **vehicle counts** at the line, by direction and by type (car, truck, bus, motorbike, bicycle);
- **turning movements** at a junction: how many vehicles went from each arm to each other arm;
- **density per zone**: how many vehicles are in each zone and how much of its road surface they cover;
- **congestion level per zone over time** (free flow, moderate, heavy, jammed), worked out from occupancy, stopped
  vehicles and speed compared with that zone's normal speed;
- for recorded video, a playback view with the detections drawn on the video, a counter that ticks as each vehicle
  crosses, a chart of flow and congestion over time, a list of every crossing, and CSV/JSON downloads;
- for live cameras, a view that updates every second with the newest analysed picture, running counts, recent traffic
  and turning movements, and a CSV of the time steps.

Everything runs on the CPU, on your own server. No video is sent to any other service.

## How it works

```
recorded video or live stream ──► frames (5 or 10 a second; a live camera skips frames rather than fall behind)
            │
            ▼
      YOLOX-s detector (ONNX Runtime, CPU) ──► vehicle boxes
            │
            ▼
      tracker (motion prediction, overlap + distance matching, no jumps, class vote) ──► one track per vehicle
            │
            ├──► counting line: a track's road contact point crossing the segment = one vehicle, direction from the side
            ├──► junction gates: first gate crossed → last gate crossed = one turning movement
            └──► zones: vehicles inside, share of road covered, speed in vehicle sizes per second
                       │
                       ▼
                 time steps (5 s to 15 min) ──► congestion level per zone, summary sentences
```

- **Detection** (`app/detect.py`): YOLOX-s, pre-trained on COCO, decoded and filtered to the five road-vehicle
  classes, with class-agnostic non-maximum suppression so one vehicle isn't both a car and a truck. Wide frames can be cut
  into overlapping square tiles to find small, distant vehicles.
- **Tracking** (`app/track.py`): written for this project. Each track is matched to new detections by overlap with both
  where it was predicted to be and where it was last seen (so a vehicle turning sharply at a junction keeps its track),
  falls back on centre distance for small fast vehicles, refuses matches that would make a track jump, and takes its
  class by majority vote across frames.
- **Counting** (`app/geometry.py`, `app/analyze.py`): a vehicle is counted once, when the bottom centre of its box (where
  it touches the road) crosses the line segment. Which side it crosses to gives the direction.
- **Junctions**: put a gate across each arm (2 to 6). A vehicle's trip runs from the first gate it crosses to the last
  different one, which gives the origin–destination table (left, right, straight on) without describing the layout.
  Vehicles seen at only one gate are reported separately, not guessed.
- **Congestion**: speed in pixels means nothing without camera calibration, and even "vehicle lengths per second" is
  distorted by perspective along the road. So a zone's level is the worst of three signals that don't need calibration:
  occupancy (15% / 30% / 45% of the road covered), the share of vehicles that are stopped, and the zone's speed compared
  with its own normal speed (the 85th percentile).
- **Engine**: one `Engine` takes frames one at a time, so recorded videos and endless live streams share all of the
  above. For live cameras it keeps the last 96 time steps and forgets older vehicles.
- **Live cameras** (`app/live.py`): a reader thread keeps only the newest frame and an analyser thread works on it, so a
  slow CPU drops frames instead of drifting behind. Drops reconnect with back-off.
- **Web app** (`app/main.py`, `app/jobs.py`, `static/`): FastAPI with a single worker thread for recorded videos, a
  queue limit and results cached by video and setup. Plain HTML, CSS and JavaScript, no build step.

## Measured accuracy

`app/evaluate.py` makes counting by hand quick and scores the app against the hand count:

1. `python -m app.evaluate slit VIDEO SETUP.json OUT.jpg` stacks the counting line's pixels from every frame into one
   image, time running down. Each vehicle that crosses leaves one smear, so counting takes minutes.
2. Write the crossings (time, direction, type) into a truth file.
3. `python -m app.evaluate score VIDEO SETUP.json TRUTH.json` runs the app and matches its crossings to the hand count
   (same direction, within 1 second), reporting precision, recall, count error and vehicle-type agreement.

| Clip | Hand count | App | Matched | Missed | Extra | Types right |
|---|---|---|---|---|---|---|
| [Two-carriageway motorway, bridge camera, daylight, 30 s](https://www.pexels.com/video/a-double-lane-highway-for-road-travelers-4261446/) | 11 (7 / 4) | 11 (7 / 4) | 11 | 0 | 0 | 11 of 11 |

The hand count, the slit-scan it was made from and the setup are in [`evals/highway`](evals/highway), so anyone can
recount. The `accuracy` workflow re-runs this on every push to `main` and fails if a crossing is missed or doubled.

The same clip, played as a live camera over HTTP, gave the same 11 (7 / 4) on its first loop, and four gates (two on each
carriageway) gave 7 trips one way and 4 the other, matching the line.

This is light daytime traffic. It is not a benchmark: busy junctions, two-wheelers, night and rain will do worse, and
need their own hand-counted clips before any number is claimed for them.

**Indian traffic, not yet scored.** I tried two steady Pexels clips of a junction on JM Road, Pune
([19532260](https://www.pexels.com/video/jungli-maharaj-road-jm-road-pune-19532260/),
[19532265](https://www.pexels.com/video/jungli-maharaj-road-jm-road-pune-19532265/)). Both are filmed from the
pavement, at head height. When the signal changes, two-wheelers and auto-rickshaws pass a metre from the lens and hide
each other completely, so neither a slit-scan nor frame-by-frame viewing gives a hand count I'd stand behind, and I
haven't published one. What I could check: in the light first 20 seconds of 19532260, the app counted the six cars and
the motorbike on the near road and got their direction right, but labelled the auto-rickshaw as a truck. Over that whole
clip it reported 19 motorbikes, 14 cars, 5 trucks and 1 bicycle, and the "trucks" are mostly auto-rickshaws and goods
tempos. Scoring Indian traffic properly needs footage from a raised camera (a pole or a footbridge), like a real traffic
camera, and fine-tuning the detector so auto-rickshaws get a class of their own.

## Limits

- The camera must stay still. Drones, dashcams and panning cameras break counting lines, zones and gates.
- COCO has no class for auto-rickshaws, tractors or carts. They're usually detected as cars, trucks or motorbikes, or
  missed. Fine-tuning the detector on local traffic would fix this.
- Heavily overlapping vehicles in dense, slow traffic can merge or swap tracks. Put the line where vehicles are largest
  and most separated.
- Speeds are relative, not km/h.
- One recorded analysis runs at a time, and one live camera by default (`MAX_MONITORS`).

## Run it

Needs Python 3.12 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt     # Windows: .venv\Scripts\pip
.venv/bin/python -m app.get_model                 # YOLOX-s, 36 MB, checked against its SHA-256
.venv/bin/python -m app.get_sample                # optional: the 7 MB sample clip from Pexels
.venv/bin/python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000. To watch your own cameras on your own network:

```bash
LIVE_STREAMS=1 ALLOW_PRIVATE_STREAMS=1 .venv/bin/python -m uvicorn app.main:app --port 8000
```

With Docker:

```bash
docker build -t lanewatch .                 # --build-arg SAMPLE=0 leaves out the sample clip
docker run -p 8000:8000 -v lanewatch-data:/data lanewatch
```

### Settings

| Variable | Default | |
|---|---|---|
| `LIVE_STREAMS` | `0` | `1` lets people enter camera addresses. The sample clip can always be played as a camera. |
| `ALLOW_PRIVATE_STREAMS` | `0` | `1` allows cameras on private and local networks. Leave it off on a public server. |
| `LIVE_IDLE_MINUTES` | `10` | Stop a live camera nobody has looked at for this long. `0` keeps it running unattended. |
| `MAX_MONITORS` | `1` | Live cameras watched at once. |
| `DATA_DIR` | `./data` | Uploads and results. |
| `VIDEO_TTL_HOURS` | `24` | Uploads and their results are deleted after this. |
| `MAX_UPLOAD_MB` | `300` | |
| `MAX_QUEUE` | `4` | Recorded analyses waiting or running. |
| `MODEL_PATH`, `SAMPLE_PATH`, `PRECOMPUTED_DIR` | | |

### Live camera safety

The server opens whatever address a visitor types, so on a public server that address could point inside the server's
own network. Camera addresses are therefore off by default; when on, only `rtsp`, `rtsps`, `rtmp`, `http` and `https`
are accepted, and addresses that resolve to private, local or link-local IPs are refused unless
`ALLOW_PRIVATE_STREAMS=1`. Passwords in camera addresses are never shown back. Camera pictures are never saved.

## Demo on Hugging Face Spaces

The Dockerfile downloads the model and the sample clip and analyses the sample once at build time
(`python -m app.precompute`), so the free 2-core hardware shows the sample's results at once; uploads are analysed live.

1. Create a Space with the Docker SDK.
2. Push this repository to it, with `deploy/huggingface/README.md` as the Space's `README.md` (it sets `app_port: 8000`).
3. Optional Space variables: `MAX_UPLOAD_MB=100`, `VIDEO_TTL_HOURS=2`. Leave `LIVE_STREAMS` unset.

## Tests

```bash
.venv/bin/python -m pytest
```

33 tests. They don't need the model: they make synthetic videos of blocks moving along roads and through a junction and
use a stand-in detector, then check counts, directions, classes, turning movements, sharp turns, cancellation, the
congestion rules, the setup checks, the detector's decoding and tiling maths, uploads, caching, deletion, the queue
limit, the 24-hour clean-up, live cameras (real-time counting, address rules, password masking, idle stop) and the
accuracy scoring. One more test runs the real model when it's installed; the `tests` workflow downloads it so that test
runs too.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/sample` | the sample video and its setup |
| POST | `/api/videos` | upload a video (multipart `file`) |
| GET | `/api/videos/{id}` | video details |
| GET | `/api/videos/{id}/frame.jpg` | first frame |
| GET | `/api/videos/{id}/file` | the video |
| DELETE | `/api/videos/{id}` | delete a video and its results |
| POST | `/api/videos/{id}/jobs` | start an analysis with a setup (line, zones, gates, fps, window, conf, tiled) |
| GET | `/api/jobs/{id}` | progress, and the result when done |
| DELETE | `/api/jobs/{id}` | cancel |
| POST | `/api/live` | connect to a camera (`{"url": ...}`, or `"sample"`) and get its first picture |
| POST | `/api/live/{id}/start` | start watching with a setup |
| GET | `/api/live/{id}` | status and running report |
| GET | `/api/live/{id}/frame.jpg` | newest analysed picture |
| POST | `/api/live/{id}/stop` | stop watching |

## Privacy

Videos and camera pictures are processed on the server that runs this app and nowhere else. Uploads and results are
deleted after 24 hours, or straight away from the results page; live camera pictures are never stored. Traffic footage
can show number plates and people, so only use video you're allowed to use, and tell people when a camera records them
where the law requires it.

## Credits and licences

- Detector: [YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) by Megvii, Apache-2.0. The model file is downloaded,
  not stored in this repository.
- Sample clip: from Pexels under the [Pexels licence](https://www.pexels.com/license/). It is downloaded by
  `app/get_sample.py`, not stored in this repository. `evals/highway/slit.jpg` is an image made from it.
