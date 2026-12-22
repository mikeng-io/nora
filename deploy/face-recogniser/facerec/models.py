"""The two pinned models and their licences, and the fetch the image build runs:
`python models.py <dir>`.

Standard library only, so the build can run it before any dependency is installed. Every file is
kept only if its sha256 is the pinned one; otherwise all are deleted and the build fails. The
licences are upstream's own files, placed beside the models they cover.
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

YUNET = "face_detection_yunet_2023mar.onnx"
SFACE = "face_recognition_sface_2021dec.onnx"
MODEL_SHA256 = {
    YUNET: "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    SFACE: "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
}
#: YuNet is MIT, SFace Apache 2.0.
LICENCE_SHA256 = {
    "LICENSE-yunet": "c83b8120c50ccbd4c4f96edf53141bdd566ebb8f8e9227e415326aa1b1aba958",
    "LICENSE-sface": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
}
#: OpenCV Zoo at a fixed commit (see models/MODELS.md).
_SOURCE = "https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/"
_PATHS = {
    YUNET: "face_detection_yunet/" + YUNET,
    SFACE: "face_recognition_sface/" + SFACE,
    "LICENSE-yunet": "face_detection_yunet/LICENSE",
    "LICENSE-sface": "face_recognition_sface/LICENSE",
}


def _check(directory: Path, pins: dict[str, str]) -> None:
    for name, expected in pins.items():
        actual = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        if actual != expected:
            raise RuntimeError(f"{name} does not match its pinned sha256")


def verify(directory: Path) -> None:
    """Raise unless every model in `directory` has its pinned bytes."""
    _check(directory, MODEL_SHA256)


def fetch(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, path in _PATHS.items():
        with urllib.request.urlopen(_SOURCE + path, timeout=120) as response:  # noqa: S310
            (directory / name).write_bytes(response.read())
    try:
        _check(directory, {**MODEL_SHA256, **LICENCE_SHA256})
    except RuntimeError:
        for name in _PATHS:
            (directory / name).unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    fetch(Path(sys.argv[1]))
