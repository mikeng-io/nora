"""Makes one small copy in a process of its own, run as a script (`small_copy_maker` starts it).

Decoding a file somebody else made can take any time and any memory, and a thread that decodes
cannot be stopped; this process can. It takes the original on stdin and the limits as one JSON
argument, and writes a line of JSON, then the copy's bytes. No copy, but an answer, means the
original gives none, ever; no answer means it ran out of something. It imports nothing of Nora, so
it starts at once and has nothing of hers in it.
"""

from __future__ import annotations

import contextlib
import json
import os
import resource
import subprocess
import sys
from io import BytesIO
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

_FORMATS = ("JPEG", "PNG", "GIF", "WEBP")
_QUALITY = 80
#: Where a video's still is taken, in seconds: the first frames are often black.
_STILL_AT = 1.0
_ORIENTATION = 0x0112
#: The orientations that swap width and height.
_ON_ITS_SIDE = (5, 6, 7, 8)


class RefusedError(Exception):
    """The picture gives no copy; `size` is its own upright, when that could be told."""

    def __init__(self, size: tuple[int, int] | None = None) -> None:
        super().__init__()
        self.size = size


def shrink(
    data: bytes, *, long_side: int, most_pixels: int,
) -> tuple[bytes, tuple[int, int], tuple[int, int]]:
    """The small copy of one still, upright, as WebP, with nothing but its pixels; its size, and
    the still's own upright."""
    size: tuple[int, int] | None = None
    try:
        with Image.open(BytesIO(data), formats=_FORMATS) as image:
            # Known from the header, before a pixel is decoded.
            too_many = image.width * image.height > most_pixels
            # A PNG is decoded whole to say how it is turned, so one that large stays unmeasured.
            if not (too_many and image.format == "PNG"):
                on_its_side = image.getexif().get(_ORIENTATION) in _ON_ITS_SIDE
                size = image.size[::-1] if on_its_side else image.size
            if size is None or too_many:
                raise RefusedError(size)
            mode = "RGBA" if image.has_transparency_data else "RGB"
            still: Image.Image = image
            if image.mode.startswith("I"):
                # Sixteen bits of grey: a plain conversion would cut each off at 255, all white.
                mode, still = "RGB", image.convert("I").point(lambda grey: grey / 256).convert("L")
            elif image.format != "JPEG":
                # A JPEG shrinks while it is decoded, but only as the object that was opened.
                still = image.convert(mode)
            still.thumbnail((long_side, long_side), Image.Resampling.LANCZOS)
            still = ImageOps.exif_transpose(still)
            # ponytail: a wide colour profile is dropped, not converted, so its colours look duller.
            clean = Image.new(mode, still.size)
            clean.paste(still.convert(mode))
            out = BytesIO()
            clean.save(out, format="WEBP", quality=_QUALITY)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError,
            SyntaxError) as exc:
        raise RefusedError(size) from exc
    return out.getvalue(), clean.size, size


def _tool(*args: str) -> bytes:
    """What ffmpeg or ffprobe wrote; raises when it failed, which another try may not."""
    return subprocess.run(  # noqa: S603 - fixed programs and arguments, no shell
        args, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL).stdout


def _still(video: bytes, *, most_pixels: int) -> tuple[bytes, float | None]:
    """One frame of a video as PNG, and the video's length."""
    # Video containers need a file that can be sought in; whoever started this deletes the folder.
    with open("original", "wb") as file:
        file.write(video)
    quiet = ("-hide_banner", "-loglevel", "error", "-threads", "1", "-max_pixels", str(most_pixels))
    seconds = None
    with contextlib.suppress(ValueError, subprocess.CalledProcessError):
        told = float(_tool("ffprobe", *quiet, "-show_entries", "format=duration", "-of",
                           "default=noprint_wrappers=1:nokey=1", "file:original"))
        seconds = told if told > 0 else None
    at = min(_STILL_AT, (seconds or 0.0) / 2)
    return _tool("ffmpeg", *quiet, "-ss", f"{at:.3f}", "-i", "file:original", "-frames:v", "1",
                 "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"), seconds


def _limit(memory: int, seconds: int) -> None:
    """Bounds that whatever this starts inherits, and that hold if Nora is no more."""
    if sys.platform == "linux":  # Elsewhere the kernel does not keep this one.
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with contextlib.suppress(OSError):
        os.nice(10)


def main(asked: dict[str, Any]) -> None:
    _limit(asked["memory"], asked["seconds"])
    data, seconds = sys.stdin.buffer.read(), None
    if asked["video"]:
        data, seconds = _still(data, most_pixels=asked["most_pixels"])
    copy, small = b"", None
    size: tuple[int, int] | None
    try:
        copy, small, size = shrink(
            data, long_side=asked["long_side"], most_pixels=asked["most_pixels"])
    except RefusedError as refused:
        size = refused.size
    answer = {"small": small, "size": size, "seconds": seconds}
    sys.stdout.buffer.write(json.dumps(answer).encode() + b"\n" + copy)


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
