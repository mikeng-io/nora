"""Frames for faces come from across a whole video, cut by the real ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from nora.media.adapters.video_frames import MAX_FRAMES, FfmpegFrames

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg")


def _clip(folder: Path, seconds: int) -> bytes:
    out = folder / "clip.mp4"
    subprocess.run(  # noqa: S603 - fixed ffmpeg argv, a tmp path
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         f"testsrc=size=160x120:rate=5:duration={seconds}", str(out)], check=True)
    return out.read_bytes()


@pytest.mark.parametrize(("seconds", "frames"), [(3, 3), (40, MAX_FRAMES)])
async def test_a_video_is_sampled_evenly_and_never_more_than_the_limit(
    tmp_path: Path, seconds: int, frames: int,
) -> None:
    stills = await FfmpegFrames().sample(_clip(tmp_path, seconds))
    assert stills is not None
    assert len(set(stills)) == frames, "each still is a different moment"
    assert all(still.startswith(b"\x89PNG") for still in stills)


async def test_bytes_that_are_no_video_give_no_frames() -> None:
    assert await FfmpegFrames().sample(b"generated, not a video") is None
