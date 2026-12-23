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
from nora.domain.media import MediaBlob

#: ISO base media brands of still pictures; the shared sniffer takes any other brand for a video.
_STILLS = {b"heic": "image/heic", b"heix": "image/heic", b"mif1": "image/heic",
           b"heif": "image/heic", b"avif": "image/avif", b"avis": "image/avif"}
#: The EXIF orientations that lay a picture on its side.
_ON_ITS_SIDE = range(5, 9)
_ORIENTATION = 0x0112


def _fragment(first: bytes) -> bytes:
    """The beginning of a longer text, cut where no character is broken."""
    return first[:first.rfind(b"\n") + 1] or first


def _sound_alone(first: bytes, media_type: str) -> bool:
    """Whether a container that may hold a picture track says it holds sound and nothing else,
    as a browser's recorder writes a voice note."""
    if media_type == "video/webm":
        return b"A_" in first and b"V_" not in first
    at = first.find(b"moov")
    ends = at - 4 + int.from_bytes(first[at - 4:at], "big") if at >= 4 else 0
    # Only a track list that was read whole can say there is no picture in it.
    whole = first[at:ends] if at >= 4 and ends <= len(first) else b""
    return b"soun" in whole and b"vide" not in whole


def media_type_of(first: bytes, *, size: int) -> str:
    """The type of a file of `size` bytes that begins with `first`, from its bytes alone. What a
    browser would run, a page or an SVG, is a file and nothing more."""
    if first[4:8] == b"ftyp" and first[8:12] in _STILLS:
        return _STILLS[first[8:12]]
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

    async def finish(self, person_id: str, key: UUID, blob: MediaBlob) -> None:
        """Record that the file is held, so that a message may take it."""
        ...

    async def find(self, owners: frozenset[str], keys: frozenset[UUID]) -> Mapping[UUID, MediaBlob]:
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
