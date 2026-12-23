"""Keep identity and immutable snapshots separately. Derive the current document from the
highest revision so a duplicate cache cannot drift. add_revision and set_state lock the identity
row FOR UPDATE, so a revision never lands on a document archived or deleted after it read the
state.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.documents import (
    WRITTEN_COLLECTIONS,
    DocumentAuthority,
    DocumentCommitUncertainError,
    DocumentCursor,
    DocumentExistsError,
    DocumentOperationIn,
    DocumentOperationRecord,
    DocumentState,
    DocumentSummary,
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
    VisiblePage,
    VisibleSlice,
    document_change,
    ensure_utc_document,
    is_handle,
    normalize_query,
    state_change_collections,
)
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import (
    DOCUMENT_OPERATION,
    DOCUMENT_REVISION,
    DOCUMENT_STATE,
    DOCUMENTS,
)

_D = DOCUMENTS.c
_MAX_LIMIT = 1_000
_MAX_OFFSET = 2**31 - 1
_O = DOCUMENT_OPERATION.c
_R = DOCUMENT_REVISION.c
_S = DOCUMENT_STATE.c


def _latest_state(document_id: Any) -> sa.Select[Any]:
    return (
        sa.select(_S.state)
        .where(_S.document_id == document_id)
        .order_by(_S.id.desc())
        .limit(1)
    )


def _state_by() -> sa.ColumnElement[str]:
    """Who wrote each document's latest state row, "" when there is none."""
    latest = (
        sa.select(_S.set_by)
        .where(_S.document_id == _D.id)
        .order_by(_S.id.desc())
        .limit(1)
        .correlate(DOCUMENTS)
        .scalar_subquery()
    )
    return sa.func.coalesce(latest, sa.literal(""))


def _lock(document_id: UUID) -> sa.Select[Any]:
    """The identity row, locked: what serializes a revision against a change of state."""
    return sa.select(_D.id).where(_D.id == document_id).with_for_update()


def _state() -> sa.ColumnElement[str]:
    """Each document's current state: its latest `document_state` row, else `active`."""
    latest = _latest_state(_D.id).correlate(DOCUMENTS).scalar_subquery()
    return sa.func.coalesce(latest, sa.literal("active"))


def _summary(r: Row[*tuple[Any, ...]], created_at: Any) -> DocumentSummary:
    return DocumentSummary(
        id=r.id,
        platform=r.platform,
        conversation_id=r.conversation_id,
        created_by=r.created_by,
        title=r.title,
        revision=r.revision,
        created_at=ensure_utc_document(created_at, field="created_at"),
        updated_at=ensure_utc_document(r.recorded_at, field="updated_at"),
        state=r.state,
        state_by=r.state_by,
    )


def _stored(r: Row[*tuple[Any, ...]]) -> StoredDocument:
    return StoredDocument(
        summary=_summary(r, r.created_at),
        spec=r.spec,
        text=r.text,
        sha256=r.sha256,
        media=tuple(r.media),
        written_by=r.written_by,
    )


def _current_join() -> sa.Join:
    """`documents` joined to its highest revision."""
    top = (
        sa.select(_R.document_id, sa.func.max(_R.revision).label("top"))
        .group_by(_R.document_id)
        .subquery()
    )
    return DOCUMENTS.join(top, top.c.document_id == _D.id).join(
        DOCUMENT_REVISION,
        sa.and_(_R.document_id == top.c.document_id, _R.revision == top.c.top),
    )


def _record(r: Any) -> RevisionRecord:
    return RevisionRecord(
        revision=r.revision, title=r.title, sha256=r.sha256, written_by=r.written_by,
        recorded_at=ensure_utc_document(r.recorded_at, field="recorded_at"), media=tuple(r.media),
    )


def _current() -> sa.Select[Any]:
    """Each document at its highest revision."""
    return sa.select(
        _D.id,
        _D.platform,
        _D.conversation_id,
        _D.created_by,
        _D.recorded_at.label("created_at"),
        _R.revision,
        _R.title,
        _R.spec,
        _R.text,
        _R.sha256,
        _R.media,
        _R.written_by,
        _R.recorded_at,
        _state().label("state"),
        _state_by().label("state_by"),
    ).select_from(_current_join())


