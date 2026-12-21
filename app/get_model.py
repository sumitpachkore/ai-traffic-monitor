"""Download the YOLOX-s detector (Apache-2.0, by Megvii) and check it. Usage: python -m app.get_model"""

from __future__ import annotations

import hashlib
import sys
import urllib.request

from app.detect import MODEL

URL = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx"
SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url: str, dest, expected: str | None) -> None:
    if dest.exists() and (expected is None or sha256(dest) == expected):
        print(f"Already there: {dest}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"Downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "traffic-monitor-setup"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    if expected and sha256(tmp) != expected:
        tmp.unlink()
        sys.exit("The download doesn't match the expected checksum. Nothing was saved.")
    tmp.replace(dest)
    print(f"Saved {dest}")


if __name__ == "__main__":
    fetch(URL, MODEL, SHA256)
