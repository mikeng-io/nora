"""The pictures and videos people sent in rooms, as the gallery shows them beside a unit's posts:
one row for each, under the key of the file it is, and one order over both."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Generic, Protocol, TypeVar
from uuid import UUID

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.media.domain.attachments import FileKey, FilePlace, FileScope, SentFile, decode_file
from nora.media.domain.gallery import GalleryPlace, MediumKey, Size, SmallCopy

T = TypeVar("T")

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: Before every file and after every post that were shared at one moment.
_FIRST_FILE = FileKey("", 0)
_LAST_POST = MediumKey(UUID(int=2**128 - 1), 2**31 - 1)

#: What a picture's bytes hold where its camera or an editor wrote notes, which may say where it
#: was taken. A small part of the clean ones hold one by chance, and are then not sent whole.
_NOTES = {
    "image/jpeg": re.compile(rb"Exif\x00\x00|http://ns\.adobe\.com/|Photoshop 3\.0"),
    "image/png": re.compile(rb"eXIf|XML:com\.adobe\.xmp|Raw profile type"),
    "image/webp": re.compile(rb"EXIF|XMP "),
    "image/gif": re.compile(rb"XMP DataXMP"),
}
#: The most of one mark that two pieces of a file can part.
NOTE_BYTES = 32


def holds_notes(media_type: str, piece: bytes) -> bool:
    """Whether a piece of a picture holds the beginning of such notes; any other type always may."""
    notes = _NOTES.get(media_type)
    return notes is None or notes.search(piece) is not None


@dataclass(frozen=True, slots=True)
class RoomMedium:
    """A held picture or video of a message, with its `place` in the unit's walk, its small copy
    and what Nora says it shows."""

    file: SentFile
    place: FilePlace
    small: SmallCopy | None
    width: int | None
    height: int | None
    seconds: float | None
    reading: str | None = None

    @property
    def media_type(self) -> str:
        return self.file.media_type.split(";", 1)[0].strip().lower()

    @property
    def is_video(self) -> bool:
        return self.media_type.startswith("video/")


def blob_key(key: FileKey, size: Size) -> str:
    """The opaque key of its bytes, which names the file by its message and grants nothing."""
    return encode_cursor({"v": 1, "a": key.message, "n": key.position, "s": size})


def decode_blob(token: str) -> tuple[FileKey, Size] | None:
    """The file and size a blob key names, or None when it is not such a key."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    size = data.pop("s", None)
    key = decode_file(encode_cursor(data))
    if key is None or (size != "small" and size != "full"):
        return None
    return key, "small" if size == "small" else "full"


def _ms(at: datetime) -> int:
    return (at - _EPOCH) // timedelta(milliseconds=1)


def ms_from(at: datetime) -> int:
    """The first millisecond that is not before `at`."""
    return -((_EPOCH - at) // timedelta(milliseconds=1))


def _instant(ms: int) -> datetime:
    """The moment a message's clock names; the nearest there is for one that names none."""
    try:
        return _EPOCH + timedelta(milliseconds=ms)
    except OverflowError:
        return (datetime.max if ms > 0 else datetime.min).replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class WallPlace:
    """Where a page over posts and rooms ended, by the last row of either. What was posted and
    what was sent at one moment stand in that order."""

    last: GalleryPlace | FilePlace

    @classmethod
    def parse(cls, token: str, unit: str) -> WallPlace:
        posted = "m" in decode_cursor(token)
        return cls(GalleryPlace.parse(token, unit) if posted else FilePlace.parse(token, unit))

    @property
    def order(self) -> tuple[timedelta, int]:
        """How places compare, the newest first; those of one source at one moment are equal."""
        if isinstance(self.last, GalleryPlace):
            return _EPOCH - self.last.shared_at, 0
        return _EPOCH - _instant(self.last.sent_ms), 1

    @property
    def in_posts(self) -> GalleryPlace:
        """The place among the posts: those after it are the ones no page showed."""
        if isinstance(self.last, GalleryPlace):
            return self.last
        return GalleryPlace(self.last.unit, _instant(self.last.sent_ms), _LAST_POST)

    @property
    def in_rooms(self) -> FilePlace:
        if isinstance(self.last, FilePlace):
            return self.last
        return FilePlace(self.last.unit, _ms(self.last.shared_at), _FIRST_FILE)


@dataclass(frozen=True, slots=True)
class Looked(Generic[T]):
    """What one source has for a page, each row with its place, newest first; `through` is how far
    it looked, or None when there is no more; and whether nothing is missing."""

    rows: tuple[tuple[WallPlace, T], ...]
    through: WallPlace | None = None
    complete: bool = True


def one_page(parts: Sequence[Looked[T]], limit: int) -> tuple[tuple[T, ...], WallPlace | None]:
    """The first `limit` rows of all `parts` and where the next page starts. No row is given that
    another source, which has not looked so far yet, might still have one before."""
    end = min((part.through for part in parts if part.through is not None),
              key=lambda place: place.order, default=None)
    # Sorting keeps the order each source gave its rows of one moment in.
    rows = [row for row in sorted((row for part in parts for row in part.rows),
                                  key=lambda row: row[0].order)
            if end is None or row[0].order <= end.order]
    if len(rows) > limit:
        rows, end = rows[:limit], rows[limit - 1][0]
    return tuple(row for _, row in rows), end


@dataclass(frozen=True, slots=True)
class SentMediaPage:
    """As `FilePage`."""

    media: tuple[RoomMedium, ...]
    after: FilePlace | None = None
    complete: bool = True


class SentMediaStore(Protocol):
    """The pictures and videos in the message record that `scope` admits, as `AttachmentStore`
    has the files: none that its sender meant to vanish or took off again."""

    async def page(
        self, scope: FileScope, *, after: FilePlace | None, limit: int,
        since: datetime | None = None, until: datetime | None = None, texts: bool = False,
    ) -> SentMediaPage:
        """Those among the next `limit` rows after `after`; `texts` asks for the readings too."""
        ...

    async def medium(self, scope: FileScope, key: FileKey) -> RoomMedium | None:
        """One of them, with its reading."""
        ...
