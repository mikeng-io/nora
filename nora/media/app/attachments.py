"""Read use cases for `files/attachments`: the files people sent in the rooms a person may view
now and in their own direct rooms, one of them, and its bytes. What they may not see answers like
what does not exist. Nothing here logs a hash, a name or a room."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from nora.agent.egress import mask_coordinates, scan_identifiers
from nora.domain.api import Page, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.computer_exports import safe_file_name
from nora.domain.managed import CheckResult
from nora.media.domain.attachments import (
    AttachmentStore,
    FilePlace,
    FileScope,
    Room,
    SentFile,
    decode_blob,
    decode_file,
    served_type,
)

log = logging.getLogger("nora.media.attachments")

T = TypeVar("T")

_FILES_SOURCE = "files.attachments"
_BLOBS_SOURCE = "files.attachment_blobs"
_ORDER = "sent_at desc,id"
#: The most of a file's name that is shown.
_NAME_CHARS = 200


class Named(Protocol):
    """Somebody who may be named now."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...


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
    """Who may see what, asked anew at every call. `rooms` is one person's access, `ids` every id
    that is theirs (None when unknown), `people` those of some ids who may be named, `room_id`
    and `room_name` a room's opaque id and its label."""

    rooms: Callable[[str], Awaitable[ViewerRooms | CheckResult]]
    ids: Callable[[str], Awaitable[Collection[str] | None]]
    people: Callable[[Collection[str]], Awaitable[Mapping[str, Named]]]
    room_id: Callable[[str, str], str]
    room_name: Callable[[str, str], str]


@dataclass(frozen=True)
class ShownRoom:
    id: str
    name: str | None


@dataclass(frozen=True)
class ShownFile:
    """One file with what this viewer may be told of it; `room` is None for a direct room's."""

    file: SentFile
    name: str | None
    sender: Named | None
    room: ShownRoom | None


@dataclass(frozen=True)
class OpenedFile:
    """Checked bytes, the type their own beginning proves, and the names they are saved under: a
    plain one, and the file's own when that may be shown."""

    media_type: str
    blob: CheckedBlob
    filename: str
    name: str | None


class _NotVisible(Exception):  # noqa: N818 — an answer ("nothing found"), not an error
    """The viewer may not see it, or it does not exist: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access or the bytes could not be read, or access changed meanwhile."""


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
        """`load` under the viewer's access, which is asked again before it is released; one that
        changed meanwhile leaves the read unavailable."""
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
        chosen = frozenset(r for r in rooms if self._id_of(r) == room)
        if not chosen:
            raise _NotVisible
        return FileScope(chosen, frozenset(), scope.owners)

    def _id_of(self, room: Room) -> str:
        return self._authority.room_id(room.platform, room.conversation_id)

    async def _shown(self, files: Collection[SentFile]) -> tuple[ShownFile, ...]:
        senders = {file.sender for file in files if file.sender}
        people = await self._authority.people(sorted(senders)) if senders else {}
        return tuple(ShownFile(
            file, self._name(file.name), people.get(file.sender or ""),
            None if file.room is None else ShownRoom(
                self._id_of(file.room),
                self._authority.room_name(file.room.platform, file.room.conversation_id) or None),
        ) for file in files)

    def _name(self, raw: str | None) -> str | None:
        """The sender's name for the file as text that hides nothing, without a path; None when
        it holds a number or a key that nobody may be shown."""
        last = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
        plain = "".join(c for c in last if c.isprintable()).strip()[:_NAME_CHARS]
        masked = mask_coordinates(plain)
        # Whatever the content checks say: a number of somebody else's is never shown whole.
        if not masked or scan_identifiers(masked) or self._screen(masked):
            return None
        return masked

    async def list_files(
        self, viewer: str, *, unit: str, limit: int, room: str | None = None,
        cursor: str | None = None,
    ) -> Read[Page[ShownFile]]:
        """The files of one unit, newest first, or of one room in it."""
        after = FilePlace.parse(cursor, unit) if cursor is not None else None

        async def _load(scope: FileScope, units: frozenset[str]) -> tuple[Page[ShownFile], bool]:
            if unit not in units:
                raise _NotVisible
            rows, complete = await self._store.page(
                self._within(scope, unit, room), after=after, limit=limit + 1)
            page = rows[:limit]
            last = page[-1] if len(rows) > limit else None
            return Page(
                items=await self._shown(page), order=_ORDER, complete=complete,
                next_cursor=FilePlace(unit, last.sent_ms, last.key).encode() if last else None,
            ), complete

        return await self._answer(_FILES_SOURCE, lambda: self._twice(viewer, _load))

    async def get_file(self, viewer: str, ref: str) -> Read[ShownFile]:
        key = decode_file(ref)

        async def _load(scope: FileScope, _units: frozenset[str]) -> tuple[ShownFile, bool]:
            found = await self._store.file(scope, key) if key is not None else None
            if found is None:
                raise _NotVisible
            [shown] = await self._shown((found,))
            return shown, True

        return await self._answer(_FILES_SOURCE, lambda: self._twice(viewer, _load))

    async def get_blob(self, viewer: str, token: str) -> Read[OpenedFile]:
        """The bytes of one file. Whether it may still be read is asked again after the whole
        file was checked, which can take a while."""
        named = decode_blob(token)

        async def _load(scope: FileScope, _units: frozenset[str]) -> tuple[OpenedFile, bool]:
            if self._blobs is None:
                raise _Unsettled
            found = await self._store.file(scope, named[0]) if named is not None else None
            if found is None or named is None or found.sha256 != named[1]:
                raise _NotVisible
            blob = await self._blobs.open(key=found.sha256)
            if blob is None or await self._store.file(scope, found.key) != found:
                raise _NotVisible
            if blob.sha256 != found.sha256:
                raise _Unsettled
            media_type = served_type(blob.head, found.media_type)
            if media_type is None:
                raise _NotVisible
            name = self._name(found.name)
            plain = safe_file_name(name or "", name or "")
            return OpenedFile(media_type, blob, plain, name), True

        return await self._answer(_BLOBS_SOURCE, lambda: self._twice(viewer, _load))
