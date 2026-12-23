"""A file somebody sends in through the public door: what it is, told from its bytes, and the
record that says whose it is until a message takes it."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from io import BytesIO
from typing import Protocol
from uuid import UUID

from PIL import Image

from nora.domain.computer_exports import INLINE_TYPES, OPAQUE, sniff_export_type
from nora.domain.media import MediaBlob, SentFile

#: ISO base media brands of still pictures; the shared sniffer takes any other brand for a video.
_AVIF = frozenset({b"avif", b"avis"})
_HEIF = frozenset({b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"hevm", b"hevs", b"heif",
                   b"mif1", b"mif2", b"msf1", b"miaf", b"MiHB", b"MiHE", b"MiHA", b"crx "})
#: How other photos begin: TIFF and the raw formats built on it, and what cameras and editors write.
_PHOTOS = (*((magic, "image/tiff") for magic in (
    b"II*\0", b"MM\0*", b"II+\0", b"MM\0+", b"IIRO", b"IIRS", b"MMOR", b"IIU\0")),
    (b"FUJIFILMCCD-RAW", "image/x-raw"), (b"8BPS", "image/vnd.adobe.photoshop"),
    (b"\0\0\0\x0cJXL ", "image/jxl"), (b"\0\0\0\x0cjP  ", "image/jp2"))
#: What ends the header of a WebM: the first of its clusters, which hold the sound itself.
_CLUSTER = b"\x1f\x43\xb6\x75"
#: The EXIF orientations that lay a picture on its side.
_ON_ITS_SIDE = range(5, 9)
_ORIENTATION = 0x0112


def _fragment(first: bytes) -> bytes:
    """The beginning of a longer text, cut where no character is broken."""
    return first[:first.rfind(b"\n") + 1] or first


def _sound_alone(first: bytes, media_type: str) -> bool:
    """Whether a container says it holds sound alone, as a recorded voice note does."""
    if media_type == "video/webm":
        header = first.partition(_CLUSTER)[0]
        return b"A_" in header and b"V_" not in header
    at = first.find(b"moov")
    ends = at - 4 + int.from_bytes(first[at - 4:at], "big") if at >= 4 else 0
    # Only a track list that was read whole can say there is no picture in it.
    whole = first[at:ends] if at >= 4 and ends <= len(first) else b""
    return b"soun" in whole and b"vide" not in whole


def _photo(first: bytes) -> str | None:
    """The type of a photo the shared sniffer does not know, by how it begins."""
    if first[4:8] == b"ftyp":
        ends = min(int.from_bytes(first[:4], "big"), 256)
        brands = {first[8:12], *(first[at:at + 4] for at in range(16, ends, 4))}
        return "image/avif" if brands & _AVIF else "image/heic" if brands & _HEIF else None
    return next((told for magic, told in _PHOTOS if first.startswith(magic)), None)


def media_type_of(first: bytes, *, size: int) -> str:
    """The type of a file of `size` bytes that begins with `first`, from its bytes alone. What a
    browser would run, a page or an SVG, is a file and nothing more."""
    if photo := _photo(first):
        return photo
    told = sniff_export_type(first if size <= len(first) else _fragment(first), "")
    if told in ("video/webm", "video/mp4") and _sound_alone(first, told):
        return told.replace("video/", "audio/")
    return OPAQUE if told is None or told == "image/svg+xml" else told


def measures_of(first: bytes, media_type: str) -> tuple[int, int] | None:
    """The width and height a picture is seen at, from its header; None when that does not say.
    Nothing of the picture itself is decoded."""
    if media_type == "image/webp":
        return _webp(first)
    if media_type not in INLINE_TYPES:
        return None
    with suppress(Exception), Image.open(BytesIO(first), formats=("PNG", "JPEG", "GIF")) as image:
        width, height = image.size
        return (height, width) if image.getexif().get(_ORIENTATION) in _ON_ITS_SIDE else (
            width, height)
    return None


def _webp(first: bytes) -> tuple[int, int] | None:
    # By hand: the library reads a WebP whole, and makes room for its canvas, just to open it.
    form = first[12:16]
    if len(first) < 30:
        return None
    if form == b"VP8X":
        return (1 + int.from_bytes(first[24:27], "little"),
                1 + int.from_bytes(first[27:30], "little"))
    if form == b"VP8L":
        packed = int.from_bytes(first[21:25], "little")
        return 1 + (packed & 0x3FFF), 1 + (packed >> 14 & 0x3FFF)
    if form == b"VP8 ":
        return (int.from_bytes(first[26:28], "little") & 0x3FFF,
                int.from_bytes(first[28:30], "little") & 0x3FFF)
    return None


class UploadRecord(Protocol):
    """Whose uploads there are. Bytes are written only under a key that is recorded first, so
    nothing is ever held that no record names."""

    async def begin(self, person_id: str, key: UUID, sha256: str) -> MediaBlob | None:
        """Record that this file is coming; the file itself when it already came. Raises
        `BlobKeyTakenError` when the person's key names another file."""
        ...

    async def finish(self, person_id: str, key: UUID, file: SentFile) -> None:
        """Record what is held of the file, so that a message may take it."""
        ...

    async def find(self, owners: frozenset[str], keys: frozenset[UUID]) -> Mapping[UUID, SentFile]:
        """The held files among `keys` that one of `owners` uploaded and none has taken yet."""
        ...


class LapsedUploads(Protocol):
    """The uploads no message took in time, for the cleaning of them."""

    async def lapsed(self, limit: int) -> tuple[str, ...]:
        """The digests of up to `limit` files that waited too long."""
        ...

    async def held_elsewhere(self, sha256: str) -> bool:
        """Whether anything but a lapsed upload still names these bytes."""
        ...

    async def forget(self, sha256: str) -> None:
        """Drop the lapsed records of this file, and no newer one."""
        ...
