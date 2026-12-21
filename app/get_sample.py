"""Download the sample clip: "A Double Lane Highway For Road Travelers" from Pexels (video 4261446), free to use under
the Pexels licence (https://www.pexels.com/license/). It isn't stored in this repository. Usage: python -m app.get_sample"""

from __future__ import annotations

from app.detect import ROOT
from app.get_model import fetch

PAGE = "https://www.pexels.com/video/a-double-lane-highway-for-road-travelers-4261446/"
URL = "https://videos.pexels.com/video-files/4261446/4261446-hd_1280_720_25fps.mp4"
SHA256 = "90b377b010139f9150aa9c4336397f1956cccd57b6beebca25bd3c854f1e9fde"
SAMPLE = ROOT / "samples" / "highway.mp4"

if __name__ == "__main__":
    fetch(URL, SAMPLE, SHA256)
