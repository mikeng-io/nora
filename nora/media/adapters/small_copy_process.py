"""Makes one small copy, or the clean film of a video, in a process of its own, run as a script
(`small_copy_maker` starts it).

A thread that decodes cannot be stopped; this can. It takes the original on stdin and the limits as
one JSON argument, and writes a line of JSON, then the copy. An answer without a copy means there
can be none, no answer that it ran out of something. It imports no Nora, to start at once."""

from __future__ import annotations

import contextlib
import json
import os
import resource
import shutil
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
#: The units of a film's stream that are its pictures and their setup, by the codecs browsers play.
#: Whoever started this holds the same list (`clean_film`) and reads the copy back by it.
_PICTURE_UNITS = {"h264": "1|5|7|8", "hevc": "0-9|16-21|32-34"}
#: The setup of HEVC: how long it is before its units, those that belong there, and how far into a
#: film just written it begins and ends.
_SETUP_HEAD, _SETUP_UNITS, _SETUP_WITHIN = 23, (32, 33, 34), 1024 * 1024

#: How many packets of sound may go unheard: the first few only warm a decoder up, and the last may
#: outlast the pictures. Together less than a tenth of a second.
_UNHEARD = 4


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


def _taken_in(most_pixels: int) -> tuple[str, ...]:
    """Write the video to a file and say how it is to be read."""
    # Video containers need a file that can be sought in; whoever started this deletes the folder.
    with open("original", "wb") as file:
        shutil.copyfileobj(sys.stdin.buffer, file)
    # Read as MP4 whatever it looks like: a playlist would have another file of this machine opened.
    return ("-hide_banner", "-loglevel", "error", "-threads", "1", "-max_pixels", str(most_pixels),
            "-f", "mov")


def _still(quiet: tuple[str, ...]) -> tuple[bytes, float | None]:
    """One frame of a video as PNG, and the video's length."""
    seconds = None
    with contextlib.suppress(ValueError, subprocess.CalledProcessError):
        told = float(_tool("ffprobe", *quiet, "-show_entries", "format=duration", "-of",
                           "default=noprint_wrappers=1:nokey=1", "file:original"))
        seconds = told if told > 0 else None
    at = min(_STILL_AT, (seconds or 0.0) / 2)
    return _tool("ffmpeg", *quiet, "-ss", f"{at:.3f}", "-i", "file:original", "-frames:v", "1",
                 "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"), seconds


def _codecs(quiet: tuple[str, ...]) -> tuple[str | None, bool]:
    """What the film is encoded with, None where there can be no copy; whether it has sound."""
    try:
        told = json.loads(
            _tool("ffprobe", *quiet, "-show_streams", "-of", "json", "file:original"))
    except subprocess.CalledProcessError as exc:
        if exc.returncode < 0:  # Stopped, at a limit: no word on the film.
            raise
        return None, False  # Broken, or no MP4 at all, as WebM is.
    films = [one for one in told["streams"] if one["codec_type"] == "video"
             and not one["disposition"]["attached_pic"]]
    sounds = [one for one in told["streams"] if one["codec_type"] == "audio"]
    codec = films[0]["codec_name"] if films else None
    # Colours only Dolby's own notes explain are wrong without them.
    alone = any(side.get("dv_bl_signal_compatibility_id") == 0
                for one in films[:1] for side in one.get("side_data_list", ()))
    if codec not in _PICTURE_UNITS or alone or any(
            one["codec_name"] != "aac" for one in sounds[:1]):
        return None, False
    return codec, bool(sounds)


def _left_out(quiet: tuple[str, ...], track: str) -> int:
    """How many packets of a track the film has and does not show, as after a quick cut."""
    def _flags(*how: str) -> list[bytes]:
        return _tool("ffprobe", *quiet, *how, "-select_streams", track, "-show_entries",
                     "packet=flags", "-of", "csv=p=0", "file:original").split()

    shown, held = _flags(), _flags("-ignore_editlist", "1")
    return abs(len(held) - len(shown)) + sum(b"D" in flags for flags in shown)


