"""Frames for faces come from across a whole video, cut by the real ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from nora.infra.vision.preprocess import FrameExtractionError
from nora.media.adapters import video_frames
from nora.media.adapters.video_frames import MAX_FRAMES, FfmpegFrames

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg")


def _clip(
    folder: Path, seconds: int, *, rate: int = 5, sound: tuple[str, ...] = (),
) -> bytes:
    out = folder / "clip.mp4"
    subprocess.run(  # noqa: S603 - fixed ffmpeg argv, a tmp path
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         f"testsrc=size=160x120:rate={rate}:duration={seconds}", *sound, str(out)], check=True)
    return out.read_bytes()


@pytest.mark.parametrize(("seconds", "frames"), [(3, 3), (40, MAX_FRAMES)])
async def test_a_video_is_sampled_evenly_and_never_more_than_the_limit(
    tmp_path: Path, seconds: int, frames: int,
) -> None:
    stills = await FfmpegFrames().sample(_clip(tmp_path, seconds))
    assert stills is not None
    assert len(set(stills)) == frames, "each still is a different moment"
    assert all(still.startswith(b"\x89PNG") for still in stills)


async def test_a_photo_with_longer_music_keeps_the_frames_it_has(tmp_path: Path) -> None:
    """Such a story holds one picture a second, and its last moment lies past the last one."""
    stills = await FfmpegFrames().sample(_clip(
        tmp_path, 15, rate=1, sound=("-f", "lavfi", "-i", "sine=duration=15.12")))
    assert stills is not None
    assert len(stills) == MAX_FRAMES - 1


async def test_a_cut_that_fails_makes_the_video_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cuts = 0

    async def second_fails(data: bytes, at_seconds: float) -> bytes:
        nonlocal cuts
        cuts += 1
        if cuts == 2:
            raise FrameExtractionError("ffmpeg did not finish")
        return b"a frame"

    monkeypatch.setattr(video_frames, "extract_frame", second_fails)
    assert await FfmpegFrames().sample(_clip(tmp_path, 3)) is None


async def test_bytes_that_are_no_video_give_no_frames() -> None:
    assert await FfmpegFrames().sample(b"generated, not a video") is None