def _matches(needle: str) -> sa.ColumnElement[bool]:
    """Escape pattern characters because searches match literal text in current revisions."""
    return sa.or_(
        _spaced(_R.title).icontains(needle, autoescape=True),
        _spaced(_R.text).icontains(needle, autoescape=True),
    )


def _spaced(column: sa.ColumnElement[str]) -> sa.ColumnElement[str]:
    """Normalize both sides so phrases can match across document line breaks."""
    return sa.func.regexp_replace(column, r"\s+", " ", "g")


def _visible(
    person_id: str | DocumentAuthority, rooms: frozenset[RoomKey]
) -> sa.ColumnElement[bool]:
    if isinstance(person_id, DocumentAuthority):
        allowed = rooms & person_id.rooms
        return sa.tuple_(_D.platform, _D.conversation_id).in_(sorted(allowed))
    mine = _D.created_by == person_id
    if not rooms:
        return mine
    return sa.or_(mine, sa.tuple_(_D.platform, _D.conversation_id).in_(sorted(rooms)))


def _revision_values(document_id: UUID, number: int, revision: RevisionIn) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "revision": number,
        "title": revision.title,
        "spec": revision.spec,
        "text": revision.text,
        "sha256": revision.sha256,
        "media": list(revision.media),
        "written_by": revision.written_by,
    }


def _operation_record(r: Any) -> DocumentOperationRecord:
    return DocumentOperationRecord(
        actor=r.actor,
        id=r.id,
        kind=r.kind,
        subject=r.subject,
        digest=r.digest,
        outcome=r.outcome,
        reason=r.reason,
        revision=r.revision,
        state=r.state,
        recorded_at=ensure_utc_document(r.recorded_at, field="recorded_at"),
    )


async def _find_operation(
    conn: AsyncConnection, actor: str, operation_id: UUID,
) -> DocumentOperationRecord | None:
    row = (
        await conn.execute(
            sa.select(DOCUMENT_OPERATION).where(_O.actor == actor, _O.id == operation_id)
        )
    ).first()
    return None if row is None else _operation_record(row)


async def _insert_operation(
    conn: AsyncConnection,
    op: DocumentOperationIn,
    *,
    revision: int | None,
    state: DocumentState | None,
) -> tuple[bool, DocumentOperationRecord | None]:
    stmt = (
        pg_insert(DOCUMENT_OPERATION)
        .values(
            actor=op.actor,
            id=op.id,
            kind=op.kind,
            subject=op.subject,
            digest=op.digest,
            outcome=op.outcome,
            reason=op.reason,
            revision=revision,
            state=state,
        )
        .on_conflict_do_nothing(index_elements=["actor", "id"])
        .returning(DOCUMENT_OPERATION)
    )
    row = (await conn.execute(stmt)).first()
    if row is not None:
        return True, _operation_record(row)
    return False, await _find_operation(conn, op.actor, op.id)


# Revision writers still open in this database, other than this connection.
_OPEN_WRITERS = sa.text(
    "SELECT count(*) FROM pg_locks WHERE locktype = 'relation'"
    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    " AND relation = 'document_revision'::regclass AND mode = 'RowExclusiveLock'"
    " AND granted AND pid IS DISTINCT FROM pg_backend_pid()"
)


async def _walk_start(conn: AsyncConnection) -> datetime:
    """The walk's start, refused while a revision stamped before it may still commit."""
    clock = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    # Read after the clock: a writer that stamped at or before it still holds its table lock.
    if await conn.scalar(_OPEN_WRITERS):
        raise RuntimeError("a revision is still being written")
    if not isinstance(clock, datetime):
        raise RuntimeError("the database gave no clock reading")
    return ensure_utc_document(clock, field="as_of")


