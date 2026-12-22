from __future__ import annotations

import io
import shutil

import cv2
import numpy as np
import pytest
from PIL import Image

import synthetic
from facerec import engine
from facerec.engine import Engine, UndecodableError, decode, png_header
from facerec.models import verify


@pytest.fixture(scope="module")
def reader(models):
    return Engine(models)


def test_every_face_is_found_and_measured(reader):
    reading = reader.read(synthetic.encode(synthetic.scene(1024, 512, 3)))
    assert (reading.width, reading.height, len(reading.faces)) == (1024, 512, 3)
    for face in reading.faces:
        assert len(face.vector) == 128
        assert np.linalg.norm(face.vector) == pytest.approx(1.0, abs=1e-6)
        x, y, w, h = face.box
        assert 0 <= x < 1024 and 0 <= y < 512 and face.size == min(w, h) >= engine.MIN_FACE_PX
        assert face.score >= engine.SCORE_THRESHOLD and face.sharpness > 0
        assert abs(face.turn) < 0.2


def test_a_picture_without_faces_is_nothing_found(reader):
    reading = reader.read(synthetic.encode(synthetic.scene(800, 600, 0)))
    assert reading.faces == () and not reading.truncated


def _trial_faces(models, image):
    """extract.py's faces(), as the trial ran it."""
    det = cv2.FaceDetectorYN.create(str(models / "face_detection_yunet_2023mar.onnx"), "",
                                    (320, 320), 0.8)
    rec = cv2.FaceRecognizerSF.create(str(models / "face_recognition_sface_2021dec.onnx"), "")
    k = min(1, 1280 / max(image.shape[:2]))
    s = cv2.resize(image, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else image
    det.setInputSize((s.shape[1], s.shape[0]))
    _, found = det.detect(s)
    out = []
    for r in found if found is not None else []:
        r = r.copy()
        r[:14] /= k
        x, y, w, h = r[:4]
        if min(w, h) < 32:
            continue
        v = rec.feature(rec.alignCrop(image, r)).ravel()
        out.append(([int(a) for a in (x, y, w, h)], v / np.linalg.norm(v)))
    return out


def test_results_match_the_trial_settings(models, reader):
    """A large picture is detected on a 1280 px copy and measured on the original, as the
    trial did; same boxes and the same vectors."""
    data = synthetic.encode(synthetic.scene(4000, 3000, 12, face_size=512))
    trial = _trial_faces(models, decode(data))
    ours = reader.read(data).faces
    assert len(ours) == len(trial) == 12
    for (box, vector) in trial:
        match = next(f for f in ours if list(f.box) == box)
        assert np.allclose(match.vector, vector, atol=1e-6)


def _sideways_jpeg(orientation: int | None) -> bytes:
    """A face stored rotated a quarter turn; EXIF orientation 6 says to turn it upright."""
    upright = cv2.cvtColor(synthetic.scene(512, 768, 1, face_size=512), cv2.COLOR_BGR2RGB)
    stored = Image.fromarray(np.ascontiguousarray(np.rot90(upright, k=1)))
    buffer = io.BytesIO()
    exif = stored.getexif()
    if orientation is not None:
        exif[0x0112] = orientation
    stored.save(buffer, "JPEG", quality=92, exif=exif)
    return buffer.getvalue()


def test_exif_orientation_is_applied(reader):
    turned = reader.read(_sideways_jpeg(6))
    assert (turned.width, turned.height) == (512, 768) and len(turned.faces) == 1
    # Positive control: the same stored pixels without the tag are read sideways.
    ignored = reader.read(_sideways_jpeg(None))
    assert (ignored.width, ignored.height) == (768, 512) and ignored.faces == ()


@pytest.mark.parametrize(("data", "reason"), [
    (b"plain text, not a picture", "format"),
    (b"GIF89a" + b"\0" * 64, "format"),
    (b"\xff\xd8\xff\xe0 truncated jpeg", "corrupt"),
    (png_header(10_000, 5_001), "too_large"),
])
def test_what_is_not_a_readable_picture_is_undecodable(data, reason):
    with pytest.raises(UndecodableError) as refused:
        decode(data)
    assert refused.value.reason == reason


def test_the_pixel_cap_admits_a_picture_just_under_it():
    """Positive control for `too_large`: the crafted header is refused for its size alone."""
    with pytest.raises(UndecodableError) as refused:
        decode(png_header(10_000, 4_999))
    assert refused.value.reason == "corrupt"
    engine.check_pixel_cap()


def test_more_faces_than_the_cap_keeps_the_best_and_says_so(models, monkeypatch):
    monkeypatch.setattr(engine, "MAX_FACES", 2)
    reading = Engine(models).read(synthetic.encode(synthetic.scene(1024, 512, 3)))
    assert len(reading.faces) == 2 and reading.truncated
    assert reading.faces[0].score >= reading.faces[1].score


def test_the_fingerprint_names_both_models_and_the_preprocessing(monkeypatch):
    first = engine.fingerprint()
    assert first["detector"] != first["recogniser"] and first["fingerprint"].startswith("sha256:")
    assert engine.fingerprint() == first
    monkeypatch.setattr(engine, "PREPROCESSING", "2")
    assert engine.fingerprint()["fingerprint"] != first["fingerprint"]
    monkeypatch.setattr(engine, "PREPROCESSING", "1")
    monkeypatch.setitem(engine.MODEL_SHA256, engine.SFACE, "0" * 64)
    assert engine.fingerprint()["fingerprint"] != first["fingerprint"]


def test_a_model_with_other_bytes_is_refused(models, tmp_path):
    for path in models.glob("*.onnx"):
        shutil.copy(path, tmp_path / path.name)
    verify(tmp_path)
    tampered = tmp_path / "face_recognition_sface_2021dec.onnx"
    data = bytearray(tampered.read_bytes())
    data[-1] ^= 1
    tampered.write_bytes(bytes(data))
    with pytest.raises(RuntimeError, match="pinned sha256"):
        verify(tmp_path)


def _row(first, second, nose):
    row = np.zeros(15, np.float32)
    row[4:6], row[6:8], row[8:10] = first, second, nose
    return row


def test_turn_reads_the_nose_along_the_eye_line():
    assert engine._turn(_row((0, 0), (10, 0), (5, 6))) == pytest.approx(0)
    assert engine._turn(_row((0, 0), (10, 0), (9, 6))) == pytest.approx(0.4)
    assert engine._turn(_row((0, 0), (10, 0), (1, 6))) == pytest.approx(-0.4)
    # A head tilted 30 degrees and facing the camera is not turned.
    c, s = np.cos(np.pi / 6), np.sin(np.pi / 6)
    tilt = np.array([[c, -s], [s, c]])
    assert engine._turn(_row(tilt @ (0, 0), tilt @ (10, 0), tilt @ (5, 6))) == pytest.approx(
        0, abs=1e-6)
