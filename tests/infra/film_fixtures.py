"""Films as phones write them, all generated: every place, maker, model and date in one is invented,
and each stands in it in every way a phone or a camera is known to write such a thing."""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

NORTH, WEST = "12.3456", "98.7654"
#: As ISO 6709 writes it, with a height.
PLACE = f"+{NORTH}-0{WEST}+007.000/"
#: What is written into the films, and so must be nowhere in a copy.
SECRETS = (NORTH.encode(), WEST.encode(), b"InventedMake", b"InventedPhone", b"2031-02",
           b"InventedHandler", b"InventedEncoder", b"Invented Chapter", b"\xa9xyz", b"com.apple",
           b"com.android", b"NOTED", b"x264", b"x265", b"Lavf")
#: The same day as a container's header counts it, in seconds since 1904.
DAY = (int(datetime(2031, 2, 2, 20, 5, 6, tzinfo=UTC).timestamp()) + 2082844800).to_bytes(4, "big")
_NOTE = f"NOTED {NORTH} {WEST}".encode()


#: A bare stream has no times; without these its first picture would count as cut away.
_TIMED = ("-bsf:v", "setts=ts=N/(10*TB):duration=1/(10*TB)")


def ffmpeg(*args: Any) -> None:
    found = shutil.which("ffmpeg")
    if found is None:
        pytest.skip("needs ffmpeg")
    subprocess.run(  # noqa: S603 - fixed arguments
        [found, "-y", "-loglevel", "error", *map(str, args)], check=True)


def _stream(folder: Path, codec: str) -> Path:
    """Two seconds of pictures with a note of the camera's inside the stream itself."""
    out = folder / f"raw.{codec}"
    encoder = {"h264": ("libx264", "-g", "10"),
               "hevc": ("libx265", "-x265-params", "log-level=error:keyint=10")}[codec]
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=2", "-pix_fmt", "yuv420p", "-c:v",
           *encoder, "-f", codec, out)
    data, note = out.read_bytes(), bytes([5, 16 + len(_NOTE), *range(1, 17)]) + _NOTE + b"\x80"
    unit = b"\0\0\1" + (b"\x06" if codec == "h264" else b"\x4e\x01") + note
    for start in (found.start() for found in re.finditer(b"\x00\x00\x01", data)):
        kind = data[start + 3] & 31 if codec == "h264" else data[start + 3] >> 1 & 63
        if kind == 5 if codec == "h264" else 16 <= kind <= 21:
            out.write_bytes(data[:start] + unit + data[start:])
            return out
    raise AssertionError("no picture to begin at")


def _box(kind: bytes, inside: bytes) -> bytes:
    return (len(inside) + 8).to_bytes(4, "big") + kind + inside


def beside_setup(film: bytes, box: bytes, *, inside: bytes = b"") -> bytes:
    """An HEVC film with `box` before its setup and `inside` at the end of that; its index has to
    stand behind its pictures, which then stay where they are."""
    data = bytearray(film)
    at = data.index(b"hvcC") - 4
    assert data.index(b"mdat") < at
    size = int.from_bytes(data[at:at + 4], "big")
    data[at:at + 4] = (size + len(inside)).to_bytes(4, "big")
    data[at + size:at + size] = inside
    data[at:at] = box
    for kind in (b"hvc1", b"stsd", b"stbl", b"minf", b"mdia", b"trak", b"moov"):
        at = data.rindex(kind, 0, at) - 4
        longer = int.from_bytes(data[at:at + 4], "big") + len(box) + len(inside)
        data[at:at + 4] = longer.to_bytes(4, "big")
    return bytes(data)


def _noted_setup(film: bytes) -> bytes:
    """The film with the same note in the setup of its HEVC stream, where an encoder may put one."""
    unit = b"\x4e\x01" + bytes([5, 16 + len(_NOTE), *range(1, 17)]) + _NOTE + b"\x80"
    data = bytearray(film)
    data[data.index(b"hvcC") + 4 + 22] += 1  # How many kinds of unit there are.
    return beside_setup(bytes(data), b"", inside=bytes([0x80 | 39]) + (1).to_bytes(2, "big")
                        + len(unit).to_bytes(2, "big") + unit)


def dolby(film: bytes, profile: int, fits: int) -> bytes:
    """The film as one in Dolby Vision, whose colours fit another standard, or none with 0."""
    says = (profile << 9 | 4 << 3 | 0b101).to_bytes(2, "big") + bytes([fits << 4])
    return beside_setup(film, _box(b"dvvC" if profile > 7 else b"dvcC", b"\1\0" + says + bytes(19)))


def _number(data: bytes, at: int) -> int:
    return int.from_bytes(data[at:at + 4], "big")


def _inside(data: bytes, start: int, end: int) -> dict[bytes, list[tuple[int, int]]]:
    """Where the boxes between two places begin and end, by their kind."""
    found: dict[bytes, list[tuple[int, int]]] = {}
    while start < end:
        size = _number(data, start)
        found.setdefault(data[start + 4:start + 8], []).append((start, start + size))
        start += size
    return found