async def _safe_rollback(trans: Any) -> None:
    try:
        if trans.is_active:
            await trans.rollback()
    except Exception:  # noqa: BLE001 — never mask the pre-commit failure
        return


async def _commit_transaction(trans: Any, *, operation: DocumentOperationIn | None) -> None:
    try:
        await trans.commit()
    except Exception as exc:
        if operation is not None:
            raise DocumentCommitUncertainError("document commit outcome unknown") from exc
        raise


class SqlDocumentStore:
    """Satisfies `nora.domain.documents.DocumentStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(
        self,
        *,
        document_id: UUID,
        platform: str,
        conversation_id: str,
        created_by: str,
        revision: RevisionIn,
    ) -> StoredDocument:
        async with self._engine.begin() as conn:
            try:
                await conn.execute(
                    sa.insert(DOCUMENTS).values(
                        id=document_id,
                        platform=platform,
                        conversation_id=conversation_id,
                        created_by=created_by,
                    )
                )
            except IntegrityError as exc:
                raise DocumentExistsError(str(document_id)) from exc
            await conn.execute(
                sa.insert(DOCUMENT_REVISION).values(_revision_values(document_id, 1, revision))
            )
            stored = await self._one(conn, document_id)
            await publish(conn, document_change((platform, conversation_id), WRITTEN_COLLECTIONS))
        if stored is None:  # written in this transaction a moment ago
            raise RuntimeError(f"document {document_id} vanished inside its own transaction")
        return stored

    async def add_revision(
        self,
        *,
        document_id: UUID,
        base_revision: int,
        revision: RevisionIn,
        operation: DocumentOperationIn | None = None,
    ) -> RevisionOutcome:
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            committed = False
            try:
                locked = (await conn.execute(_lock(document_id))).first()
                if operation is not None:
                    existing = await _find_operation(conn, operation.actor, operation.id)
                    if existing is not None:
                        if existing.digest == operation.digest:
                            return RevisionOutcome("duplicate", operation=existing)
                        return RevisionOutcome("operation_conflict")
                if locked is None:
                    return RevisionOutcome("not_found")
                head = await conn.execute(
                    sa.select(sa.func.max(_R.revision)).where(_R.document_id == document_id)
                )
                top = head.scalar_one()
                if top is None:
                    return RevisionOutcome("not_found")
                state = (
                    await conn.execute(_latest_state(document_id))
                ).scalar_one_or_none()
                if state not in (None, "active"):
                    # Archived or deleted: restore it first. Checked before the base, so a
                    # stale base on an archived document still says why it cannot move.
                    return RevisionOutcome("not_active")
                if top != base_revision:
                    return RevisionOutcome("conflict", current_revision=int(top))
                op_record: DocumentOperationRecord | None = None
                if operation is not None:
                    inserted, op_record = await _insert_operation(
                        conn, operation, revision=base_revision + 1, state="active",
                    )
                    if not inserted:
                        if op_record is not None and op_record.digest == operation.digest:
                            return RevisionOutcome("duplicate", operation=op_record)
                        return RevisionOutcome("operation_conflict")
                await conn.execute(
                    sa.insert(DOCUMENT_REVISION).values(
                        _revision_values(document_id, base_revision + 1, revision)
                    )
                )
                stored = await self._one(conn, document_id)
                if stored is not None:
                    await publish(conn, document_change(
                        (stored.summary.platform, stored.summary.conversation_id),
                        WRITTEN_COLLECTIONS,
                    ))
                await _commit_transaction(trans, operation=operation)
                committed = True
            except IntegrityError:
                # Another writer took `base_revision + 1` between the read and the insert.
                return RevisionOutcome("conflict")
            finally:
                if not committed:
                    await _safe_rollback(trans)
        return RevisionOutcome("ok", stored, operation=op_record)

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
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            committed = False
            try:
                locked = (await conn.execute(_lock(document_id))).first()
                if operation is not None:
                    existing = await _find_operation(conn, operation.actor, operation.id)
                    if existing is not None:
                        if existing.digest == operation.digest:
                            return StateChangeOutcome("duplicate", operation=existing)
                        return StateChangeOutcome("operation_conflict")
                if locked is None:
                    return StateChangeOutcome("not_found")
                top = (
                    await conn.execute(
                        sa.select(sa.func.max(_R.revision)).where(_R.document_id == document_id)
                    )
                ).scalar_one()
                if top is None:
                    return StateChangeOutcome("not_found")
                current_state = (
                    await conn.execute(_latest_state(document_id))
                ).scalar_one_or_none() or "active"
                if not allow_from_deleted and current_state == "deleted":
                    return StateChangeOutcome("not_found")
                if observed_revision is not None and int(top) != observed_revision:
                    return StateChangeOutcome("stale_revision", current_revision=int(top))
                op_record: DocumentOperationRecord | None = None
                if operation is not None:
                    inserted, op_record = await _insert_operation(
                        conn, operation, revision=int(top), state=state,
                    )
                    if not inserted:
                        if op_record is not None and op_record.digest == operation.digest:
                            return StateChangeOutcome("duplicate", operation=op_record)
                        return StateChangeOutcome("operation_conflict")
                if not (skip_if_unchanged and current_state == state):
                    await conn.execute(
                        sa.insert(DOCUMENT_STATE).values(
                            document_id=document_id, state=state, set_by=set_by
                        )
                    )
                stored = await self._one(conn, document_id)
                touched = state_change_collections(current_state, state)
                if stored is not None and touched:
                    await publish(conn, document_change(
                        (stored.summary.platform, stored.summary.conversation_id), touched,
                    ))
                await _commit_transaction(trans, operation=operation)
                committed = True
            finally:
                if not committed:
                    await _safe_rollback(trans)
        return StateChangeOutcome("ok", document=stored, operation=op_record)

    async def set_state(
        self,
        *,
        document_id: UUID,
        state: DocumentState,
        set_by: str,
    ) -> bool:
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
        async with self._engine.connect() as conn:
            return await _find_operation(conn, actor, operation_id)

    async def record_operation(
        self, record: DocumentOperationIn,
    ) -> OperationWriteOutcome:
        async with self._engine.begin() as conn:
            inserted, stored = await _insert_operation(
                conn, record, revision=record.revision, state=record.state,
            )
            if inserted or (stored is not None and stored.digest == record.digest):
                return OperationWriteOutcome("ok", record=stored)
            return OperationWriteOutcome("conflict")

    async def get(self, *, document_id: UUID) -> StoredDocument | None:
        async with self._engine.connect() as conn:
            return await self._one(conn, document_id)

    async def history(self, *, document_id: UUID) -> tuple[RevisionRecord, ...]:
        stmt = (
            sa.select(_R.revision, _R.title, _R.sha256, _R.written_by, _R.recorded_at, _R.media)
            .where(_R.document_id == document_id)
            .order_by(_R.revision)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_record(r) for r in rows)

    async def page_history(
        self, *, document_id: UUID, before: int | None, limit: int,
    ) -> RevisionSlice:
        limit = min(max(limit, 0), _MAX_LIMIT)
        where = _R.document_id == document_id
        if before is not None:
            where = sa.and_(where, _R.revision < before)
        stmt = (
            sa.select(_R.revision, _R.title, _R.sha256, _R.written_by, _R.recorded_at, _R.media)
            .where(where).order_by(_R.revision.desc()).limit(limit + 1)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return RevisionSlice(items=tuple(_record(r) for r in rows[:limit]),
                             has_more=len(rows) > limit)

    async def revision(self, *, document_id: UUID, revision: int) -> StoredRevision | None:
        stmt = sa.select(
            _R.revision, _R.title, _R.spec, _R.text, _R.sha256, _R.media, _R.written_by,
            _R.recorded_at,
        ).where(_R.document_id == document_id, _R.revision == revision)
        async with self._engine.connect() as conn:
            r = (await conn.execute(stmt)).first()
        if r is None:
            return None
        return StoredRevision(
            revision=r.revision,
            title=r.title,
            spec=r.spec,
            text=r.text,
            sha256=r.sha256,
            media=tuple(r.media),
            written_by=r.written_by,
            recorded_at=ensure_utc_document(r.recorded_at, field="recorded_at"),
        )

    async def list_visible(
        self,
        *,
        person_id: str | DocumentAuthority,
        rooms: frozenset[RoomKey],
        limit: int,
        offset: int,
        state: ListedState = "active",
        query: str = "",
    ) -> VisiblePage:
        # `deleted` is never a listing, whatever a caller passes.
        listed = "archived" if state == "archived" else "active"
        where = sa.and_(_visible(person_id, rooms), _state() == listed)
        needle = normalize_query(query)
        if needle:
            where = sa.and_(where, _matches(needle))
        # Bounded here as well as by the caller: an unbounded OFFSET is a DataError, and
        # the fake answers an empty page, so the two stores must agree at the extremes.
        limit = min(max(limit, 0), _MAX_LIMIT)
        offset = min(max(offset, 0), _MAX_OFFSET)
        # A search filters on the current revision's columns, so its count reads the same
        # join the page does; an unfiltered list counts the identity rows alone.
        count = sa.select(sa.func.count()).select_from(
            _current_join() if needle else DOCUMENTS
        ).where(where)
        page = (
            _current()
            .where(where)
            .order_by(_R.recorded_at.desc(), _D.id)
            .limit(limit)
            .offset(offset)
        )
        async with self._engine.connect() as conn:
            total = (await conn.execute(count)).scalar_one()
            rows = (await conn.execute(page)).all() if limit > 0 else []
        return VisiblePage(
            items=tuple(_summary(r, r.created_at) for r in rows),
            total=int(total),
        )

    async def page_visible(
        self,
        *,
        person_id: str | DocumentAuthority,
        rooms: frozenset[RoomKey],
        limit: int,
        after: DocumentCursor | None = None,
        state: ListedState = "active",
        query: str = "",
        within: frozenset[RoomKey] | None = None,
    ) -> VisibleSlice:
        listed = "archived" if state == "archived" else "active"
        where = sa.and_(_visible(person_id, rooms), _state() == listed)
        if within is not None:
            where = sa.and_(
                where, sa.tuple_(_D.platform, _D.conversation_id).in_(sorted(within)))
        needle = normalize_query(query)
        if needle:
            where = sa.and_(where, _matches(needle))
        limit = min(max(limit, 0), _MAX_LIMIT)
        async with self._engine.connect() as conn:
            # The walk keeps each document where its last revision put it when the walk began.
            as_of = after.as_of if after is not None else await _walk_start(conn)
            placed = (
                sa.select(_R.document_id.label("doc"), sa.func.max(_R.recorded_at).label("at"))
                .where(_R.recorded_at <= as_of).group_by(_R.document_id).subquery()
            )
            if after is not None:
                where = sa.and_(where, sa.or_(
                    placed.c.at < after.updated_at,
                    sa.and_(placed.c.at == after.updated_at, _D.id > after.document_id),
                ))
            stmt = (
                sa.select(*_current().selected_columns, placed.c.at.label("placed_at"))
                .select_from(_current_join().join(placed, placed.c.doc == _D.id))
                .where(where).order_by(placed.c.at.desc(), _D.id).limit(limit + 1)
            )
            rows = (await conn.execute(stmt)).all()
        last = rows[limit - 1] if len(rows) > limit and limit > 0 else None
        return VisibleSlice(
            items=tuple(_summary(r, r.created_at) for r in rows[:limit]),
            has_more=len(rows) > limit,
            next=None if last is None else DocumentCursor(
                as_of, ensure_utc_document(last.placed_at, field="placed_at"), last.id),
        )

    async def list_room(
        self,
        *,
        platform: str,
        conversation_ids: frozenset[str],
        limit: int,
        person_id: str | DocumentAuthority,
        rooms: frozenset[RoomKey],
        states: tuple[DocumentState, ...] = ("active",),
    ) -> tuple[DocumentSummary, ...]:
        limit = min(max(limit, 0), _MAX_LIMIT)
        if limit == 0 or not conversation_ids:
            return ()
        ids = sorted(conversation_ids)
        # The visibility is part of the room filter, so the limit below counts only rows the
        # asker may read (the same predicate `list_visible` applies).
        in_room = sa.and_(
            _D.platform == platform,
            _D.conversation_id.in_(ids),
            _state().in_(states),
            _visible(person_id, rooms),
        )
        # The top-revision subquery is restricted to THIS room's documents first, so a turn's
        # read does not aggregate every revision of every document.
        top = (
            sa.select(_R.document_id, sa.func.max(_R.revision).label("top"))
            .where(_R.document_id.in_(sa.select(_D.id).where(in_room)))
            .group_by(_R.document_id)
            .subquery()
        )
        if isinstance(person_id, DocumentAuthority) and person_id.as_of_ms is not None:
            # Filter before choosing each document's head and before the list limit.
            top = (
                sa.select(_R.document_id, sa.func.max(_R.revision).label("top"))
                .where(_R.document_id.in_(sa.select(_D.id).where(in_room)),
                       # The clock's whole millisecond: the stamp also has microseconds.
                       _R.recorded_at < datetime.fromtimestamp(
                           (person_id.as_of_ms + 1) / 1000, UTC))
                .group_by(_R.document_id).subquery()
            )
        stmt = (
            sa.select(
                _D.id,
                _D.platform,
                _D.conversation_id,
                _D.created_by,
                _D.recorded_at.label("created_at"),
                _R.revision,
                _R.title,
                _R.recorded_at,
                _state().label("state"),
                _state_by().label("state_by"),
            )
            .select_from(
                DOCUMENTS.join(top, top.c.document_id == _D.id).join(
                    DOCUMENT_REVISION,
                    sa.and_(_R.document_id == top.c.document_id, _R.revision == top.c.top),
                )
            )
            .where(in_room)
            .order_by(_R.recorded_at.desc(), _D.id)
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_summary(r, r.created_at) for r in rows)

    async def get_visible(
        self, *, document_id: UUID, person_id: str, rooms: frozenset[RoomKey]
    ) -> StoredDocument | None:
        stmt = _current().where(
            _D.id == document_id, _visible(person_id, rooms), _state() != "deleted"
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).first()
        return None if row is None else _stored(row)

    async def visible_among(
        self, *, document_ids: frozenset[UUID], person_id: str, rooms: frozenset[RoomKey],
    ) -> tuple[DocumentSummary, ...]:
        stmt = _current().where(
            _D.id.in_(document_ids), _visible(person_id, rooms), _state() != "deleted")
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_summary(r, r.created_at) for r in rows)

    async def get_visible_by_handle(
        self, *, handle: str, person_id: str, rooms: frozenset[RoomKey]
    ) -> StoredDocument | None:
        if not is_handle(handle):  # nothing else ever reaches the query
            return None
        stmt = (
            _current()
            .where(
                _visible(person_id, rooms),
                _state() != "deleted",
                sa.func.replace(sa.cast(_D.id, sa.Text), "-", "").startswith(
                    handle, autoescape=True
                ),
            )
            .limit(2)  # two is already "ambiguous"; never read more
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return _stored(rows[0]) if len(rows) == 1 else None

    async def find_by_handle(self, *, handle: str, limit: int = 10) -> tuple[StoredDocument, ...]:
        if not is_handle(handle):  # nothing else ever reaches the query
            return ()
        stmt = (
            _current()
            .where(
                sa.func.replace(sa.cast(_D.id, sa.Text), "-", "").startswith(
                    handle, autoescape=True
                )
            )
            .order_by(_D.id)
            .limit(min(max(limit, 0), _MAX_LIMIT))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_stored(r) for r in rows)

    async def _one(self, conn: AsyncConnection, document_id: UUID) -> StoredDocument | None:
        row = (await conn.execute(_current().where(_D.id == document_id))).first()
        return None if row is None else _stored(row)

    async def aclose(self) -> None:
        await self._engine.dispose()
