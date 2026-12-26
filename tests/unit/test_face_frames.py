"""Frames for faces come from across a whole video, cut by the real ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from nora.infra.vision.preprocess import FrameExtractionError, extract_frame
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


@pytest.mark.parametrize(("failing", "past_end"), [(3, False), (2, True), (2, False)],
                         ids=["last-failed", "cut-short", "failed"])
async def test_a_moment_that_fails_makes_the_video_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: int, past_end: bool,
) -> None:
    cuts = 0

    async def one_fails(data: bytes, at_seconds: float) -> bytes:
        nonlocal cuts
        cuts += 1
        if cuts == failing:
            raise FrameExtractionError("no frame", past_end=past_end)
        return b"a frame"

    monkeypatch.setattr(video_frames, "extract_frame", one_fails)
    assert await FfmpegFrames().sample(_clip(tmp_path, 3)) is None


async def test_bytes_that_are_no_video_give_no_frames() -> None:
    assert await FfmpegFrames().sample(b"generated, not a video") is None


@pytest.mark.parametrize(("complaint", "past_end"), [(b"", True), (b"partial file", False)])
async def test_only_a_clip_read_without_complaint_has_ended(
    complaint: bytes, past_end: bool,
) -> None:
    async def nothing_came(*_: object) -> tuple[int, bytes, bytes]:
        return 0, b"", complaint

    with pytest.raises(FrameExtractionError) as refused:
        await extract_frame(b"generated clip", 14.5, runner=nothing_came)
    assert refused.value.past_end is past_end
