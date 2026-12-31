"""Read use cases for what the computer made: the `documents` `exports` collection and its bytes.

A file is somebody's to see where their own clearance opens the room it was sent in, which is all
its record keeps of where it is from. A private keep is in no room's list, so no read here can name
one. The clearance is asked for before a read and again before anything is released."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeVar
from uuid import UUID

from nora.agent.own_pages import OwnClearances
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    InvalidCursorError,
    NamedRoom,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.blobs import PIECE_BYTES, CheckedBlob, CheckedBlobs
from nora.domain.clearance import Clearance
from nora.domain.computer_exports import (
    ComputerExport,
    ComputerExportStore,
    file_names,
    is_artifact_id,
    is_inline,
    sniff_export_head,
    sniff_export_type,
)
from nora.domain.documents import RoomKey
from nora.domain.lineage import PORTAL, room_ref, split_room
from nora.domain.values import now_utc

log = logging.getLogger("nora.computer.exports")

T = TypeVar("T")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_EXPORTS_SOURCE = "computer.exports"
_BLOBS_SOURCE = "computer.blobs"
_SHA256_CHARS = 64
_HEX = frozenset("0123456789abcdef")
#: How many files' types are remembered; a type follows from the content and the path alone.
_TYPES_REMEMBERED = 256
#: How long a long text waits for the one before it to be typed, in seconds.
LONGEST_TYPE_WAIT = 10.0

RoomLabel = Callable[[str, str], str]
PrimaryRoom = Callable[[str, str], str]
_SOURCE = "computer_exports"


@dataclass(frozen=True)
class ExportView:
    """One export with the room this viewer may be told."""

    export: ComputerExport
    room: NamedRoom | None


@dataclass(frozen=True)
class ExportFile:
    """One export's checked file, typed from its bytes, and how a browser may take it."""

    media_type: str
    blob: CheckedBlob
    filename: str
    inline: bool
    name: str


def _ref_uuid(ref: str) -> UUID | None:
    try:
        parsed = UUID(ref)
    except ValueError:
        return None
    return parsed if str(parsed) == ref else None


def encode_export_key(ref: str, sha256: str) -> str:
    """An opaque blob key naming an export and the content it had. It grants nothing."""
    return encode_cursor({"v": 1, "e": ref, "h": sha256})


def decode_export_key(token: str) -> tuple[str, str] | None:
    """`(ref, sha256)` for a well-formed export blob key, else None."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    if set(data) != {"v", "e", "h"} or type(data["v"]) is not int or data["v"] != 1:
        return None
    ref, sha256 = data["e"], data["h"]
    if not isinstance(ref, str) or not (is_artifact_id(ref) or _ref_uuid(ref)):
        return None
    if not isinstance(sha256, str) or len(sha256) != _SHA256_CHARS or not set(sha256) <= _HEX:
        return None
    return ref, sha256


def is_export_blob_key(token: str) -> bool:
    """Whether `token` is shaped as an export's blob key, so its owner answers for it."""
    return decode_export_key(token) is not None


def _instant(raw: object) -> datetime:
    if not isinstance(raw, str):
        raise InvalidCursorError("invalid export cursor")
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.utcoffset() is None:
            raise InvalidCursorError("invalid export cursor")
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise InvalidCursorError("invalid export cursor") from exc


@dataclass(frozen=True)
class _Cursor:
    """A place in a walk of `(created_at desc, id asc)` as the list stood at `as_of`."""

    as_of: datetime
    created_at: datetime
    export_id: UUID


def _encode_place(place: _Cursor) -> str:
    return encode_cursor({
        "v": 1, "s": place.as_of.astimezone(UTC).isoformat(),
        "t": place.created_at.astimezone(UTC).isoformat(), "id": str(place.export_id),
    })


