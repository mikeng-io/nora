"""The files people sent in rooms, one row for each file of a message, as whoever may view the
room sees them, and the keys they are asked for by. Pictures and videos are not among them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.computer_exports import OPAQUE, sniff_export_head

_MAX_INT = 2**62
_SHA256_CHARS = 64
_HEX = frozenset("0123456789abcdef")

#: Endings that name a picture or a video, whatever type its sender's app gave it.
PICTURE_ENDINGS = (
    "jpg", "jpeg", "jpe", "jfif", "png", "gif", "webp", "heic", "heif", "avif", "tif", "tiff",
    "bmp", "dng", "cr2", "cr3", "nef", "arw", "raf", "orf", "rw2",
    "mp4", "m4v", "mov", "qt", "avi", "mkv", "webm", "3gp", "3g2", "mts", "m2ts", "mpg", "mpeg",
)
#: Beginnings of pictures and videos that `sniff_export_head` does not tell.
_PICTURE_HEADS = (b"II*\x00", b"MM\x00*", b"BM")
_FILM_BOXES = (b"moov", b"mdat", b"wide", b"free", b"skip")
#: Brands of a still picture in the container that sound and film use too.
_STILL_BRANDS = (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif", b"avis")

#: What the bytes are sent as: a type their own beginning proves, else no type at all. Nothing a
#: browser would run is here, so a page or an SVG only ever leaves as a download without a type.
SERVED_TYPES = (
    OPAQUE, "application/pdf", "application/zip", "application/gzip",
    "application/x-7z-compressed", "audio/mp4", "audio/mpeg", "audio/wav", "audio/ogg",
    "audio/flac",
)


def served_type(head: bytes, declared: str) -> str | None:
    """What a file that begins with `head` is sent as; None for a picture or a video, which
    may hold where it was taken."""
    container = head[4:8] == b"ftyp"
    if container and declared.startswith("audio/") and head[8:12] not in _STILL_BRANDS:
        # Many recorders write sound under a brand that film has too.
        return "audio/mp4" if sniff_export_head(head) == "audio/mp4" else OPAQUE
    found = sniff_export_head(head)
    if (found.startswith(("image/", "video/")) or head.startswith(_PICTURE_HEADS)
            or head[4:8] in _FILM_BOXES or (head[:4] == b"RIFF" and head[8:12] == b"AVI ")):
        return None
    return found if found in SERVED_TYPES else OPAQUE


def _whole(value: object, least: int) -> int:
    if type(value) is not int or not least <= value <= _MAX_INT:
        raise InvalidCursorError("invalid attachment key")
    return value


@dataclass(frozen=True, slots=True)
class FileKey:
    """One file of one message: the message's own id, and its place among what it carried."""

    message: int
    position: int

    def encode(self) -> str:
        return encode_cursor({"v": 1, "a": self.message, "n": self.position})

    def blob(self, sha256: str) -> str:
        """The opaque key of its bytes. It grants nothing."""
        return encode_cursor({"v": 1, "a": self.message, "n": self.position, "h": sha256})


def _key(data: Mapping[str, object], fields: set[str]) -> FileKey:
    if set(data) != fields or type(data["v"]) is not int or data["v"] != 1:
        raise InvalidCursorError("invalid attachment key")
    return FileKey(_whole(data["a"], 1), _whole(data["n"], 1))


def decode_file(token: str) -> FileKey | None:
    """The file an id names, or None when it is not one."""
    try:
        return _key(decode_cursor(token), {"v", "a", "n"})
    except InvalidCursorError:
        return None


def decode_blob(token: str) -> tuple[FileKey, str] | None:
    """The file and the content hash a blob key names, or None when it is not such a key."""
    try:
        data = decode_cursor(token)
        key, sha256 = _key(data, {"v", "a", "n", "h"}), data["h"]
    except InvalidCursorError:
        return None
    if not isinstance(sha256, str) or len(sha256) != _SHA256_CHARS or not set(sha256) <= _HEX:
        return None
    return key, sha256


@dataclass(frozen=True, slots=True)
class FilePlace:
    """The last row of a page, in `sent_at desc, id`, within one unit's walk."""

    unit: str
    sent_ms: int
    key: FileKey

    def encode(self) -> str:
        return encode_cursor({"v": 1, "u": self.unit, "t": self.sent_ms,
                              "a": self.key.message, "n": self.key.position})

    @classmethod
    def parse(cls, token: str, unit: str) -> FilePlace:
        data = decode_cursor(token)
        key = _key(data, {"v", "u", "t", "a", "n"})
        if data["u"] != unit:
            raise InvalidCursorError("invalid attachment cursor")
        return cls(unit, _whole(data["t"], -_MAX_INT), key)


@dataclass(frozen=True, slots=True)
class Room:
    """A group room by its full address, and the unit it is in."""

    platform: str
    conversation_id: str
    unit: str


@dataclass(frozen=True, slots=True)
class FileScope:
    """What one person may see now: the files of `rooms`, and in each of `direct_units` those of
    the direct lines that one of `owners`, every id of theirs, held when they were written."""

    rooms: frozenset[Room]
    direct_units: frozenset[str]
    owners: frozenset[str]


@dataclass(frozen=True, slots=True)
class SentFile:
    """One held file as its message recorded it. `room` is None for one from a direct room, and
    `portal` then says whether that was Nora's own surface. `name` is the sender's own text."""

    key: FileKey
    unit: str
    sent_ms: int
    sender: str | None
    room: Room | None
    portal: bool
    sha256: str
    media_type: str
    size: int
    name: str | None

    @property
    def sent_at(self) -> datetime:
        return datetime.fromtimestamp(self.sent_ms / 1000, tz=UTC)


class AttachmentStore(Protocol):
    """The files in the message record that `scope` admits; every read names one."""

    async def page(
        self, scope: FileScope, *, after: FilePlace | None, limit: int,
    ) -> tuple[tuple[SentFile, ...], bool]:
        """At most `limit` files after `after`, newest first, and whether nothing is missing: a
        file the person sent in a direct room that nobody recorded as theirs is."""
        ...

    async def file(self, scope: FileScope, key: FileKey) -> SentFile | None: ...
