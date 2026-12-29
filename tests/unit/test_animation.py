"""What a GIF's bytes hold, the limits it is looked at within, and the silent looping video made of
them by the real ffmpeg."""

from __future__ import annotations

import asyncio
import json
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

import pytest

from nora.infra import animation, gif_process
from nora.infra.animation import GifLimits, gif_kind, loop_video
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


def _crafted(
    size: tuple[int, int], frames: int, delay: int = 2, *, canvas: tuple[int, int] | None = None,
) -> bytes:
    """A GIF of a few bytes for each frame that says it is `size` large; `delay` in 10 ms."""
    frame = (b"\x21\xf9\x04\x00" + struct.pack("<H", delay) + b"\x00\x00\x2c\x00\x00\x00\x00"
             + struct.pack("<HH", *size) + b"\x00\x02\x02\x44\x01\x00")
    return (b"GIF89a" + struct.pack("<HH", *(canvas or size)) + b"\x80\x00\x00" + bytes(6)
            + frame * frames + b";")


#: Each is past one limit alone.
TOO_LARGE = {
    "canvas": _crafted((13000, 13000), 3),
    "a frame larger than the canvas says": _crafted((13000, 13000), 3, canvas=(8, 8)),
    "frames": _crafted((4, 4), 1001),
    "pixels of all frames": _crafted((2048, 2048), 129),
    "length": _crafted((320, 320), 40, 65535),
    "length of frames that say they last no time": _crafted((4, 4), 601, 0),
}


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
async def test_a_gif_is_an_animation_only_when_whole_frames_of_it_differ(data, kind):
    assert await gif_kind(data) == kind


@pytest.mark.parametrize("data", TOO_LARGE.values(), ids=TOO_LARGE)
def test_a_gif_past_a_limit_is_refused_before_a_pixel_of_it_is_decoded(data, monkeypatch):
    # Anything the decoder is asked for ends in "broken" here.
    monkeypatch.setattr(gif_process.Image, "open", lambda *_, **__: pytest.fail("it was decoded"))
    assert len(data) < 50_000
    assert gif_process.look(data, asdict(GifLimits())) == "too_large"
    with pytest.raises(gif_process.TooLargeError):  # nor does ffmpeg get to see it
        gif_process.video(data, asdict(GifLimits()))


@pytest.mark.parametrize("data", [
    _crafted((2048, 2048), 128), _crafted((4, 4), 1000), _crafted((4, 4), 600, 0),
    _crafted((4, 4), 2, 3000)])
def test_a_gif_at_a_limit_is_let_through(data):
    gif_process.within(data, asdict(GifLimits()))


async def test_a_file_too_large_to_be_read_starts_no_process(monkeypatch):
    monkeypatch.setattr(animation, "answer_of", lambda *_: pytest.fail("a process was started"))
    small = GifLimits(gif_bytes=len(MOVING) - 1)
    assert await gif_kind(MOVING, limits=small) == "too_large"
    assert await loop_video(MOVING, limits=small) is None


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
async def test_a_video_that_would_be_cut_at_its_size_limit_is_none():
    whole = await loop_video(MOVING)
    assert whole is not None
    assert await loop_video(MOVING, limits=GifLimits(video_bytes=len(whole) + 1)) == whole
    assert await loop_video(MOVING, limits=GifLimits(video_bytes=1000)) is None


async def test_an_ffmpeg_that_fails_gives_none(monkeypatch, tmp_path):
    (tmp_path / "ffmpeg").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "ffmpeg").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert await loop_video(MOVING) is None


async def test_what_takes_too_long_is_killed_and_gives_none(monkeypatch, tmp_path):
    script, started, start = tmp_path / "sleeps.py", [], asyncio.create_subprocess_exec
    script.write_text("import time; time.sleep(30); print('still', end='')")

    async def kept(*args, **how):
        started.append(await start(*args, **how))
        return started[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", kept)
    monkeypatch.setattr(animation, "_SCRIPT", str(script))
    short = GifLimits(wall_seconds=0.2)
    assert await gif_kind(MOVING, limits=short) == "broken"
    assert await loop_video(MOVING, limits=short) is None
    assert [process.returncode for process in started] == [-signal.SIGKILL] * 2


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux keeps a limit on memory")
async def test_decoding_past_the_memory_limit_ends_the_process_and_not_nora():
    large = gif_bytes("red", "blue", size=(2000, 2000))
    assert await gif_kind(large) == "animated"
    little = GifLimits(memory=64 * 1024 * 1024)
    assert await gif_kind(large, limits=little) == "broken"


async def test_a_disk_that_takes_no_file_gives_none(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))
    assert await gif_kind(MOVING) == "broken"
    assert await loop_video(MOVING) is None