def _decode_place(token: str) -> _Cursor:
    data = decode_cursor(token)
    if set(data) != {"v", "s", "t", "id"} or type(data["v"]) is not int or data["v"] != 1:
        raise InvalidCursorError("invalid export cursor")
    export_id = _ref_uuid(data["id"]) if isinstance(data["id"], str) else None
    as_of, created_at = _instant(data["s"]), _instant(data["t"])
    if export_id is None or created_at > as_of:
        raise InvalidCursorError("invalid export cursor")
    return _Cursor(as_of, created_at, export_id)


def _room_of(export: ComputerExport) -> RoomKey:
    return export.platform, export.conversation_id


class _NotVisible(Exception):  # noqa: N818 — an answer ("nothing found"), not an error
    """The viewer may not read it, or it does not exist: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access or the bytes could not be checked, or changed so that this read is incomplete."""


@dataclass(frozen=True)
class _Open:
    """What the viewer's clearance opens: the rooms a store searches within, or one of them."""

    clearances: Mapping[str, Clearance]
    rooms: frozenset[RoomKey]

    def permits(self, export: ComputerExport) -> bool:
        """The guard on a file that was found."""
        room = _room_of(export)
        return room in self.rooms and any(clearance.permits(
            (), origin=room_ref(*room), source=_SOURCE, record=str(export.id))
            for clearance in self.clearances.values())


