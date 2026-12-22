from __future__ import annotations

from pathlib import Path

import pytest

import facerec  # noqa: F401 -- first, so OpenCV's decode limits are set before cv2 loads

MODELS = Path(__file__).resolve().parents[1] / "models"


@pytest.fixture(scope="session")
def models() -> Path:
    if not all((MODELS / name).is_file() for name in ("face_detection_yunet_2023mar.onnx",
                                                      "face_recognition_sface_2021dec.onnx")):
        pytest.fail("models missing: run `uv run python facerec/models.py models`")
    return MODELS
