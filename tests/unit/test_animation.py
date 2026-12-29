"""What a GIF's bytes hold, and the silent looping video made of them by the real ffmpeg."""

from __future__ import annotations

import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from nora.infra.animation import gif_kind, loop_video
from tests.builders import gif_bytes, gif_that_stands_still

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="real ffmpeg not installed here")

MOVING = gif_bytes("red", "blue", "green")


def _streams(path: Path) -> list[dict]:
    said = subprocess.run(  # noqa: S603 - fixed argv, a file of this test
        ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(path)],
        capture_output=True, check=True).stdout
    return json.loads(said)["streams"]


@pytest.mark.parametrize(("data", "kind"), [
    (MOVING, "animated"),
    (gif_bytes("red", "blue", "red"), "animated"),
    (gif_bytes("red"), "still"),
    (gif_that_stands_still(), "still"),
    (b"GIF89a" + b"\x00" * 32, "broken"),
    (MOVING[:-20], "broken"),
    (b"\x89PNG\r\n\x1a\n", "broken"),
    (b"", "broken"),
])
def test_a_gif_is_an_animation_only_when_whole_frames_of_it_differ(data, kind):
    assert gif_kind(data) == kind


@needs_ffmpeg
@pytest.mark.parametrize(("size", "even"), [((24, 16), (24, 16)), ((25, 17), (26, 18))])
async def test_the_video_is_one_silent_h264_picture_as_long_as_the_gif(tmp_path, size, even):
    video = await loop_video(gif_bytes("red", "blue", "green", size=size, ms=200))
    assert video is not None
    (tmp_path / "v.mp4").write_bytes(video)
    (stream,) = _streams(tmp_path / "v.mp4")  # no sound beside it
    assert (stream["codec_name"], stream["pix_fmt"], stream["width"], stream["height"]) == (
        "h264", "yuv420p", *even)
    frames, rate = int(stream["nb_read_frames"]), Fraction(stream["r_frame_rate"])
    assert frames / rate == Fraction(3 * 200, 1000)


@needs_ffmpeg
async def test_the_same_gif_gives_the_same_video_so_a_send_may_be_tried_again():
    first, again = await loop_video(MOVING), await loop_video(MOVING)
    assert first is not None and first == again


@needs_ffmpeg
async def test_bytes_ffmpeg_cannot_read_give_no_video():
    assert await loop_video(b"GIF89a" + b"\x00" * 32) is None


@pytest.mark.parametrize("code", [None, 1, 0])
async def test_a_run_that_ends_without_a_video_gives_none(code):
    """None is what a missing ffmpeg and one that ran out of time both come to."""
    async def run(_args, _timeout, _data):
        return code, b"", b""

    assert await loop_video(MOVING, run=run) is None
