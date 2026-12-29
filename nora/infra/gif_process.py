"""Looks at one GIF, or makes it a video, in a process of its own, run as a script (`animation`
starts it). It takes the GIF on stdin and its limits as one JSON argument, and writes what the GIF
is, or the video. How large, how many and how long is told from the blocks of the file, before a
pixel is decoded, and too much is refused there. It imports no Nora, to start at once."""

from __future__ import annotations

import contextlib
import json
import os
import resource
import subprocess
import sys
import warnings
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from PIL import Image

#: A frame said to last less than 20 ms is shown for 100 ms, by browsers and by ffmpeg.
_LEAST_DELAY, _USUAL_DELAY = 2, 10


class TooLargeError(Exception):
    """More pixels, frames or seconds than may be decoded."""


@dataclass(frozen=True)
class Measured:
    """`pixels` of the whole canvas, as large as its largest frame makes it."""

    pixels: int
    frames: int
    seconds: float


def _after_blocks(data: bytes, at: int) -> int:
    """Where the chain of data blocks that starts at `at` ends."""
    while size := data[at]:
        at += size + 1
    return at + 1


def _table(flags: int) -> int:
    """The bytes of the colour table that `flags` announce."""
    return 3 << (flags & 7) + 1 if flags & 0x80 else 0


def measure(data: bytes) -> Measured:
    """Read from the file's blocks alone, in one pass. Raises IndexError when it ends inside one and
    ValueError when it is no GIF."""
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("no GIF")

    def word(at: int) -> int:
        return data[at] | data[at + 1] << 8

    width, height, frames, hundredths, delay = word(6), word(8), 0, 0, 0
    at = 13 + _table(data[10])
    while at < len(data) and data[at] != 0x3B:
        if data[at] == 0x21:
            if data[at + 1] == 0xF9:
                delay = word(at + 4)
            at = _after_blocks(data, at + 2)
        elif data[at] == 0x2C:
            width = max(width, word(at + 1) + word(at + 5))
            height = max(height, word(at + 3) + word(at + 7))
            frames += 1
            hundredths += delay if delay >= _LEAST_DELAY else _USUAL_DELAY
            delay = 0
            at = _after_blocks(data, at + 11 + _table(data[at + 9]))
        else:
            at += 1  # a stray byte between blocks, which decoders pass over
    return Measured(width * height, frames, hundredths / 100)


def within(data: bytes, limits: dict[str, Any]) -> Measured:
    """What `measure` finds, or TooLargeError."""
    found = measure(data)
    if (found.pixels > limits["pixels"] or found.frames > limits["frames"]
            or found.pixels * found.frames > limits["all_pixels"]
            or found.seconds > limits["gif_seconds"]):
        raise TooLargeError
    return found


def look(data: bytes, limits: dict[str, Any]) -> str:
    """`animated`, `still`, `broken` or `too_large`: what `animation.GifKind` says of them."""
    try:
        frames = within(data, limits).frames
        # Pillow only warns of a picture up to twice as large as it may be.
        Image.MAX_IMAGE_PIXELS = limits["pixels"]
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(data), formats=["GIF"]) as picture:
            first, moves = picture.convert("RGBA").tobytes(), False
            for index in range(1, frames):
                picture.seek(index)
                moves |= picture.convert("RGBA").tobytes() != first
    except (TooLargeError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return "too_large"
    except Exception:  # noqa: BLE001 — Pillow raises many kinds on hostile bytes
        return "broken"
    return "animated" if moves else "still"


def video(data: bytes, limits: dict[str, Any]) -> bytes:
    """The GIF as H.264 in yuv420p, with even sides and no sound; the same GIF gives the same bytes
    again. Raises when it cannot be made whole."""
    within(data, limits)
    with open("original", "wb") as file:
        file.write(data)
    # Scaled before frames are repeated: a repeated frame is then the same one, not another copy.
    shown = ("scale=ceil(iw/2)*2:ceil(ih/2)*2:flags=lanczos,setsar=1,format=yuv420p,"
             f"fps={limits['fps']}")
    subprocess.run([  # noqa: S603, S607 - a fixed program and arguments, no shell
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-filter_threads", "1", "-threads", "1", "-max_pixels", str(limits["pixels"]),
        "-protocol_whitelist", "file", "-f", "gif", "-i", "file:original",
        "-vf", shown, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-threads", "1", "-t", str(limits["gif_seconds"]), "-fs", str(limits["video_bytes"]),
        "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
        "-movflags", "+faststart", "-f", "mp4", "file:video",
    ], check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.path.getsize("video") >= limits["video_bytes"]:
        raise TooLargeError  # ffmpeg ends there without a word, and the rest is missing
    with open("video", "rb") as file:
        return file.read()


def _limit(memory: int, seconds: int) -> None:
    """Bounds that whatever this starts inherits, and that hold if Nora is no more."""
    if sys.platform == "linux":  # Elsewhere the kernel does not keep this one.
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with contextlib.suppress(OSError):
        os.nice(10)


def main(asked: dict[str, Any]) -> None:
    limits = asked["limits"]
    _limit(limits["memory"], limits["cpu_seconds"])
    data = sys.stdin.buffer.read()
    answer = video(data, limits) if asked["video"] else look(data, limits).encode()
    sys.stdout.buffer.write(answer)


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