def _heard(quiet: tuple[str, ...], name: str) -> bool:
    """Whether all sound of the new file is sound: a wrong index can name other bytes as some."""
    try:
        _tool("ffmpeg", *quiet, "-xerror", "-err_detect", "explode", "-i", f"file:{name}",
              "-map", "0:a:0", "-f", "null", "-")
    except subprocess.CalledProcessError as exc:
        if exc.returncode < 0:
            raise
        return False
    return True


def _clean(quiet: tuple[str, ...]) -> str | None:
    """Write the film again as it is encoded, without the rest; the new file, or None for none."""
    codec, sounds = _codecs(quiet)
    # A copy would hold, and partly play, what somebody cut away before they sent it.
    if codec is None or _left_out(quiet, "V:0") or (
            sounds and _left_out(quiet, "a:0") > _UNHEARD):
        return None

    def _written_again(original: str, copy: str) -> None:
        _tool("ffmpeg", *quiet, "-i", f"file:{original}", "-map", "0:V:0",
              *(("-map", "0:a:0") if sounds else ()), "-c", "copy", "-map_metadata", "-1",
              "-map_chapters", "-1", "-bsf:v", f"filter_units=pass_types={_PICTURE_UNITS[codec]}",
              *(("-tag:v", "hvc1") if codec == "hevc" else ()), "-write_tmcd", "0",
              "-fflags", "+bitexact", "-movflags", "+faststart", "-f", "mp4", f"file:{copy}")

    name = "copy"
    _written_again("original", name)
    if codec == "hevc" and _setup_cleaned(name):
        name = "again"
        _written_again("copy", name)
    return name if not sounds or _heard(quiet, name) else None


def _setup_cleaned(name: str) -> bool:
    """Take the notes out of the setup of a film just written; whether there were any."""
    # The tool passes the setup on as it is. A gap stays there until the film is written once more.
    with open(name, "r+b") as file:
        start = file.read(_SETUP_WITHIN)
        at = start.find(b"hvcC") + 4
        size = int.from_bytes(start[at - 8:at - 4], "big") - 8
        setup = start[at:at + size]
        if at < 8 or size < _SETUP_HEAD or len(setup) < size:
            return False
        kept, arrays, here = 0, b"", _SETUP_HEAD
        for _ in range(setup[_SETUP_HEAD - 1]):
            begins = here
            here += 3
            for _ in range(int.from_bytes(setup[begins + 1:begins + 3], "big")):
                here += 2 + int.from_bytes(setup[here:here + 2], "big")
            if setup[begins:begins + 1] and setup[begins] & 63 in _SETUP_UNITS:
                kept, arrays = kept + 1, arrays + setup[begins:here]
        clean = setup[:_SETUP_HEAD - 1] + bytes([kept]) + arrays
        gap = size - len(clean)
        if gap < 8:  # No notes, or too few to be a box of nothing; then the copy is refused.
            return False
        file.seek(at - 8)
        file.write((len(clean) + 8).to_bytes(4, "big") + b"hvcC" + clean
                   + gap.to_bytes(4, "big") + b"free" + bytes(gap - 8))
    return True


def _limit(memory: int, seconds: int, most_bytes: int) -> None:
    """Bounds that whatever this starts inherits, and that hold if Nora is no more."""
    if sys.platform == "linux":  # Elsewhere the kernel does not keep this one.
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # A film may name the same bytes as many samples over, and would be written far larger.
    resource.setrlimit(resource.RLIMIT_FSIZE, (most_bytes, most_bytes))
    with contextlib.suppress(OSError):
        os.nice(10)


def main(asked: dict[str, Any]) -> None:
    _limit(asked["memory"], asked["seconds"], asked["most_bytes"])
    if asked["film"]:
        name = _clean(_taken_in(asked["most_pixels"]))
        sys.stdout.buffer.write(b"{}\n")
        if name is not None:
            with open(name, "rb") as film:
                shutil.copyfileobj(film, sys.stdout.buffer)
        return
    if asked["video"]:
        data, seconds = _still(_taken_in(asked["most_pixels"]))
    else:
        data, seconds = sys.stdin.buffer.read(), None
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
