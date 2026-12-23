"""Read use cases for `files/attachments`: the files people sent in the rooms a person may view
now and in their own direct rooms, one of them, and its bytes. What they may not see answers like
what does not exist. Nothing here logs a hash, a name or a room."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from nora.agent.egress import mask_coordinates, scan_identifiers
from nora.domain.api import NamedRoom, Page, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.computer_exports import file_names
from nora.domain.managed import CheckResult
from nora.media.domain.attachments import (
    TRACK_BYTES,
    AttachmentStore,
    FilePlace,
    FileScope,
    Room,
    SentFile,
    decode_blob,
    decode_file,
    holds_tracks,
    served_type,
    tracks_in,
)

log = logging.getLogger("nora.media.attachments")

T = TypeVar("T")

_FILES_SOURCE = "files.attachments"
_BLOBS_SOURCE = "files.attachment_blobs"
_ORDER = "sent_at desc,id"
#: The most of a file's name that is shown.
_NAME_CHARS = 200
_AS_SPACES = str.maketrans("_/\\", "   ")
#: RFC 6838, 4.2: a registered name, and no parameter.
_MIME = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}")


class Named(Protocol):
    """Somebody who may be named now."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str | None: ...


class ViewerRooms(Protocol):
    """One viewer's access, as one question answers it."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def direct_units(self) -> frozenset[str]: ...

    @property
    def room_units(self) -> Mapping[tuple[str, str], str]: ...


@dataclass(frozen=True)
class Authority:
    """Who may see what, asked anew at every call. `ids` is every id of a person, None when unknown;
    `people` those who may be named; `line_keys` the file keys of the direct lines somebody is
    shown, by row; `primary_room` and `room_label` what a room is listed under."""

    rooms: Callable[[str], Awaitable[ViewerRooms | CheckResult]]
    ids: Callable[[str], Awaitable[Collection[str] | None]]
    people: Callable[[Collection[str]], Awaitable[Mapping[str, Named]]]
    line_keys: Callable[[str, Collection[int]], Awaitable[Mapping[int, tuple[str, ...]]]]
    primary_room: Callable[[str, str], str]
    room_label: Callable[[str, str], str]


@dataclass(frozen=True)
class ShownFile:
    """One file with what this viewer may be told of it, and the `key` its bytes are read under;
    `room` is None for a direct room's."""

    file: SentFile
    key: str
    name: str | None
    media_type: str
    sender: Named | None
    room: NamedRoom | None


@dataclass(frozen=True)
class OpenedFile:
    """Checked bytes, the type their own beginning proves, and the names they are saved under: a
    plain one, and the file's own in its own script."""

    media_type: str
    blob: CheckedBlob
    filename: str
    name: str


class _NotVisible(Exception):  # noqa: N818 — an answer ("nothing found"), not an error
    """The viewer may not see it, or it does not exist: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access or the bytes could not be read, or access changed meanwhile."""


async def _tracks(blob: CheckedBlob) -> set[bytes]:
    """The kinds of track anywhere in a file, which may name them at its end."""
    found: set[bytes] = set()
    before = b""
    async with aclosing(blob.pieces(0, blob.size)) as pieces:
        async for piece in pieces:
            found |= tracks_in(before + piece)
            before = piece[-TRACK_BYTES:]
    return found


def _now_utc() -> datetime:
    return datetime.now(UTC)


