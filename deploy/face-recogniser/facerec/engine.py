"""Find every face in one still image with YuNet and measure each with SFace.

The settings reproduce the trial that chose these models: detection on a copy whose longest
side is at most 1280 px, score threshold 0.8, faces under 32 px dropped, and SFace's own
five-landmark alignment cut from the full-resolution image. Any change to them, to the decode
or to the models is a different matcher: bump PREPROCESSING so its vectors are never compared
with the old ones.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from facerec import MAX_PIXELS
from facerec.models import MODEL_SHA256, SFACE, YUNET

PREPROCESSING = "1"
DETECT_LONG_SIDE = 1280
SCORE_THRESHOLD = 0.8
NMS_THRESHOLD = 0.3
TOP_K = 5000
MIN_FACE_PX = 32
#: Bounds the work one image can ask for. The trial kept every face; a picture with more
#: than this keeps its highest-scoring ones and says it was cut.
MAX_FACES = 64

_JPEG = b"\xff\xd8\xff"
_PNG = b"\x89PNG\r\n\x1a\n"


class UndecodableError(Exception):
    """The bytes are not a picture this service reads. `reason` is a fixed word, never content."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Face:
    box: tuple[int, int, int, int]
    score: float
    size: int
    sharpness: float
    turn: float
    vector: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class Reading:
    width: int
    height: int
    faces: tuple[Face, ...]
    truncated: bool


def fingerprint() -> dict[str, str]:
    """What a vector is comparable under: both models, this preprocessing and the OpenCV build
    that runs them. Vectors with different fingerprints are never compared."""
    parts = {
        "detector": MODEL_SHA256[YUNET],
        "recogniser": MODEL_SHA256[SFACE],
        "preprocessing": PREPROCESSING,
        "opencv": cv2.__version__,
    }
    digest = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
    return {**parts, "fingerprint": "sha256:" + digest}


def decode(data: bytes) -> np.ndarray:
    """JPEG, PNG or WebP to 8-bit BGR with EXIF orientation applied; anything else is refused
    before a decoder sees it, which keeps the rest of OpenCV's codecs off the input path."""
    if not (data.startswith((_JPEG, _PNG)) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        raise UndecodableError("format")
    try:
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error as error:
        # The size check is OpenCV's assertion on CV_IO_MAX_IMAGE_PIXELS / _WIDTH / _HEIGHT.
        reason = "too_large" if "CV_IO_MAX_IMAGE" in str(error) else "corrupt"
        raise UndecodableError(reason) from None
    if image is None:
        raise UndecodableError("corrupt")
    return image


def png_header(width: int, height: int) -> bytes:
    """A PNG that claims `width` x `height` and holds one empty row: a few bytes that would
    ask a decoder without a limit for the whole canvas."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"\0")) + chunk(b"IEND", b""))


def check_pixel_cap() -> None:
    """Refuse to start if OpenCV loaded before its limit was set: an image just over
    MAX_PIXELS must be refused as too large."""
    try:
        decode(png_header(10_000, MAX_PIXELS // 10_000 + 1))
    except UndecodableError as error:
        if error.reason == "too_large":
            return
    raise RuntimeError("OpenCV's pixel limit is not in force")


class Engine:
    """One detector and one recogniser. Not thread-safe: one per worker thread."""

    def __init__(self, models: Path) -> None:
        self._detector = cv2.FaceDetectorYN.create(
            str(models / YUNET), "", (320, 320), SCORE_THRESHOLD, NMS_THRESHOLD, TOP_K)
        self._recogniser = cv2.FaceRecognizerSF.create(str(models / SFACE), "")

    def read(self, data: bytes) -> Reading:
        image = decode(data)
        height, width = image.shape[:2]
        scale = min(1.0, DETECT_LONG_SIDE / max(height, width))
        small = (cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                 if scale < 1 else image)
        self._detector.setInputSize((small.shape[1], small.shape[0]))
        _, found = self._detector.detect(small)
        rows = [] if found is None else [r.copy() for r in found]
        for row in rows:
            row[:14] /= scale
        rows = [r for r in rows if min(r[2], r[3]) >= MIN_FACE_PX]
        rows.sort(key=lambda r: -float(r[14]))
        faces = tuple(self._measure(image, r) for r in rows[:MAX_FACES])
        return Reading(width, height, faces, truncated=len(rows) > MAX_FACES)

    def _measure(self, image: np.ndarray, row: np.ndarray) -> Face:
        crop = self._recogniser.alignCrop(image, row)
        vector = self._recogniser.feature(crop).ravel().astype(np.float64)
        vector /= np.linalg.norm(vector)
        x, y, w, h = (int(v) for v in row[:4])
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        return Face(
            box=(x, y, w, h),
            score=round(float(row[14]), 4),
            size=int(min(row[2], row[3])),
            sharpness=round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2),
            turn=round(_turn(row), 3),
            vector=tuple(float(v) for v in vector),
        )


# How far the nose tip sits along the line between the eyes, from their midpoint, as a fraction
# of the eye distance: 0 faces the camera, about ±0.5 is in profile, positive toward the eye on
# the image's right. Read along the eye line, so a tilted head is not read as a turned one.
def _turn(row: np.ndarray) -> float:
    first, second, nose = row[4:6], row[6:8], row[8:10]
    axis = second - first
    span = float(axis @ axis)
    if span == 0:
        return 0.0
    return float((nose - (first + second) / 2) @ axis) / span
