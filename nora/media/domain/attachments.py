"""The files people sent in rooms, one row for each file of a message, as whoever may view the
room sees them, and the keys they are asked for by. Pictures and videos are not among them."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.clearance import Clearance
from nora.domain.computer_exports import OPAQUE, sniff_export_head
from nora.domain.lineage import split_room

_MAX_PLACE = 2**31 - 1
_MAX_MS = 2**63 - 1  # Whatever a stored clock may say, so that no page is the last by accident.
_DIGEST = re.compile(r"[0-9a-f]{64}")

#: Beginnings of pictures and videos that `sniff_export_head` does not tell.
_PICTURE_HEADS = (
    b"II*\x00", b"MM\x00*", b"BM", b"8BPS", b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n",
)
_FILM_BOXES = (b"moov", b"mdat", b"wide", b"free", b"skip")
#: Brands of a still picture in the container that sound and film use too.
_STILL_BRANDS = (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif", b"avis")
#: What a film in an Ogg container says in its first page.
_OGG_FILMS = (b"theora", b"OVP80")
#: The kind of each track in the container, as ISO 14496-12 writes it.
_TRACK = re.compile(rb"hdlr.{8}(soun|vide|pict|auxv)", re.DOTALL)
#: The most of one track's mark that two pieces of a file can part.
TRACK_BYTES = 16

#: What the bytes are sent as: a type they prove themselves, else no type at all. Nothing a
#: browser would run is here, so a page or an SVG only ever leaves as a download without a type.
SERVED_TYPES = (
    OPAQUE, "application/pdf", "application/zip", "application/gzip",
    "application/x-7z-compressed", "audio/mp4", "audio/mpeg", "audio/wav", "audio/ogg",
    "audio/flac",
)


def holds_tracks(head: bytes) -> bool:
    """Whether only its tracks tell what a file is: recorders write sound under film's brands."""
    return head[4:8] == b"ftyp" and head[8:12] not in _STILL_BRANDS


def tracks_in(piece: bytes) -> set[bytes]:
    return set(_TRACK.findall(piece))


def served_type(head: bytes, tracks: Collection[bytes] = ()) -> str | None:
    """What a file that begins with `head` is sent as, whatever its sender called it; None for a
    picture or a video, which may hold where it was taken."""
    if holds_tracks(head):
        return "audio/mp4" if set(tracks) == {b"soun"} else None
    found = sniff_export_head(head)
    if (found.startswith(("image/", "video/")) or head.startswith(_PICTURE_HEADS)
            or head[4:8] in _FILM_BOXES or (head[:4] == b"RIFF" and head[8:12] == b"AVI ")
            or (found == "audio/ogg" and any(film in head for film in _OGG_FILMS))):
        return None
    return found if found in SERVED_TYPES else OPAQUE


def _whole(value: object, least: int, most: int) -> int:
    if type(value) is not int or not least <= value <= most:
        raise InvalidCursorError("invalid attachment key")
    return value


def _digest(value: object) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise InvalidCursorError("invalid attachment key")
    return value


@dataclass(frozen=True, slots=True)
class FileKey:
    """One file of one message: the digest the message is registered under, never its row number,
    and the file's place among what it carried."""

    message: str
    position: int

    def encode(self) -> str:
        return encode_cursor({"v": 1, "a": self.message, "n": self.position})

    def blob(self, sha256: str) -> str:
        """The opaque key of its bytes. It grants nothing."""
        return encode_cursor({"v": 1, "a": self.message, "n": self.position, "h": sha256})


def _key(data: Mapping[str, object], fields: set[str]) -> FileKey:
    if set(data) != fields or type(data["v"]) is not int or data["v"] != 1:
        raise InvalidCursorError("invalid attachment key")
    return FileKey(_digest(data["a"]), _whole(data["n"], 1, _MAX_PLACE))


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
        return _key(data, {"v", "a", "n", "h"}), _digest(data["h"])
    except InvalidCursorError:
        return None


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
        return cls(unit, _whole(data["t"], -_MAX_MS, _MAX_MS), key)


@dataclass(frozen=True, slots=True)
class Room:
    """A group room by its full address, and the unit it is in."""

    platform: str
    conversation_id: str
    unit: str


class ReadersUnreadError(LookupError):
    """Nobody could tell whether somebody may know what was found."""


@dataclass(frozen=True, slots=True)
class FileScope:
    """What one person may see now: in each unit, what their clearance opens there. `only` narrows
    it to one group room, by each of its addresses."""

    clearances: Mapping[str, Clearance]
    only: frozenset[Room] | None = None

    def groups(self) -> frozenset[Room]:
        """Every address of the group rooms whose files may be searched."""
        rooms = self._rooms(lambda clearance: clearance.rooms - clearance.here)
        return rooms if self.only is None else rooms & self.only

    def chats(self) -> frozenset[Room]:
        """Every address of their own private chats, none of which is in one group room."""
        return frozenset() if self.only is not None else self._rooms(
            lambda clearance: clearance.here)

    def _rooms(self, references: Callable[[Clearance], frozenset[str]]) -> frozenset[Room]:
        return frozenset(
            Room(platform, address, unit) for unit, clearance in self.clearances.items()
            for platform, address in map(split_room, references(clearance))
            if platform is not None)

    @property
    def closed(self) -> frozenset[str]:
        """Messages that are closed to them, by graph id."""
        return frozenset[str]().union(*(
            clearance.before.records for clearance in self.clearances.values()))

    def permits(self, unit: str, lineage: object, *, origin: str | None, record: str) -> bool:
        """Whether they may know one message that was found, as it is stored. Raises where nobody
        could tell."""
        clearance = self.clearances.get(unit)
        if clearance is None:
            return False
        about: dict[str, Any] = {"origin": origin, "source": "messages", "record": record}
        if clearance.permits(lineage, **about):
            return True
        if clearance.unsure(lineage, **about):
            raise ReadersUnreadError
        return False


@dataclass(frozen=True, slots=True)
class SentFile:
    """One held file as its message recorded it. `row` is the message's own number, for reads
    inside; `room` is None for one from a direct room. `name` is the sender's own text."""

    key: FileKey
    row: int
    sent_at: datetime
    sender: str | None
    room: Room | None
    sha256: str
    media_type: str
    size: int
    name: str | None


@dataclass(frozen=True, slots=True)
class FilePage:
    """`files`, newest first; where the next page starts, or None at the end; and whether nothing
    is missing that no page will bring."""

    files: tuple[SentFile, ...]
    after: FilePlace | None = None
    complete: bool = True


class AttachmentStore(Protocol):
    """The files in the message record that `scope` admits, but for those their sender meant to
    vanish or took off again; every read names one."""

    async def page(self, scope: FileScope, *, after: FilePlace | None, limit: int) -> FilePage:
        """The files among the next `limit` rows after `after`. Not `complete` when one of those
        rows could not be read or settled."""
        ...

    async def file(self, scope: FileScope, key: FileKey) -> SentFile | None: ...