class AttachmentReads:
    def __init__(
        self, *, store: AttachmentStore, authority: Authority,
        screen: Callable[[str], str | None], blobs: CheckedBlobs | None = None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._store = store
        self._authority = authority
        self._screen = screen
        self._blobs = blobs
        self._clock = clock

    async def _answer(self, source: str, work: Callable[[], Awaitable[tuple[T, bool]]]) -> Read[T]:
        """Run one read: its payload, and whether nothing is missing from it."""
        at, scope = self._clock(), Scope(kind=ScopeKind.SELF)
        try:
            payload, complete = await work()
        except _NotVisible:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=at,
                        source=source, scope=scope)
        except Exception as exc:  # noqa: BLE001 — fail closed; the message may name what was read
            log.error("%s read failed: error=%s", source, type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=at,
                        source=source, scope=scope, failed_sources=(source,), complete=False)
        return Read(outcome=ReadOutcome.OK, payload=payload, observed_at=at, source=source,
                    scope=scope, complete=complete)

    async def _access(self, viewer: str) -> tuple[FileScope, frozenset[str]]:
        """What the viewer may see now, and the units they read."""
        found = await self._authority.rooms(viewer)
        ids = await self._authority.ids(viewer)
        if isinstance(found, CheckResult) or ids is None:
            raise _Unsettled
        return FileScope(
            rooms=frozenset(Room(*room, unit) for room, unit in found.room_units.items()
                            if unit in found.units),
            direct_units=found.direct_units & found.units, owners=frozenset({viewer, *ids}),
        ), found.units

    async def _twice(
        self, viewer: str, load: Callable[[FileScope, frozenset[str]], Awaitable[T]],
    ) -> T:
        """`load`, asking for access before it and again after: a change makes it unavailable."""
        before = await self._access(viewer)
        loaded = await load(*before)
        if await self._access(viewer) != before:
            raise _Unsettled
        return loaded

    def _within(self, scope: FileScope, unit: str, room: str | None) -> FileScope:
        """The part of `scope` in one unit, and in one room when it is named."""
        rooms = frozenset(r for r in scope.rooms if r.unit == unit)
        if room is None:
            return FileScope(rooms, scope.direct_units & {unit}, scope.owners)
        chosen = frozenset(r for r in rooms if self._named(r).id == room)
        if not chosen:
            raise _NotVisible
        return FileScope(chosen, frozenset(), scope.owners)

    def _named(self, room: Room) -> NamedRoom:
        return NamedRoom.of((room.platform, room.conversation_id), self._authority.room_label,
                            self._authority.primary_room)

    async def _shown(self, viewer: str, files: Collection[SentFile]) -> tuple[ShownFile, ...]:
        """Those of `files` the viewer is shown: of a direct room, what its line shows them."""
        direct = {file.row for file in files if file.room is None}
        lines = await self._authority.line_keys(viewer, direct) if direct else {}
        keys = {file.key: file.key.blob(file.sha256) if file.room is not None else next(
            iter(lines.get(file.row, ())[file.key.position - 1:]), None) for file in files}
        senders = {file.sender for file in files if file.sender}
        people = await self._authority.people(sorted(senders)) if senders else {}
        return tuple(ShownFile(
            file, key, self._name(file.name), self._type(file.media_type),
            people.get(file.sender or ""),
            None if file.room is None else self._named(file.room),
        ) for file in files if (key := keys[file.key]) is not None)

    def _refused(self, text: str) -> bool:
        """Whether `text` holds what is never shown, also when `_` or `/` stands for a space."""
        # Whatever the content checks say: a number of somebody else's is never shown whole.
        return any(scan_identifiers(as_read) or self._screen(as_read)
                   for as_read in (text, text.translate(_AS_SPACES)))

    def _name(self, raw: str | None) -> str | None:
        """The sender's name as plain text; None when any part of it holds a number or a key."""
        whole = "".join(c for c in raw or "" if c.isprintable())
        last = whole.replace("\\", "/").rsplit("/", 1)[-1].strip()[:_NAME_CHARS]
        masked = mask_coordinates(last)
        if not masked or self._refused(raw or "") or self._refused(whole) or self._refused(masked):
            return None
        return masked

    def _type(self, declared: str) -> str:
        """What the sender's app called the file when that is a plain type; else empty."""
        essence = declared.split(";", 1)[0].strip().lower()
        return essence if _MIME.fullmatch(essence) and not self._refused(essence) else ""

    async def list_files(
        self, viewer: str, *, unit: str, limit: int, room: str | None = None,
        cursor: str | None = None,
    ) -> Read[Page[ShownFile]]:
        """The files of one unit, newest first, or of one room in it."""
        after = FilePlace.parse(cursor, unit) if cursor is not None else None

        async def _load(scope: FileScope, units: frozenset[str]) -> tuple[Page[ShownFile], bool]:
            if unit not in units:
                raise _NotVisible
            page = await self._store.page(
                self._within(scope, unit, room), after=after, limit=limit)
            items = await self._shown(viewer, page.files)
            complete = page.complete and len(items) == len(page.files)
            return Page(
                items=items, order=_ORDER, complete=complete,
                next_cursor=page.after.encode() if page.after is not None else None,
            ), complete

        return await self._answer(_FILES_SOURCE, lambda: self._twice(viewer, _load))

    async def get_file(self, viewer: str, ref: str) -> Read[ShownFile]:
        key = decode_file(ref)

        async def _load(scope: FileScope, _units: frozenset[str]) -> tuple[ShownFile, bool]:
            found = await self._store.file(scope, key) if key is not None else None
            shown = await self._shown(viewer, (found,)) if found is not None else ()
            if not shown:
                raise _NotVisible
            return shown[0], True

        return await self._answer(_FILES_SOURCE, lambda: self._twice(viewer, _load))

    async def get_blob(self, viewer: str, token: str) -> Read[OpenedFile]:
        """The bytes of one file of a group room. Whether it may still be read is asked again after
        the whole file was checked, which can take a while."""
        named = decode_blob(token)

        async def _load(scope: FileScope, _units: frozenset[str]) -> tuple[OpenedFile, bool]:
            if self._blobs is None:
                raise _Unsettled
            found = await self._store.file(scope, named[0]) if named is not None else None
            if (found is None or named is None or found.sha256 != named[1]
                    or found.room is None):  # A direct room's is opened by its line alone.
                raise _NotVisible
            blob = await self._blobs.open(key=found.sha256)
            if blob is None or await self._store.file(scope, found.key) != found:
                raise _NotVisible
            if blob.sha256 != found.sha256:
                raise _Unsettled
            media_type = served_type(
                blob.head, await _tracks(blob) if holds_tracks(blob.head) else ())
            if media_type is None:
                raise _NotVisible
            name = self._name(found.name) or ""
            return OpenedFile(media_type, blob, *file_names(name, name)), True

        return await self._answer(_BLOBS_SOURCE, lambda: self._twice(viewer, _load))
