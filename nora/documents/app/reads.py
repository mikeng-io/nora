"""Read use cases for the `files` API contract: list, query, open and revision history."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Generic, TypeVar
from uuid import UUID

from nora.documents.app.media import (
    OpenedPicture,
    decode_blob_key,
    open_document_picture,
)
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
from nora.domain.blobs import CheckedBlobs
from nora.domain.documents import (
    DocumentCursor,
    DocumentStore,
    DocumentSummary,
    ListedState,
    RevisionRecord,
    RevisionSlice,
    RoomKey,
    StoredDocument,
    StoredRevision,
    is_handle,
    may_read,
)
from nora.domain.managed import CheckResult, MembershipState, PersonLifecycle, room_scope_id
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope as ManagedScope
from nora.domain.management import ScopeKind as ManagedScopeKind

log = logging.getLogger("nora.documents.reads")

T = TypeVar("T")
S = TypeVar("S")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_DOCS_SOURCE = "documents.documents"
_REVISIONS_SOURCE = "documents.revisions"
_BLOBS_SOURCE = "documents.blobs"
_MAX_REVISION = 2**31 - 1

RoomLabel = Callable[[str, str], str]
PrimaryRoom = Callable[[str, str], str]
NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]


def _scopes(rooms: frozenset[RoomKey]) -> frozenset[ManagedScope]:
    return frozenset(
        ManagedScope(ManagedScopeKind.ROOM, room_scope_id(platform, conv_id))
        for platform, conv_id in rooms
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _parse_revision_number(raw: str) -> int | None:
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > 10:
        return None
    if len(raw) > 1 and raw[0] == "0":
        return None
    value = int(raw)
    return value if 1 <= value <= _MAX_REVISION else None


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _instant(raw: object) -> datetime:
    if not isinstance(raw, str):
        raise InvalidCursorError("invalid document cursor")
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.utcoffset() is None:
            raise InvalidCursorError("invalid document cursor")
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise InvalidCursorError("invalid document cursor") from exc


def encode_document_cursor(place: DocumentCursor) -> str:
    """Encode a place in a walk (its start, a time and an id) with no name or access grant."""
    return encode_cursor({
        "v": 1, "s": _stamp(place.as_of), "t": _stamp(place.updated_at),
        "id": str(place.document_id),
    })


def decode_document_cursor(token: str) -> DocumentCursor:
    """Decode an opaque document cursor into its place in a walk or raise."""
    data = decode_cursor(token)
    if set(data) != {"v", "s", "t", "id"} or type(data["v"]) is not int or data["v"] != 1:
        raise InvalidCursorError("invalid document cursor")
    raw_id = data["id"]
    try:
        parsed_id = UUID(raw_id) if isinstance(raw_id, str) else None
    except ValueError as exc:
        raise InvalidCursorError("invalid document cursor") from exc
    if parsed_id is None or str(parsed_id) != raw_id:
        raise InvalidCursorError("invalid document cursor")
    as_of, updated_at = _instant(data["s"]), _instant(data["t"])
    if updated_at > as_of:
        raise InvalidCursorError("invalid document cursor")
    return DocumentCursor(as_of=as_of, updated_at=updated_at, document_id=parsed_id)


def encode_revision_cursor(revision: int) -> str:
    """Encode a place in `revision desc`: the revision number the next page goes below."""
    return encode_cursor({"v": 1, "r": revision})


def decode_revision_cursor(token: str) -> int:
    """Decode an opaque revision cursor into a revision number or raise."""
    data = decode_cursor(token)
    valid = set(data) == {"v", "r"} and type(data["v"]) is int and data["v"] == 1
    number = data["r"] if valid else None
    if type(number) is not int or not 1 <= number <= _MAX_REVISION:
        raise InvalidCursorError("invalid revision cursor")
    return number


@dataclass(frozen=True)
class CreatorView:
    """Someone the viewer may already see."""

    id: str
    name: str


@dataclass(frozen=True)
class _Creator:
    view: CreatorView
    via: frozenset[ManagedScope] | None  # None: the viewer themself


@dataclass(frozen=True)
class Shown(Generic[T]):
    """A stored document with the two names this viewer may be told."""

    stored: T
    created_by: CreatorView | None
    room: NamedRoom | None


@dataclass(frozen=True)
class RevisionView:
    """One stored revision together with the canonical id of its document."""

    document_id: UUID
    stored: StoredRevision


class _NotVisible(Exception):  # noqa: N818 — an answer ("nothing found"), not an error
    """The viewer may not read it, or it does not exist: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access could not be checked, or changed in a way that makes this read incomplete."""


class DocumentReads:
    """Read the document store under managed authority, asked first and again before release."""

    def __init__(
        self,
        *,
        store: DocumentStore,
        bindings: BindingStore,
        named_rooms: NamedRooms,
        blobs: CheckedBlobs | None = None,
        room_label: RoomLabel | None = None,
        primary_room: PrimaryRoom | None = None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._store = store
        self._bindings = bindings
        self._named_rooms = named_rooms
        self._blobs = blobs
        self._room_label = room_label
        self._primary_room = primary_room
        self._clock = clock

    async def _rooms(self, viewer: str) -> frozenset[RoomKey]:
        result = await self._named_rooms(viewer)
        if isinstance(result, CheckResult):
            raise _Unsettled
        return result

    def _in(self, rooms: frozenset[RoomKey], room: str | None) -> frozenset[RoomKey] | None:
        """Those of `rooms` whose opaque id is `room`, or None when none is named."""
        if room is None:
            return None
        if self._primary_room is None:
            raise _Unsettled
        chosen = frozenset(
            key for key in rooms if NamedRoom.of(key, None, self._primary_room).id == room)
        if not chosen:
            raise _NotVisible
        return chosen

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
        except Exception as exc:  # noqa: BLE001 — fail closed; never log the query or reference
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

    async def _opened(
        self, viewer: str, ref: str,
        load: Callable[[StoredDocument, frozenset[RoomKey]], Awaitable[T | None]],
    ) -> tuple[T, frozenset[RoomKey]]:
        """Load from one document the viewer may read, asking for access again before release."""
        before = await self._rooms(viewer)
        stored = await self._fetch_visible(viewer, ref, before)
        found = await load(stored, before) if stored is not None else None
        after = await self._rooms(viewer)
        if stored is None and not after <= before:
            raise _Unsettled
        if stored is None or found is None or not may_read(stored.summary, viewer, after):
            raise _NotVisible
        return found, after

    def _shown(
        self, stored: S, summary: DocumentSummary, creators: dict[str, _Creator],
        rooms: frozenset[RoomKey],
    ) -> Shown[S]:
        """Release against the rooms asked last: a name seen via a lost room stays hidden."""
        creator = creators.get(summary.created_by)
        if creator is not None and creator.via is not None and not creator.via & _scopes(rooms):
            creator = None
        return Shown(stored, creator.view if creator else None, self._named_room(rooms, summary))

    def _named_room(
        self, rooms: frozenset[RoomKey], summary: DocumentSummary,
    ) -> NamedRoom | None:
        room = (summary.platform, summary.conversation_id)
        if room not in rooms:
            return None
        return NamedRoom.of(room, self._room_label, self._primary_room)

    async def _visible_creators(
        self,
        viewer: str,
        rooms: frozenset[RoomKey],
        creator_ids: set[str],
    ) -> dict[str, _Creator]:
        """Resolve the creators on this answer whom `viewer` may see, and through which rooms."""
        visible_scopes = _scopes(rooms)
        creators: dict[str, _Creator] = {}
        for raw_id in creator_ids:
            if not raw_id:
                continue
            canonical = await self._bindings.canonical_person(raw_id)
            if canonical is None:
                continue
            via: frozenset[ManagedScope] | None = None
            if canonical != viewer:
                memberships = await self._bindings.memberships_for(canonical)
                via = frozenset(
                    m.scope for m in memberships
                    if m.state is MembershipState.MEMBER and m.scope in visible_scopes
                )
                if not via:
                    continue
            person = await self._bindings.person(canonical)
            if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
                continue
            if await self._bindings.identity_held(canonical) is not False:
                continue
            creators[raw_id] = _Creator(
                CreatorView(id=canonical, name=person.display_name or canonical), via,
            )
        return creators

    async def _fetch_visible(
        self, viewer: str, ref: str, rooms: frozenset[RoomKey],
    ) -> StoredDocument | None:
        if is_handle(ref):
            return await self._store.get_visible_by_handle(
                handle=ref, person_id=viewer, rooms=rooms,
            )
        doc_id = _parse_uuid(ref)
        if doc_id is None:
            return None
        return await self._store.get_visible(
            document_id=doc_id, person_id=viewer, rooms=rooms,
        )

    async def list_documents(
        self,
        viewer: str,
        *,
        state: ListedState = "active",
        query: str = "",
        room: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Read[Page[Shown[DocumentSummary]]]:
        after = decode_document_cursor(cursor) if cursor is not None else None

        async def _work() -> Page[Shown[DocumentSummary]]:
            rooms_before = await self._rooms(viewer)
            sliced = await self._store.page_visible(
                person_id=viewer, rooms=rooms_before, limit=limit,
                after=after, state=state, query=query, within=self._in(rooms_before, room),
            )
            creators = await self._visible_creators(
                viewer, rooms_before, {item.created_by for item in sliced.items},
            )
            rooms = await self._rooms(viewer)
            self._in(rooms, room)  # Lost meanwhile, it is nothing found.
            kept = tuple(item for item in sliced.items if may_read(item, viewer, rooms))
            # The cursor names the page's last row; it may only name a row this answer releases.
            ends_kept = bool(kept) and sliced.next is not None and (
                kept[-1].id == sliced.next.document_id)
            if not rooms <= rooms_before or (sliced.has_more and not ends_kept):
                raise _Unsettled
            return Page(
                items=tuple(self._shown(item, item, creators, rooms) for item in kept),
                order="changed_at desc,id",
                next_cursor=encode_document_cursor(sliced.next) if sliced.next else None,
            )

        return await self._answer(_DOCS_SOURCE, _work)

    async def get_document(self, viewer: str, *, ref: str) -> Read[Shown[StoredDocument]]:
        async def _whole(
            stored: StoredDocument, rooms: frozenset[RoomKey],
        ) -> tuple[StoredDocument, dict[str, _Creator]]:
            return stored, await self._visible_creators(
                viewer, rooms, {stored.summary.created_by})

        async def _work() -> Shown[StoredDocument]:
            (stored, creators), rooms = await self._opened(viewer, ref, _whole)
            return self._shown(stored, stored.summary, creators, rooms)

        return await self._answer(_DOCS_SOURCE, _work)

    async def list_revisions(
        self, viewer: str, *, ref: str, cursor: str | None = None, limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Read[Page[RevisionRecord]]:
        before = decode_revision_cursor(cursor) if cursor is not None else None

        async def _history(stored: StoredDocument, _rooms: frozenset[RoomKey]) -> RevisionSlice:
            return await self._store.page_history(
                document_id=stored.summary.id, before=before, limit=limit)

        async def _work() -> Page[RevisionRecord]:
            sliced, _ = await self._opened(viewer, ref, _history)
            if sliced.has_more and not sliced.items:
                raise _Unsettled
            return Page(
                items=sliced.items, order="revision desc",
                next_cursor=(encode_revision_cursor(sliced.items[-1].revision)
                             if sliced.has_more else None),
            )

        return await self._answer(_REVISIONS_SOURCE, _work)

    async def get_revision(
        self, viewer: str, *, ref: str, revision_ref: str,
    ) -> Read[RevisionView]:
        number = _parse_revision_number(revision_ref)

        async def _one(
            stored: StoredDocument, _rooms: frozenset[RoomKey],
        ) -> RevisionView | None:
            if number is None:
                return None
            rev = await self._store.revision(document_id=stored.summary.id, revision=number)
            return RevisionView(document_id=stored.summary.id, stored=rev) if rev else None

        async def _work() -> RevisionView:
            return (await self._opened(viewer, ref, _one))[0]

        return await self._answer(_REVISIONS_SOURCE, _work)

    async def get_blob(self, viewer: str, key: str) -> Read[OpenedPicture]:
        """Open one picture a visible document names, asking for access again once it is checked."""
        decoded = decode_blob_key(key)

        async def _work() -> OpenedPicture:
            blobs = self._blobs
            if blobs is None:
                raise _Unsettled
            if decoded is None:
                raise _NotVisible
            doc_id, sha256 = decoded

            async def _load(
                stored: StoredDocument, _rooms: frozenset[RoomKey],
            ) -> OpenedPicture | None:
                return await open_document_picture(
                    store=self._store, blobs=blobs, stored=stored, sha256=sha256,
                )

            return (await self._opened(viewer, str(doc_id), _load))[0]

        return await self._answer(_BLOBS_SOURCE, _work)
