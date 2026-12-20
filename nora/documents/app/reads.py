"""Read use cases for the `documents` API contract: list, query, open and revision history."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.documents import (
    DocumentCursor,
    DocumentState,
    DocumentStore,
    DocumentSummary,
    ListedState,
    RoomKey,
    StoredDocument,
    is_handle,
    may_read,
)
from nora.domain.managed import CheckResult, MembershipState, PersonLifecycle, room_scope_id
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope as ManagedScope
from nora.domain.management import ScopeKind as ManagedScopeKind

log = logging.getLogger("nora.documents.reads")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_DOCS_SOURCE = "documents.documents"
_REVISIONS_SOURCE = "documents.revisions"
_PORTAL_WRITER = "portal:"
_MAX_REVISION = 2**31 - 1

RevisionWriterKind = Literal["person", "nora"]
RoomLabel = Callable[[str, str], str]
NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _unavailable(observed_at: datetime, source: str) -> Read[Any]:
    return Read(
        outcome=ReadOutcome.UNAVAILABLE,
        payload=None,
        observed_at=observed_at,
        source=source,
        scope=_SELF_SCOPE,
        failed_sources=(source,),
        complete=False,
    )


def _nothing_found(observed_at: datetime, source: str) -> Read[Any]:
    return Read(
        outcome=ReadOutcome.NOTHING_FOUND,
        payload=None,
        observed_at=observed_at,
        source=source,
        scope=_SELF_SCOPE,
    )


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


def _writer_kind(written_by: str) -> RevisionWriterKind:
    return "person" if written_by.startswith(_PORTAL_WRITER) else "nora"


def encode_document_cursor(summary: DocumentSummary) -> str:
    """Encode a document's place in `(recorded_at desc, id asc)` with no name or access grant."""
    ts = summary.updated_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return encode_cursor({"v": 1, "t": ts, "id": str(summary.id)})


def decode_document_cursor(token: str) -> DocumentCursor:
    """Decode an opaque document cursor into `(recorded_at, document_id)` or raise."""
    data = decode_cursor(token)
    if set(data) != {"v", "t", "id"}:
        raise InvalidCursorError("invalid document cursor")
    version = data["v"]
    raw_ts = data["t"]
    raw_id = data["id"]
    if isinstance(version, bool) or version != 1:
        raise InvalidCursorError("invalid document cursor")
    if not isinstance(raw_ts, str) or not isinstance(raw_id, str):
        raise InvalidCursorError("invalid document cursor")
    try:
        parsed_ts = datetime.fromisoformat(raw_ts)
    except ValueError as exc:
        raise InvalidCursorError("invalid document cursor") from exc
    if parsed_ts.tzinfo is None or parsed_ts.utcoffset() is None:
        raise InvalidCursorError("invalid document cursor")
    try:
        parsed_id = UUID(raw_id)
    except ValueError as exc:
        raise InvalidCursorError("invalid document cursor") from exc
    if str(parsed_id) != raw_id:
        raise InvalidCursorError("invalid document cursor")
    return DocumentCursor(recorded_at=parsed_ts.astimezone(UTC), document_id=parsed_id)


@dataclass(frozen=True)
class CreatorView:
    id: str
    name: str


@dataclass(frozen=True)
class DocumentSummaryView:
    id: str
    title: str
    revision: int
    state: DocumentState
    created_at: datetime
    updated_at: datetime
    created_by: CreatorView | None
    room: str | None
    platform: str


@dataclass(frozen=True)
class DocumentDetailView:
    summary: DocumentSummaryView
    spec: dict[str, Any]
    media: tuple[str, ...]


@dataclass(frozen=True)
class RevisionSummaryView:
    revision: int
    title: str
    recorded_at: datetime
    written_by: RevisionWriterKind


@dataclass(frozen=True)
class RevisionDetailView:
    summary: RevisionSummaryView
    spec: dict[str, Any]
    media: tuple[str, ...]