def cut(film: bytes, *shown: tuple[float, float]) -> bytes:
    """The film cut without encoding anything again: each of its tracks shows only these pieces,
    each from a second on and so many seconds long, and all of it is still there."""
    top = _inside(film, 0, len(film))
    [(start, end)] = top[b"moov"]
    movie = _inside(film, start + 8, end)
    scale = _number(film, movie[b"mvhd"][0][0] + 20)
    index = film[slice(*movie[b"mvhd"][0])]
    for first, last in movie[b"trak"]:
        track = _inside(film, first + 8, last)
        media = _inside(film, track[b"mdia"][0][0] + 8, track[b"mdia"][0][1])
        rate, begins = _number(film, media[b"mdhd"][0][0] + 20), 0
        if b"edts" in track:  # Behind the first pictures' delay, or the sound's first packet.
            begins = _number(film, track[b"edts"][0][0] + 28)
        rows = b"".join(
            int(length * scale).to_bytes(4, "big") + int(begins + at * rate).to_bytes(4, "big")
            + b"\0\1\0\0" for at, length in shown)
        edits = _box(b"edts", _box(b"elst", bytes(4) + len(shown).to_bytes(4, "big") + rows))
        index += _box(b"trak", film[slice(*track[b"tkhd"][0])] + edits
                      + film[slice(*track[b"mdia"][0])])
    pieces = film[slice(*movie[b"mvex"][0])] if b"mvex" in movie else b""
    assert b"moof" in top or top[b"mdat"][0][0] < start, "or its samples would be lost"
    return film[:start] + _box(b"moov", index + pieces) + film[end:]


def iphone(folder: Path, codec: str = "hevc", *, sound: bool = True) -> bytes:
    """A MOV that lies on its side, with a place, a maker, a model and a day, a track of metadata
    over time, words, chapters, a clock and a second track of sound."""
    (folder / "gps.bin").write_bytes(_NOTE * 8)
    (folder / "words.srt").write_text(
        f"1\n00:00:00,000 --> 00:00:01,000\n{_NOTE.decode()}\n")
    (folder / "chapters.txt").write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Invented Chapter\n")
    out, heard = folder / "iphone.mov", 1 if sound else 0
    ffmpeg("-display_rotation", "-90", "-i", _stream(folder, codec),
           *(("-f", "lavfi", "-i", "sine=d=2") if sound else ()),
           "-f", "data", "-i", folder / "gps.bin", "-i", folder / "words.srt",
           "-f", "ffmetadata", "-i", folder / "chapters.txt",
           "-map", "0:v", *(("-map", "1:a", "-map", "1:a") if sound else ()),
           "-map", f"{heard + 1}:d", "-map", f"{heard + 2}:s", "-map_chapters", heard + 3,
           "-c", "copy", *_TIMED, "-c:a", "aac", "-flags:a", "+bitexact", "-c:s", "mov_text",
           *(("-tag:v", "hvc1") if codec == "hevc" else ()), "-tag:d", "gpmd",
           "-timecode", "01:02:03:04", "-metadata", f"com.apple.quicktime.location.ISO6709={PLACE}",
           "-metadata", "com.apple.quicktime.make=InventedMake",
           "-metadata", "com.apple.quicktime.model=InventedPhone 99",
           "-metadata", "com.apple.quicktime.creationdate=2031-02-03T04:05:06+0800",
           "-metadata", "creation_time=2031-02-02T20:05:06Z",
           "-metadata:s:v", "handler_name=InventedHandler",
           "-metadata:s:v", "encoder=InventedEncoder", "-movflags", "use_metadata_tags", out)
    film = out.read_bytes().replace(b"gpmd", b"mebx")  # As a phone calls such a track.
    return _noted_setup(film) if codec == "hevc" else film


def android(folder: Path, codec: str = "h264", *, sound: bool = True) -> bytes:
    """An MP4 that lies on its side, with a place, a maker, a model and a day."""
    out = folder / "android.mp4"
    ffmpeg("-display_rotation", "-90", "-i", _stream(folder, codec),
           *(("-f", "lavfi", "-i", "sine=d=2") if sound else ()), "-c", "copy", *_TIMED,
           "-c:a", "aac", "-flags:a", "+bitexact", *(("-tag:v", "hvc1") if codec == "hevc" else ()),
           "-metadata:s:v", "handler_name=InventedHandler",
           "-metadata", "creation_time=2031-02-02T20:05:06Z", "-movflags", "use_metadata_tags",
           "-metadata", f"location={PLACE}", "-metadata", "com.android.version=99",
           "-metadata", "com.android.manufacturer=InventedMake",
           "-metadata", "com.android.model=InventedPhone 99", out)
    # A phone's own box for its place, which the tool writes no more, at the end of the index.
    text = PLACE.encode()
    place = _box(b"udta", _box(b"\xa9xyz", len(text).to_bytes(2, "big") + b"\x15\xc7" + text))
    data = bytearray(out.read_bytes() + place)
    at = data.rindex(b"moov") - 4
    data[at:at + 4] = (len(data) - at).to_bytes(4, "big")
    return bytes(data)


def frames(film: bytes, folder: Path) -> str:
    """The digest of every picture and sound of a film, as they are seen and heard."""
    (folder / "seen").write_bytes(film)
    said = []
    for track in ("0:V:0", "0:a:0?"):
        ffmpeg("-i", folder / "seen", "-map", track, "-f", "md5", folder / "digest")
        said.append((folder / "digest").read_text())
    return "".join(said)
