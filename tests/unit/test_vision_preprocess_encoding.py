"""JPEG quality scale and true transcoded MIME propagation for media preprocessing."""

from __future__ import annotations

import asyncio
import base64
import shutil

import pytest

from nora.config import MediaConfig
from nora.infra.vision.client import VisionResult
from nora.infra.vision.comprehend import MediaComprehender
from nora.infra.vision.preprocess import (
    IMAGE_JPEG_QUALITY,
    VideoCut,
    VideoWindow,
    preprocess_media,
    preprocessed_media_type,
)

RED_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
async def test_jpeg_preprocess_uses_valid_mjpeg_quality_and_stays_under_byte_limit():
    """ffmpeg mjpeg `-q:v` runs 2 (best) to 31 (worst); the encoded still must beat
    worst-quality clamping and remain well under the vision byte ceiling."""
    assert 2 <= IMAGE_JPEG_QUALITY <= 5
    src_proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=2560x1440:rate=1",
        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    png_bytes, _ = await src_proc.communicate()
    assert src_proc.returncode == 0 and png_bytes

    worst_proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0", "-vf", "scale='min(1600,iw)':-2",
        "-q:v", "31", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    worst_jpg, _ = await worst_proc.communicate(input=png_bytes)
    assert worst_proc.returncode == 0 and worst_jpg

    encoded = await preprocess_media(png_bytes, "image/png")
    assert encoded[:3] == b"\xff\xd8\xff"
    assert len(encoded) > len(worst_jpg) * 2
    assert len(encoded) < MediaConfig().vision_max_bytes


async def test_comprehend_sends_true_transcoded_mime_type_and_preserves_fallback(monkeypatch):
    """Transcoded images become image/jpeg and cut video windows become video/mp4;
    a preprocessing fallback that returns original bytes preserves the original MIME."""
    seen: list[str] = []

    class _Recorder:
        async def describe(self, *, data, media_type, **_kw):
            seen.append(media_type)
            return VisionResult(
                available=True,
                description='{"title":"t","description":"d","content":""}',
            )

        async def complete(self, **_kw):
            return '{"title":"t","description":"d","content":""}'

    async def _fake_cut(_data, **_kw):
        return VideoCut(
            windows=(VideoWindow(start_seconds=0.0, seconds=4.0, data=b"mp4-bytes"),),
            duration_seconds=4.0, covered_seconds=4.0, capped=False,
        )

    async def _fake_preprocess(data, media_type, **_kw):
        return b"\xff\xd8\xff" if media_type == "image/png" else data

    monkeypatch.setattr("nora.infra.vision.comprehend.preprocess_media", _fake_preprocess)
    comp = MediaComprehender(
        client=_Recorder(),  # type: ignore[arg-type]
        describe_models={"image": "m", "video": "m"},
        cut=_fake_cut,
    )
    await comp.describe(data=RED_PNG, media_type="image/png")
    await comp.describe(data=b"RIFF....WEBP", media_type="image/webp")
    await comp.describe(data=b"mov-bytes", media_type="video/quicktime")
    assert seen == ["image/jpeg", "image/webp", "video/mp4"]
    assert preprocessed_media_type("audio/ogg", original=b"a", output=b"a") == "audio/ogg"