class DocumentReads:
    """Coordinate document store reads with managed authority checks before and before release."""

    def __init__(
        self,
        *,
        store: DocumentStore,
        bindings: BindingStore,
        named_rooms: NamedRooms,
        room_label: RoomLabel | None = None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._store = store
        self._bindings = bindings
        self._named_rooms = named_rooms
        self._room_label = room_label
        self._clock = clock

    async def _rooms(self, viewer: str) -> frozenset[RoomKey] | None:
        result = await self._named_rooms(viewer)
        if isinstance(result, CheckResult):
            return None
        return result

    def _room_name(self, rooms: frozenset[RoomKey], summary: DocumentSummary) -> str | None:
        if self._room_label is None or (summary.platform, summary.conversation_id) not in rooms:
            return None
        label = self._room_label(summary.platform, summary.conversation_id)
        return label if label else None

    async def _visible_creators(
        self,
        viewer: str,
        rooms: frozenset[RoomKey],
        creator_ids: set[str],
    ) -> dict[str, CreatorView]:
        """Resolve only the distinct creators named on this answer whom `viewer` may already see."""
        visible_scopes = frozenset(
            ManagedScope(ManagedScopeKind.ROOM, room_scope_id(platform, conv_id))
            for platform, conv_id in rooms
        )
        creators: dict[str, CreatorView] = {}
        for raw_id in creator_ids:
            if not raw_id:
                continue
            canonical = await self._bindings.canonical_person(raw_id)
            if canonical is None:
                continue
            if canonical != viewer:
                if not visible_scopes:
                    continue
                memberships = await self._bindings.memberships_for(canonical)
                if not any(
                    m.state is MembershipState.MEMBER and m.scope in visible_scopes
                    for m in memberships
                ):
                    continue
            person = await self._bindings.person(canonical)
            if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
                continue
            if await self._bindings.identity_held(canonical) is not False:
                continue
            creators[raw_id] = CreatorView(
                id=canonical, name=person.display_name or canonical,
            )
        return creators

    def _summary_view(
        self,
        summary: DocumentSummary,
        *,
        rooms: frozenset[RoomKey],
        creators: dict[str, CreatorView],
    ) -> DocumentSummaryView:
        return DocumentSummaryView(
            id=str(summary.id),
            title=summary.title,
            revision=summary.revision,
            state=summary.state,
            created_at=summary.created_at,
            updated_at=summary.updated_at,
            created_by=creators.get(summary.created_by),
            room=self._room_name(rooms, summary),
            platform=summary.platform,
        )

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
        cursor: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Read[Page[DocumentSummaryView]]:
        observed_at = self._clock()
        after = decode_document_cursor(cursor) if cursor is not None else None
        try:
            rooms_before = await self._rooms(viewer)
            if rooms_before is None:
                return _unavailable(observed_at, _DOCS_SOURCE)
            sliced = await self._store.page_visible(
                person_id=viewer,
                rooms=rooms_before,
                limit=limit,
                after=after,
                state=state,
                query=query,
            )
            rooms_after = await self._rooms(viewer)
            if rooms_after is None or not (rooms_after <= rooms_before):
                return _unavailable(observed_at, _DOCS_SOURCE)
            kept = tuple(
                summary for summary in sliced.items
                if may_read(summary, viewer, rooms_after)
            )
            if not kept and sliced.has_more:
                return _unavailable(observed_at, _DOCS_SOURCE)
            creators = await self._visible_creators(
                viewer, rooms_after, {summary.created_by for summary in kept},
            )
        except Exception as exc:  # noqa: BLE001 — fail closed without logging query text
            log.error("document list read failed: error=%s", type(exc).__name__)
            return _unavailable(observed_at, _DOCS_SOURCE)

        items = tuple(
            self._summary_view(summary, rooms=rooms_after, creators=creators)
            for summary in kept
        )
        next_cursor = encode_document_cursor(kept[-1]) if (kept and sliced.has_more) else None
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(
                items=items,
                order="updated_at desc,id",
                next_cursor=next_cursor,
                complete=True,
            ),
            observed_at=observed_at,
            source=_DOCS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def get_document(self, viewer: str, *, ref: str) -> Read[DocumentDetailView]:
        observed_at = self._clock()
        try:
            rooms_before = await self._rooms(viewer)
            if rooms_before is None:
                return _unavailable(observed_at, _DOCS_SOURCE)
            stored = await self._fetch_visible(viewer, ref, rooms_before)
            rooms_after = await self._rooms(viewer)
            if rooms_after is None:
                return _unavailable(observed_at, _DOCS_SOURCE)
            if stored is None:
                if not (rooms_after <= rooms_before):
                    return _unavailable(observed_at, _DOCS_SOURCE)
                return _nothing_found(observed_at, _DOCS_SOURCE)
            if not may_read(stored.summary, viewer, rooms_after):
                return _nothing_found(observed_at, _DOCS_SOURCE)
            creators = await self._visible_creators(
                viewer, rooms_after, {stored.summary.created_by},
            )
        except Exception as exc:  # noqa: BLE001 — fail closed without logging ref
            log.error("document read failed: error=%s", type(exc).__name__)
            return _unavailable(observed_at, _DOCS_SOURCE)

        summary_view = self._summary_view(
            stored.summary, rooms=rooms_after, creators=creators,
        )
        return Read(
            outcome=ReadOutcome.OK,
            payload=DocumentDetailView(
                summary=summary_view, spec=stored.spec, media=stored.media,
            ),
            observed_at=observed_at,
            source=_DOCS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def list_revisions(
        self, viewer: str, *, ref: str,
    ) -> Read[Page[RevisionSummaryView]]:
        observed_at = self._clock()
        try:
            rooms_before = await self._rooms(viewer)
            if rooms_before is None:
                return _unavailable(observed_at, _REVISIONS_SOURCE)
            stored = await self._fetch_visible(viewer, ref, rooms_before)
            history = (
                await self._store.history(document_id=stored.summary.id)
                if stored is not None
                else ()
            )
            rooms_after = await self._rooms(viewer)
            if rooms_after is None:
                return _unavailable(observed_at, _REVISIONS_SOURCE)
            if stored is None:
                if not (rooms_after <= rooms_before):
                    return _unavailable(observed_at, _REVISIONS_SOURCE)
                return _nothing_found(observed_at, _REVISIONS_SOURCE)
            if not may_read(stored.summary, viewer, rooms_after):
                return _nothing_found(observed_at, _REVISIONS_SOURCE)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging ref
            log.error("document revisions read failed: error=%s", type(exc).__name__)
            return _unavailable(observed_at, _REVISIONS_SOURCE)

        items = tuple(
            RevisionSummaryView(
                revision=entry.revision,
                title=entry.title,
                recorded_at=entry.recorded_at,
                written_by=_writer_kind(entry.written_by),
            )
            for entry in sorted(history, key=lambda h: h.revision, reverse=True)
        )
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(
                items=items,
                order="revision desc",
                next_cursor=None,
                complete=True,
            ),
            observed_at=observed_at,
            source=_REVISIONS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def get_revision(
        self, viewer: str, *, ref: str, revision_ref: str,
    ) -> Read[RevisionDetailView]:
        observed_at = self._clock()
        try:
            rooms_before = await self._rooms(viewer)
            if rooms_before is None:
                return _unavailable(observed_at, _REVISIONS_SOURCE)
            rev_num = _parse_revision_number(revision_ref)
            stored = (
                await self._fetch_visible(viewer, ref, rooms_before)
                if rev_num is not None
                else None
            )
            found = (
                await self._store.revision(document_id=stored.summary.id, revision=rev_num)
                if stored is not None and rev_num is not None
                else None
            )
            rooms_after = await self._rooms(viewer)
            if rooms_after is None:
                return _unavailable(observed_at, _REVISIONS_SOURCE)
            if stored is None or found is None:
                if rev_num is not None and stored is None and not (rooms_after <= rooms_before):
                    return _unavailable(observed_at, _REVISIONS_SOURCE)
                return _nothing_found(observed_at, _REVISIONS_SOURCE)
            if not may_read(stored.summary, viewer, rooms_after):
                return _nothing_found(observed_at, _REVISIONS_SOURCE)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging ref
            log.error("document revision read failed: error=%s", type(exc).__name__)
            return _unavailable(observed_at, _REVISIONS_SOURCE)

        summary = RevisionSummaryView(
            revision=found.revision,
            title=found.title,
            recorded_at=found.recorded_at,
            written_by=_writer_kind(found.written_by),
        )
        return Read(
            outcome=ReadOutcome.OK,
            payload=RevisionDetailView(
                summary=summary, spec=found.spec, media=found.media,
            ),
            observed_at=observed_at,
            source=_REVISIONS_SOURCE,
            scope=_SELF_SCOPE,
        )