class ExportReads:
    """Read the export store within the viewer's own clearance on this request."""

    def __init__(
        self,
        *,
        store: ComputerExportStore,
        clearances: OwnClearances,
        blobs: CheckedBlobs | None = None,
        room_label: RoomLabel | None = None,
        primary_room: PrimaryRoom | None = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._clearances = clearances
        self._blobs = blobs
        self._room_label = room_label
        self._primary_room = primary_room
        self._clock = clock
        self._types: OrderedDict[tuple[str, str], str | None] = OrderedDict()
        self._typing = asyncio.Lock()

    async def _open(self, viewer: str, room: str | None = None) -> _Open:
        """What is open to the viewer now, or of it the group whose opaque id is `room`."""
        clearances = await self._clearances(viewer)
        rooms = frozenset((platform, address) for held in clearances.values()
                          for platform, address in map(split_room, held.rooms)
                          if platform is not None)
        if room is None:
            return _Open(clearances, rooms)
        if self._primary_room is None:
            raise _Unsettled
        chosen = frozenset(key for key in rooms if key[0] != PORTAL
                           and NamedRoom.of(key, None, self._primary_room).id == room)
        if not chosen:
            raise _NotVisible
        return _Open(clearances, chosen)

    async def _answer(self, source: str, work: Callable[[], Awaitable[T]]) -> Read[T]:
        """Run one read and answer it: anything that could not be settled is `unavailable`."""
        observed_at = self._clock()
        try:
            payload = await work()
        except _NotVisible:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND, payload=None,
                observed_at=observed_at, source=source, scope=_SELF_SCOPE,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed; never log the reference
            log.error("%s read failed: error=%s", source, type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None,
                observed_at=observed_at, source=source, scope=_SELF_SCOPE,
                failed_sources=(source,), complete=False,
            )
        return Read(
            outcome=ReadOutcome.OK, payload=payload,
            observed_at=observed_at, source=source, scope=_SELF_SCOPE,
        )

    async def _find(self, ref: str, rooms: frozenset[RoomKey]) -> ComputerExport | None:
        if is_artifact_id(ref):
            return await self._store.shared_link(artifact_id=ref, rooms=rooms)
        export_id = _ref_uuid(ref)
        if export_id is None:
            return None
        return await self._store.shared_attachment(export_id=export_id, rooms=rooms)

    async def _opened(
        self, viewer: str, ref: str, load: Callable[[ComputerExport], Awaitable[T | None]],
    ) -> tuple[T, ComputerExport]:
        """Load from one export the viewer may read, asking for access again before release."""
        before = await self._open(viewer)
        found = await self._find(ref, before.rooms)
        loaded = await load(found) if found is not None and before.permits(found) else None
        after = await self._open(viewer)
        if found is None and not after.rooms <= before.rooms:
            raise _Unsettled
        if found is None or loaded is None or not after.permits(found):
            raise _NotVisible
        return loaded, found

    def _view(self, export: ComputerExport) -> ExportView:
        room = _room_of(export)
        if room[0] == PORTAL:  # Their own chat, which is no room in any list.
            return ExportView(export, None)
        return ExportView(export, NamedRoom.of(room, self._room_label, self._primary_room))

    async def list_exports(
        self, viewer: str, *, room: str | None = None, cursor: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Read[Page[ExportView]]:
        place = _decode_place(cursor) if cursor is not None else None

        async def _work() -> Page[ExportView]:
            before = await self._open(viewer, room)
            as_of = place.as_of if place else self._clock()
            rows = await self._store.page_shared(
                rooms=before.rooms, limit=limit + 1, as_of=as_of,
                after=(place.created_at, place.export_id) if place else None,
            )
            page, has_more = rows[:limit], len(rows) > limit
            now = await self._open(viewer, room)
            kept = tuple(e for e in page if now.permits(e))
            # The cursor names the page's last row; it may only name a row this answer releases.
            if not now.rooms <= before.rooms or (has_more and (not kept or kept[-1] != page[-1])):
                raise _Unsettled
            next_cursor = None
            if has_more:
                next_cursor = _encode_place(_Cursor(as_of, page[-1].created_at, page[-1].id))
            return Page(
                items=tuple(self._view(e) for e in kept),
                order="created_at desc,id",
                next_cursor=next_cursor,
            )

        return await self._answer(_EXPORTS_SOURCE, _work)

    async def get_export(self, viewer: str, *, ref: str) -> Read[ExportView]:
        async def _whole(found: ComputerExport) -> ComputerExport:
            return found

        async def _work() -> ExportView:
            return self._view((await self._opened(viewer, ref, _whole))[1])

        return await self._answer(_EXPORTS_SOURCE, _work)

    async def _text_type(self, blob: CheckedBlob, path: str) -> str | None:
        """The type only the whole file tells; a file of several pieces is held one at a time."""
        known = (blob.sha256, path)
        if known in self._types:
            return self._types[known]
        if blob.size <= PIECE_BYTES:
            return await self._typed(blob, path)
        try:
            async with asyncio.timeout(LONGEST_TYPE_WAIT):
                await self._typing.acquire()
        except TimeoutError:
            raise _Unsettled from None
        try:
            return self._types[known] if known in self._types else await self._typed(blob, path)
        finally:
            self._typing.release()

    async def _typed(self, blob: CheckedBlob, path: str) -> str | None:
        whole = b"".join([piece async for piece in blob.pieces(0, blob.size)])
        media_type = self._types[blob.sha256, path] = sniff_export_type(whole, path)
        if len(self._types) > _TYPES_REMEMBERED:
            self._types.popitem(last=False)
        return media_type

    async def get_blob(self, viewer: str, key: str) -> Read[ExportFile]:
        """The bytes of one export: its current content only, typed again from those bytes."""
        decoded = decode_export_key(key)

        async def _work() -> ExportFile:
            if self._blobs is None:
                raise _Unsettled
            if decoded is None:
                raise _NotVisible
            ref, sha256 = decoded
            blobs = self._blobs

            async def _load(found: ComputerExport) -> ExportFile | None:
                if found.sha256 != sha256 or not found.blob_key:
                    return None
                blob = await blobs.open(key=found.blob_key)
                if blob is None:
                    return None
                if blob.sha256 != sha256:
                    raise _Unsettled  # the store gave other bytes than the record names
                media_type = sniff_export_head(blob.head) or await self._text_type(
                    blob, found.path)
                if media_type is None:  # a page is never served, whatever its row says
                    return None
                filename, name = file_names(found.title, found.path)
                return ExportFile(
                    media_type=media_type, blob=blob,
                    filename=filename, inline=is_inline(media_type), name=name,
                )

            return (await self._opened(viewer, ref, _load))[0]

        return await self._answer(_BLOBS_SOURCE, _work)
