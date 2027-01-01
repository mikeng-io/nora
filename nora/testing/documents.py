"""In-memory `DocumentStore` fake matching SQL visibility, locks, revisions and operations."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Collection, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from nora.domain.clearance import for_oneself
from nora.domain.documents import (
    DocumentAuthority,
    DocumentCursor,
    DocumentExistsError,
    DocumentOperationIn,
    DocumentOperationRecord,
    DocumentReader,
    DocumentState,
    DocumentSummary,
    DocumentsUnreadError,
    ListedState,
    OperationWriteOutcome,
    RevisionIn,
    RevisionOutcome,
    RevisionRecord,
    RevisionSlice,
    RoomKey,
    StateChangeOutcome,
    StoredDocument,
    StoredRevision,
    VisibleSlice,
    is_handle,
    normalize_query,
)
from nora.domain.lineage import PORTAL, RenderRoom, RoomFacts


def named_in(
    person_id: str, rooms: Iterable[RoomKey], *, kept: Iterable[RoomKey] = (),
) -> DocumentReader:
    """One person as their pages read them: `rooms` name them, `kept` name nobody. Made by
    Clearance, which is asked with these rooms alone."""
    named, open_ = frozenset(rooms), frozenset(kept)
    facts = {key: RoomFacts(key[0], frozenset({key[1]}), "unit",
                            frozenset({person_id}) if key in named else None)
             for key in named | open_}
    target = RenderRoom(RoomFacts("", frozenset(), "unit", frozenset()),
                        tuple(facts.values()), mode="on")
    return DocumentReader(
        {key: for_oneself(target, person_id, room.references) for key, room in facts.items()},
        open_, frozenset({person_id}))


class FakeDocumentReaders:
    """`DocumentReaders` over which rooms name whom, as `named_in` makes one. A document may be
    made for whoever asks, and every room without anybody named is one that names nobody."""

    def __init__(
        self, rooms_of: Callable[[str], Awaitable[Collection[RoomKey] | object]] | None = None,
        *, kept: Iterable[RoomKey] = (), cleared: bool = True,
        shared: Callable[[str, RoomKey], bool] = lambda _unit, _room: True,
    ) -> None:
        self._rooms_of, self._kept, self._cleared = rooms_of, frozenset(kept), cleared
        self._shared = shared

    async def oneself(self, person_id: str, *, outside: bool = False) -> DocumentReader:
        found = await self._rooms_of(person_id) if self._rooms_of is not None else frozenset()
        if not isinstance(found, frozenset | set | tuple | list):
            raise DocumentsUnreadError
        if outside:  # No private chat is told of to an MCP client.
            found = {room for room in found if room[0] != PORTAL}
        return named_in(person_id, found, kept=self._kept - frozenset(found))

    async def in_room(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority | None,
    ) -> DocumentReader:
        room = (platform, conversation_id)
        if asker is None:
            return DocumentReader()
        if isinstance(asker, DocumentAuthority):
            held = {key for key in asker.rooms
                    if room in asker.rooms and self._shared(asker.unit, key)}
            return named_in("anybody", held)
        found = await self.oneself(asker)
        if self._rooms_of is None and room not in found.places:
            return named_in(asker, (), kept=(room,))
        return found

    async def cleared(self, *_: Any, **__: Any) -> bool:
        return self._cleared


class FakeDocumentStore:
    """Match SQL visibility, revision checks, locks and operation records. Use a counter so writes
    never tie and newest-first ordering is deterministic."""

    def __init__(self) -> None:
        self._rooms: dict[UUID, tuple[str, str, str, datetime]] = {}
        self._revisions: dict[UUID, list[tuple[RevisionIn, datetime]]] = {}
        # Append-only, like `document_state`: the latest entry is the state, none is active.
        self._states: dict[UUID, list[tuple[DocumentState, str]]] = {}
        self._operations: dict[tuple[str, UUID], DocumentOperationRecord] = {}
        self._lock = asyncio.Lock()
        self._tick = 0

    def _state(self, document_id: UUID) -> DocumentState:
        changes = self._states.get(document_id)
        return changes[-1][0] if changes else "active"

    def _state_by(self, document_id: UUID) -> str:
        changes = self._states.get(document_id)
        return changes[-1][1] if changes else ""

    def _now(self) -> datetime:
        self._tick += 1
        return datetime(2026, 10, 1, tzinfo=UTC) + timedelta(microseconds=self._tick)

    def _stored(self, document_id: UUID, before_ms: int | None = None) -> StoredDocument | None:
        head = self._rooms.get(document_id)
        if head is None:
            return None
        platform, conversation_id, created_by, created_at = head
        known = [
            (i, r, at)
            for i, (r, at) in enumerate(self._revisions[document_id], 1)
            if before_ms is None or int(at.timestamp() * 1000) <= before_ms
        ]
        if not known:
            return None
        number, revision, recorded_at = known[-1]
        return StoredDocument(
            summary=DocumentSummary(
                id=document_id,
                platform=platform,
                conversation_id=conversation_id,
                created_by=created_by,
                title=revision.title,
                revision=number,
                created_at=created_at,
                updated_at=recorded_at,
                state=self._state(document_id),
                state_by=self._state_by(document_id),
                sources=tuple(r.sources for r, _ in self._revisions[document_id]),
            ),
            spec=json.loads(json.dumps(revision.spec)),
            text=revision.text,
            sha256=revision.sha256,
            media=tuple(revision.media),
            written_by=revision.written_by,
        )

    def _insert_op(
        self,
        op: DocumentOperationIn,
        *,
        revision: int | None,
        state: DocumentState | None,
    ) -> tuple[bool, DocumentOperationRecord]:
        key = (op.actor, op.id)
        existing = self._operations.get(key)
        if existing is not None:
            return False, existing
        record = DocumentOperationRecord(
            actor=op.actor,
            id=op.id,
            kind=op.kind,
            subject=op.subject,
            digest=op.digest,
            outcome=op.outcome,
            reason=op.reason,
            revision=revision,
            state=state,
            recorded_at=self._now(),
        )
        self._operations[key] = record
        return True, record

    async def create(
        self,
        *,
        document_id: UUID,
        platform: str,
        conversation_id: str,
        created_by: str,
        revision: RevisionIn,
    ) -> StoredDocument:
        async with self._lock:
            if document_id in self._rooms:
                raise DocumentExistsError(str(document_id))
            now = self._now()
            self._rooms[document_id] = (platform, conversation_id, created_by, now)
            self._revisions[document_id] = [(revision, now)]
            stored = self._stored(document_id)
            if stored is None:
                raise RuntimeError("unreachable: the document was just written")
            return stored

    async def add_revision(
        self,
        *,
        document_id: UUID,
        base_revision: int,
        revision: RevisionIn,
        operation: DocumentOperationIn | None = None,
    ) -> RevisionOutcome:
        async with self._lock:
            if operation is not None:
                existing = self._operations.get((operation.actor, operation.id))
                if existing is not None:
                    if existing.digest == operation.digest:
                        return RevisionOutcome("duplicate", operation=existing)
                    return RevisionOutcome("operation_conflict")
            if document_id not in self._rooms:
                return RevisionOutcome("not_found")
            if self._state(document_id) != "active":
                return RevisionOutcome("not_active")
            top = len(self._revisions[document_id])
            if top != base_revision:
                return RevisionOutcome("conflict", current_revision=top)
            op_record: DocumentOperationRecord | None = None
            if operation is not None:
                inserted, op_record = self._insert_op(
                    operation, revision=base_revision + 1, state="active",
                )
                if not inserted:
                    if op_record.digest == operation.digest:
                        return RevisionOutcome("duplicate", operation=op_record)
                    return RevisionOutcome("operation_conflict")
            self._revisions[document_id].append((revision, self._now()))
            return RevisionOutcome("ok", self._stored(document_id), operation=op_record)

    async def change_state(
        self,
        *,
        document_id: UUID,
        state: DocumentState,
        set_by: str,
        observed_revision: int | None = None,
        allow_from_deleted: bool = False,
        skip_if_unchanged: bool = False,
        operation: DocumentOperationIn | None = None,
    ) -> StateChangeOutcome:
        async with self._lock:
            if operation is not None:
                existing = self._operations.get((operation.actor, operation.id))
                if existing is not None:
                    if existing.digest == operation.digest:
                        return StateChangeOutcome("duplicate", operation=existing)
                    return StateChangeOutcome("operation_conflict")
            if document_id not in self._rooms:
                return StateChangeOutcome("not_found")
            top = len(self._revisions[document_id])
            current_state = self._state(document_id)
            if not allow_from_deleted and current_state == "deleted":
                return StateChangeOutcome("not_found")
            if observed_revision is not None and top != observed_revision:
                return StateChangeOutcome("stale_revision", current_revision=top)
            op_record: DocumentOperationRecord | None = None
            if operation is not None:
                inserted, op_record = self._insert_op(operation, revision=top, state=state)
                if not inserted:
                    if op_record.digest == operation.digest:
                        return StateChangeOutcome("duplicate", operation=op_record)
                    return StateChangeOutcome("operation_conflict")
            if not (skip_if_unchanged and current_state == state):
                self._states.setdefault(document_id, []).append((state, set_by))
            return StateChangeOutcome("ok", document=self._stored(document_id), operation=op_record)

    async def set_state(self, *, document_id: UUID, state: DocumentState, set_by: str) -> bool:
        outcome = await self.change_state(
            document_id=document_id,
            state=state,
            set_by=set_by,
            allow_from_deleted=True,
        )
        return outcome.status == "ok"

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> DocumentOperationRecord | None:
        return self._operations.get((actor, operation_id))

    async def record_operation(
        self, record: DocumentOperationIn,
    ) -> OperationWriteOutcome:
        async with self._lock:
            inserted, stored = self._insert_op(
                record, revision=record.revision, state=record.state,
            )
            if inserted or stored.digest == record.digest:
                return OperationWriteOutcome("ok", record=stored)
            return OperationWriteOutcome("conflict")

    async def get(self, *, document_id: UUID) -> StoredDocument | None:
        return self._stored(document_id)

    def set_by_of(self, document_id: UUID) -> list[str]:
        """Who made each change of state, oldest first: what a test reads to show a
        change was the forget's, not a person's (the SQL store's `document_state.set_by`)."""
        return [by for _, by in self._states.get(document_id, [])]

    async def history(self, *, document_id: UUID) -> tuple[RevisionRecord, ...]:
        return tuple(
            RevisionRecord(
                revision=i,
                title=r.title,
                sha256=r.sha256,
                written_by=r.written_by,
                recorded_at=at,
                media=tuple(r.media),
            )
            for i, (r, at) in enumerate(self._revisions.get(document_id, []), start=1)
        )

    async def page_history(
        self, *, document_id: UUID, before: int | None, limit: int,
    ) -> RevisionSlice:
        newest = [
            r
            for r in reversed(await self.history(document_id=document_id))
            if before is None or r.revision < before
        ]
        limit = min(max(limit, 0), 1_000)
        return RevisionSlice(items=tuple(newest[:limit]), has_more=len(newest) > limit)

    async def revision(self, *, document_id: UUID, revision: int) -> StoredRevision | None:
        revisions = self._revisions.get(document_id, [])
        if not 1 <= revision <= len(revisions):
            return None
        r, at = revisions[revision - 1]
        return StoredRevision(
            revision=revision,
            title=r.title,
            spec=json.loads(json.dumps(r.spec)),
            text=r.text,
            sha256=r.sha256,
            media=tuple(r.media),
            written_by=r.written_by,
            recorded_at=at,
            sources=r.sources,
        )

    async def page_visible(
        self,
        *,
        reader: DocumentReader,
        limit: int,
        after: Any = None,
        state: ListedState = "active",
        query: str = "",
        within: frozenset[RoomKey] | None = None,
    ) -> VisibleSlice:
        listed = "archived" if state == "archived" else "active"
        needle = normalize_query(query).lower()
        as_of = after.as_of if after is not None else self._now()
        placed = {
            doc_id: max(at for _, at in revs if at <= as_of)
            for doc_id, revs in self._revisions.items()
            if any(at <= as_of for _, at in revs)
        }
        seen = [
            (placed[doc_id], d.summary)
            for doc_id in self._rooms
            if doc_id in placed
            and (d := self._stored(doc_id)) is not None
            and (within is None or (d.summary.platform, d.summary.conversation_id) in within)
            and d.summary.state == listed
            and (
                not needle
                or needle in normalize_query(d.summary.title).lower()
                or needle in normalize_query(d.text).lower()
            )
            and (
                after is None
                or placed[doc_id] < after.updated_at
                or (placed[doc_id] == after.updated_at and doc_id > after.document_id)
            )
            and reader.may_read(d.summary)
        ]
        seen.sort(key=lambda p: p[1].id)
        seen.sort(key=lambda p: p[0], reverse=True)
        limit = min(max(limit, 0), 1_000)
        last = seen[limit - 1] if len(seen) > limit and limit > 0 else None
        return VisibleSlice(
            items=tuple(s for _, s in seen[:limit]),
            has_more=len(seen) > limit,
            next=None if last is None else DocumentCursor(as_of, last[0], last[1].id),
        )

    async def list_room(
        self,
        *,
        platform: str,
        conversation_ids: frozenset[str],
        limit: int,
        reader: DocumentReader,
        states: tuple[DocumentState, ...] = ("active",),
        as_of_ms: int | None = None,
    ) -> tuple[DocumentSummary, ...]:
        seen = [
            d.summary
            for doc_id in self._rooms
            if (d := self._stored(doc_id, as_of_ms)) is not None
            and d.summary.platform == platform
            and d.summary.conversation_id in conversation_ids
            and d.summary.state in states
            and reader.may_read(d.summary)
        ]
        seen.sort(key=lambda s: (-s.updated_at.timestamp(), str(s.id)))
        limit = min(max(limit, 0), 1_000)
        return tuple(seen[:limit])

    async def get_visible(
        self,
        *,
        document_id: UUID,
        reader: DocumentReader,
    ) -> StoredDocument | None:
        stored = self._stored(document_id)
        if (
            stored is None
            or stored.summary.state == "deleted"
            or not reader.may_read(stored.summary)
        ):
            return None
        return stored

    async def visible_among(
        self, *, document_ids: frozenset[UUID], reader: DocumentReader,
    ) -> tuple[DocumentSummary, ...]:
        found = [await self.get_visible(document_id=key, reader=reader)
                 for key in document_ids]
        return tuple(stored.summary for stored in found if stored is not None)

    async def find_by_handle(self, *, handle: str, limit: int = 10) -> tuple[StoredDocument, ...]:
        if not is_handle(handle):
            return ()
        found = sorted(
            (
                s
                for doc_id in self._rooms
                if doc_id.hex.startswith(handle)
                if (s := self._stored(doc_id)) is not None
            ),
            key=lambda s: str(s.summary.id),
        )
        return tuple(found[: min(max(limit, 0), 1_000)])

    async def get_visible_by_handle(
        self,
        *,
        handle: str,
        reader: DocumentReader,
    ) -> StoredDocument | None:
        if not is_handle(handle):
            return None
        seen = [
            stored
            for document_id in self._rooms
            if document_id.hex.startswith(handle)
            and (stored := self._stored(document_id)) is not None
            and stored.summary.state != "deleted"
            and reader.may_read(stored.summary)
        ]
        return seen[0] if len(seen) == 1 else None

    async def aclose(self) -> None:
        return None
