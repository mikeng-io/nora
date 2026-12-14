"""PostgreSQL note history. Commit the head and revision together because circular
references preclude a simple head foreign key. Compare heads in the write
predicate so stale writers cannot leave orphan revisions. Merge reminders with
both note changes. Treat out-of-unit notes as missing to avoid revealing their
existence."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.lineage import Lineage, note_revision_lineage, room_key
from nora.domain.note_body import cited_ids_in, rollup_keys_in
from nora.domain.notes import (
    MERGE_FORWARD_HOPS,
    Note,
    NoteRevision,
    NoteSupersedeReason,
    RetiredNoteError,
    SourceRef,
    StaleNoteHeadError,
    merged_source_refs,
    note_handle,
    proactive_row_forwarded_is_moved,
    tag_path_progressed_since_wake,
)
from nora.domain.reminders import (
    CANCELLED_DUPLICATE_NOTE,
    CANCELLED_NOTE_MOVED,
    OPEN_STATES,
    PROACTIVE_KIND,
    ReminderState,
)
from nora.infra.sql.event_evidence import rollup_lineage
from nora.infra.sql.schema import (
    MESSAGES,
    NOTE,
    NOTE_REVISION,
    REMINDERS,
)
from nora.infra.sql.tag_traces import body_turn_lineage

log = logging.getLogger("nora.infra.sql.notes")

# Only PostgreSQL unique violations signal a concurrent reminder collision.
_PG_UNIQUE_VIOLATION = "23505"


def _row_to_note(r: Row[*tuple[Any, ...]]) -> Note:
    return Note(
        id=r.id, unit=r.unit, title=r.title, description=r.description,
        uncertainty=r.uncertainty, closing_condition=r.closing_condition,
        established_in=r.established_in, created_at=r.created_at,
        head_revision_id=r.head_revision_id, anchor_date=r.anchor_date,
        anchor_entity_ids=tuple(r.anchor_entity_ids),
        object_refs=tuple(
            ref for ref in
            (SourceRef.from_json(v) for v in (r.object_refs or ()))
            if ref is not None),
        retired_at=r.retired_at,
        replaced_by=r.replaced_by, retire_reason=r.retire_reason,
        revisit_at=r.revisit_at, strikes=r.strikes,
        last_wake_revision_id=r.last_wake_revision_id, event_id=r.event_id,
        reminder_id=r.reminder_id,
        lineage=Lineage.from_json(r.lineage, origin=r.established_in),
        exclude_persons=tuple(r.exclude_persons or ()),
    )


#: `messages.id` is int4: a cited number past it names no row, and binding it
#: would be a driver error rather than the ordinary "not on record".
_MESSAGE_ID_MAX = 2**31 - 1


async def _revision_lineage(
    conn: AsyncConnection, *, body: str, origin: str, first: bool, unit: str,
    evidence_room: str | None = None,
) -> tuple[Lineage, int | None]:
    """Derive lineage and latest evidence time from cited messages, defaulting at write time."""
    cited = cited_ids_in(body)
    rooms: dict[int, str] = {}
    newest: int | None = None
    lookup = [i for i in cited if 0 < i <= _MESSAGE_ID_MAX]
    if lookup:
        rows = (await conn.execute(
            sa.select(
                MESSAGES.c.id, MESSAGES.c.platform, MESSAGES.c.conversation_id,
                MESSAGES.c.ts,
            ).where(MESSAGES.c.id.in_(lookup), MESSAGES.c.hidden_at.is_(None))
        )).all()
        rooms = {r.id: room_key(r.platform, r.conversation_id) for r in rows}
        newest = max((r.ts for r in rows), default=None)
    origin_key = await _room_key_of(conn, origin)
    # A Rollup row the body cites brings its own lineage (`rollup_lineage`,
    # shared with the event store: one resolution of a key, in `unit`).
    rollups = {
        key: await rollup_lineage(conn, key=key, unit=unit)
        for key in sorted(rollup_keys_in(body))
    }
    lineage = note_revision_lineage(
        cited=cited, rooms=rooms, origin=origin, origin_key=origin_key,
        first=first, evidence_room=evidence_room, rollup_lineages=rollups,
    )
    return lineage.union(await body_turn_lineage(conn, body=body, unit=unit)), newest


async def _room_key_of(conn: AsyncConnection, conversation_id: str) -> str | None:
    """Infer the platform from recorded messages because notes omit it."""
    platform = (await conn.execute(
        sa.select(MESSAGES.c.platform)
        .where(
            MESSAGES.c.conversation_id == conversation_id,
            MESSAGES.c.hidden_at.is_(None),
        )
        .order_by(MESSAGES.c.id.desc())
        .limit(1)
    )).scalar_one_or_none()
    return None if platform is None else room_key(platform, conversation_id)


async def _head_lineage(
    conn: AsyncConnection, *, unit: str, note_id: str,
) -> tuple[str, Lineage, int | None] | None:
    """Lock the head before incorporating revision lineage."""
    row = (await conn.execute(
        sa.select(NOTE.c.established_in, NOTE.c.lineage, NOTE.c.as_of)
        .where(NOTE.c.id == note_id, NOTE.c.unit == unit)
        .with_for_update()
    )).one_or_none()
    if row is None:
        return None
    return (
        row.established_in,
        Lineage.from_json(row.lineage, origin=row.established_in),
        row.as_of,
    )


def _newest(*values: int | None) -> int | None:
    present = [v for v in values if v is not None]
    return max(present) if present else None


def _row_to_revision(r: Row[*tuple[Any, ...]]) -> NoteRevision:
    return NoteRevision(
        id=r.rev_id, note_id=r.rev_note_id, body=r.body,
        parent_revision_id=r.parent_revision_id, written_at=r.written_at,
        established_by=r.established_by,
        instruction_sha256=r.instruction_sha256, model=r.model,
    )


# Reject malformed UUIDs before asyncpg can turn a missing note into a driver error.
def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


# Compare open reminders under lock so the merge can retain a single live booking.
def _keep_open_row(
    a: Row[*tuple[Any, ...]], b: Row[*tuple[Any, ...]],
) -> tuple[Row[*tuple[Any, ...]], Row[*tuple[Any, ...]]]:
    """Prefer in-flight delivery, then earliest due time, creation time and ID."""
    a_firing = a.state == ReminderState.FIRING.value
    b_firing = b.state == ReminderState.FIRING.value
    if a_firing != b_firing:
        return (a, b) if a_firing else (b, a)
    key = (a.due_at, a.created_at, a.id), (b.due_at, b.created_at, b.id)
    return (a, b) if key[0] <= key[1] else (b, a)


def _repoint_stmt(
    reminder_id: Any, state: str, survivor_id: str, revision_id: str,
) -> Any:
    """Move both IDs or an off-chain revision can falsely cancel a live reminder as stale."""
    return (
        sa.update(REMINDERS)
        .where(REMINDERS.c.id == reminder_id, REMINDERS.c.state == state)
        .values(
            payload=REMINDERS.c.payload.op("||")(
                sa.func.jsonb_build_object(
                    "note_id", survivor_id, "revision_id", revision_id,
                )
            ),
        )
    )


def _cancel_stmt(
    reminder_id: Any, state: str, outcome: str, fired_at: datetime,
) -> Any:
    """Guard both cancellation reasons against intervening state changes."""
    return (
        sa.update(REMINDERS)
        .where(REMINDERS.c.id == reminder_id, REMINDERS.c.state == state)
        .values(
            state=ReminderState.CANCELLED.value, outcome=outcome,
            fired_at=fired_at,
        )
    )


def _require_row_changed(result: Any, *, what: str) -> None:
    """A guarded update can succeed without matching a row."""
    if not result.rowcount:
        raise RuntimeError(
            f"SqlNoteStore.merge_into could not {what}: the row's state "
            f"changed after this transaction's own SELECT ... FOR UPDATE, "
            f"which should be unreachable before commit"
        )


class SqlNoteStore:
    """Transactional note store. The caller supplies write time so the same
    operation can run under replay."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(
        self,
        *,
        unit: str,
        title: str,
        description: str,
        uncertainty: str,
        closing_condition: str,
        established_in: str,
        body: str,
        established_by: str,
        now_ms: int,
        anchor_date: int | None = None,
        anchor_entity_ids: tuple[str, ...] = (),
        # The curated source-object pointers (docs/design/platform/observations.md
        # 03's retained lane). Validated by the writer against the shown
        # objects; stored as head state like the anchors.
        object_refs: tuple[SourceRef, ...] = (),
        # A direct tag can lack instruction provenance. Preserve it when supplied by Cognition.
        instruction_sha256: str | None = None,
        model: str | None = None,
        # Called with (conn, note) inside this write's transaction: the
        # Cognition session binds its idempotency receipt to the row's commit.
        receipt: Any = None,
    ) -> Note:
        """Commit the note and initial revision atomically so a visible head always resolves. The
        domain objects are built first, so both implementations refuse bad input identically."""
        note_id = str(uuid4())
        revision_id = str(uuid4())
        note = Note(
            id=note_id, unit=unit, title=title, description=description,
            uncertainty=uncertainty, closing_condition=closing_condition,
            established_in=established_in, created_at=now_ms,
            head_revision_id=revision_id, anchor_date=anchor_date,
            anchor_entity_ids=tuple(anchor_entity_ids),
            object_refs=tuple(object_refs),
        )
        revision = NoteRevision(
            id=revision_id, note_id=note_id, body=body, parent_revision_id=None,
            written_at=now_ms, established_by=established_by,
            instruction_sha256=instruction_sha256, model=model,
        )
        async with self._engine.begin() as conn:
            await self._create_on_conn(conn, note=note, revision=revision)
            if receipt is not None:
                await receipt(conn, note)
        return note

    @staticmethod
    async def _create_on_conn(
        conn: AsyncConnection, *, note: Note, revision: NoteRevision,
    ) -> None:
        """Insert both rows within the caller's transaction."""
        lineage, cited_at = await _revision_lineage(
            conn, body=revision.body, origin=note.established_in, first=True,
            unit=note.unit,
        )
        as_of = cited_at if cited_at is not None else revision.written_at
        derived = {
            "lineage": lineage.to_json(), "as_of": as_of,
            "exclude_persons": list(note.exclude_persons),
        }
        await conn.execute(sa.insert(NOTE).values(
            id=note.id, unit=note.unit, title=note.title,
            description=note.description, uncertainty=note.uncertainty,
            closing_condition=note.closing_condition,
            anchor_date=note.anchor_date,
            anchor_entity_ids=list(note.anchor_entity_ids),
            object_refs=[r.to_json() for r in note.object_refs],
            established_in=note.established_in, created_at=note.created_at,
            head_revision_id=note.head_revision_id,
            # `create()`'s own `Note` never sets this (`revisit_at` defaults
            # `None`). Written unconditionally rather than only when not-None.
            revisit_at=note.revisit_at,
            **derived,
        ))
        await conn.execute(sa.insert(NOTE_REVISION).values(
            id=revision.id, note_id=revision.note_id, body=revision.body,
            parent_revision_id=None, written_at=revision.written_at,
            established_by=revision.established_by,
            instruction_sha256=revision.instruction_sha256,
            model=revision.model,
            citations=list(revision.citations),
            **derived,
        ))

    async def standing(self, *, unit: str) -> tuple[Note, ...]:
        """List unretired notes for the unit's prompt index. Uncapped: a note missing from the
        index is invisible to her. Oldest first, ties on id, so the rendered prefix stays put."""
        stmt = (
            sa.select(NOTE)
            .where(
                NOTE.c.unit == unit,
                NOTE.c.retired_at.is_(None),
            )
            .order_by(NOTE.c.created_at.asc(), NOTE.c.id.asc())
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(_row_to_note(r) for r in rows)

    async def successor(self, *, unit: str, note_id: str) -> Note | None:
        """Follow merge replacements to an open note. Return None for an open start
        or a chain without a live successor."""
        current = note_id
        async with self._engine.connect() as conn:
            for _ in range(MERGE_FORWARD_HOPS):
                if not _is_uuid(current):
                    return None
                row = (await conn.execute(
                    sa.select(NOTE).where(
                        NOTE.c.id == current, NOTE.c.unit == unit,
                    )
                )).one_or_none()
                if row is None:
                    return None
                if row.retired_at is None:
                    return _row_to_note(row) if current != note_id else None
                if (row.retire_reason != NoteSupersedeReason.RETIRED_MERGED
                        or row.replaced_by is None):
                    return None
                current = str(row.replaced_by)
        return None

    async def merged_successor_by_title(
        self, *, unit: str, title: str,
    ) -> Note | None:
        """Resolve a merged title only when all matches identify one open successor."""
        wanted = note_handle(title)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(NOTE.c.id, NOTE.c.title).where(
                    NOTE.c.unit == unit,
                    NOTE.c.retire_reason == NoteSupersedeReason.RETIRED_MERGED,
                )
            )).all()
        found: dict[str, Note] = {}
        for r in rows:
            if note_handle(r.title) != wanted:
                continue
            survivor = await self.successor(unit=unit, note_id=str(r.id))
            if survivor is not None:
                found[survivor.id] = survivor
        return next(iter(found.values())) if len(found) == 1 else None

    async def read(
        self, *, unit: str, note_id: str,
    ) -> tuple[Note, NoteRevision] | None:
        """Return the note and current revision together. Retirement preserves
        readable history."""
        if not _is_uuid(note_id):
            return None
        async with self._engine.connect() as conn:
            row = (await conn.execute(self._head_join().where(
                NOTE.c.id == note_id, NOTE.c.unit == unit,
            ))).one_or_none()
        if row is None:
            return None
        return _row_to_note(row), _row_to_revision(row)

    async def append_revision(
        self,
        *,
        unit: str,
        note_id: str,
        body: str,
        parent_revision_id: str,
        established_by: str,
        now_ms: int,
        instruction_sha256: str | None = None,
        model: str | None = None,
        evidence_room: str | None = None,
        # None preserves links. A tuple replaces the whole set under the same head guard.
        object_refs: tuple[SourceRef, ...] | None = None,
        receipt: Any = None,
    ) -> NoteRevision:
        """Compare the parent in the update itself. A stale, invalid or inaccessible
        head raises StaleNoteHeadError and rolls back the entire append."""
        revision_id = str(uuid4())
        revision = NoteRevision(
            id=revision_id, note_id=note_id, body=body,
            parent_revision_id=parent_revision_id, written_at=now_ms,
            established_by=established_by,
            instruction_sha256=instruction_sha256, model=model,
        )
        if not _is_uuid(note_id) or not _is_uuid(parent_revision_id):
            raise StaleNoteHeadError(
                f"note {note_id!r} is not a note id this store could look up — "
                f"read it again",
                observed_head=None,
            )
        async with self._engine.begin() as conn:
            await self._append_on_conn(
                conn, unit=unit, revision=revision, evidence_room=evidence_room,
                object_refs=object_refs,
            )
            if receipt is not None:
                await receipt(conn, revision)
        return revision

    @staticmethod
    async def _append_on_conn(
        conn: AsyncConnection, *, unit: str, revision: NoteRevision,
        evidence_room: str | None = None,
        object_refs: tuple[SourceRef, ...] | None = None,
    ) -> None:
        """Join the caller's transaction so the swap and revision commit together."""
        note_id = revision.note_id
        parent_revision_id = revision.parent_revision_id
        revision_id = revision.id
        # Preserve cumulative lineage on the head while recording only this revision's
        # evidence and writing room on the revision.
        head = await _head_lineage(conn, unit=unit, note_id=note_id)
        derived: dict[str, Any] = {}
        head_values: dict[str, Any] = {"head_revision_id": revision_id}
        if object_refs is not None:
            head_values["object_refs"] = [r.to_json() for r in object_refs]
        if head is not None:
            origin, held, held_as_of = head
            lineage, cited_at = await _revision_lineage(
                conn, body=revision.body, origin=origin, first=False,
                evidence_room=evidence_room, unit=unit,
            )
            as_of = cited_at if cited_at is not None else revision.written_at
            derived = {"lineage": lineage.to_json(), "as_of": as_of}
            head_values |= {
                "lineage": held.union(lineage).to_json(),
                "as_of": _newest(held_as_of, as_of),
            }
        swapped = await conn.execute(
            sa.update(NOTE)
            .where(
                NOTE.c.id == note_id,
                NOTE.c.unit == unit,
                NOTE.c.head_revision_id == parent_revision_id,
                # Retirement leaves the head unchanged, so comparing revision IDs alone
                # would allow appending to a retired note.
                NOTE.c.retired_at.is_(None),
            )
            .values(**head_values)
        )
        if swapped.rowcount == 0:
            # This lookup explains the refusal. Only the guarded update decides it.
            seen = (await conn.execute(
                sa.select(
                    NOTE.c.head_revision_id, NOTE.c.retired_at,
                    NOTE.c.retire_reason, NOTE.c.replaced_by,
                ).where(NOTE.c.id == note_id, NOTE.c.unit == unit)
            )).one_or_none()
            observed = seen.head_revision_id if seen is not None else None
            if seen is not None and seen.retired_at is not None:
                raise RetiredNoteError(
                    f"note {note_id} was retired ({seen.retire_reason}) — "
                    f"read the notebook again",
                    observed_head=observed,
                    retire_reason=seen.retire_reason,
                    replaced_by=(
                        str(seen.replaced_by)
                        if seen.replaced_by is not None else None
                    ),
                )
            raise StaleNoteHeadError(
                f"note {note_id} changed under you: this revision was "
                f"written against {parent_revision_id}, the head is "
                f"{observed} — read it again"
                if observed is not None
                else f"note {note_id} is not in unit {unit!r} — "
                     f"read it again",
                observed_head=observed,
            )
        await conn.execute(sa.insert(NOTE_REVISION).values(
            id=revision.id, note_id=revision.note_id, body=revision.body,
            parent_revision_id=revision.parent_revision_id,
            written_at=revision.written_at,
            established_by=revision.established_by,
            instruction_sha256=revision.instruction_sha256,
            model=revision.model,
            citations=list(revision.citations),
            **derived,
        ))

    async def search(
        self, *, unit: str, query: str, limit: int,
    ) -> tuple[tuple[Note, str], ...]:
        """Join only standing heads in the unit because the trigram index covers
        all revisions. Escaped ILIKE finds short Chinese substrings even when
        no complete trigram exists. A blank query returns no matches."""
        if limit <= 0 or not query.strip():
            return ()
        stmt = (
            self._head_join()
            .where(
                NOTE.c.unit == unit,
                NOTE.c.retired_at.is_(None),
                NOTE_REVISION.c.body.icontains(query, autoescape=True),
            )
            .order_by(NOTE.c.created_at.asc(), NOTE.c.id.asc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple((_row_to_note(r), r.body) for r in rows)

    # ---- the wake pass ----------------------------------------------

    async def revision_chain(
        self, *, unit: str, note_id: str,
    ) -> tuple[NoteRevision, ...]:
        """Read revisions oldest first so callers can trace progress since a wake."""
        if not _is_uuid(note_id):
            return ()
        async with self._engine.connect() as conn:
            owner = (await conn.execute(
                sa.select(NOTE.c.id).where(
                    NOTE.c.id == note_id, NOTE.c.unit == unit,
                )
            )).one_or_none()
            if owner is None:
                return ()
            rows = (await conn.execute(
                sa.select(
                    NOTE_REVISION.c.id.label("rev_id"),
                    NOTE_REVISION.c.note_id.label("rev_note_id"),
                    NOTE_REVISION.c.body,
                    NOTE_REVISION.c.parent_revision_id,
                    NOTE_REVISION.c.written_at,
                    NOTE_REVISION.c.established_by,
                    NOTE_REVISION.c.instruction_sha256,
                    NOTE_REVISION.c.model,
                )
                .where(NOTE_REVISION.c.note_id == note_id)
                .order_by(NOTE_REVISION.c.written_at.asc(), NOTE_REVISION.c.id.asc())
            )).all()
        return tuple(_row_to_revision(r) for r in rows)

    # ---- read-back, for the shared contract suite --------------------------
    #
    # The contract suite's read-back; not a verb the runtime may call.

    async def revision_by_id(self, *, revision_id: str) -> NoteRevision | None:
        """Look up one revision by ID. The caller establishes unit access through
        its owning note."""
        if not _is_uuid(revision_id):
            return None
        stmt = sa.select(
            NOTE_REVISION.c.id.label("rev_id"),
            NOTE_REVISION.c.note_id.label("rev_note_id"),
            NOTE_REVISION.c.body,
            NOTE_REVISION.c.parent_revision_id,
            NOTE_REVISION.c.written_at,
            NOTE_REVISION.c.established_by,
            NOTE_REVISION.c.instruction_sha256,
            NOTE_REVISION.c.model,
        ).where(NOTE_REVISION.c.id == revision_id)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        return None if row is None else _row_to_revision(row)

    # ---- retirement ------------------------------------------------------------

    async def supersede(
        self,
        *,
        key: str,
        target: str,
        replaced_by: str | None,
        because: str,
        source: str | None,
        now_ms: int,
        expected_head: str | None = None,
    ) -> int:
        """Retire without deleting history. An expected head prevents retiring a
        note revised since the caller read it. No standing target answers 0 rather than
        raising; a malformed replaced_by raises, because that is a caller bug."""
        if source is not None:
            # Reject citations because retirement has nowhere to preserve them.
            raise ValueError(
                f"SqlNoteStore.supersede cannot record a supersession source "
                f"({source!r}): `note` has no column for one. What closed a "
                f"note is its revision history, not a citation — the fact tier "
                f"needs `source` because a contradicting source IS the warrant "
                f"there, and the port carries it for that tier, not this one."
            )
        if because not in NoteSupersedeReason.ALL:
            raise ValueError(
                f"SqlNoteStore.supersede got because={because!r}; the note "
                f"tier's retirement vocabulary is {NoteSupersedeReason.ALL} — "
                f"free text would make 'how many were retired, and why' "
                f"unanswerable"
            )
        if replaced_by is not None and not _is_uuid(replaced_by):
            raise ValueError(
                f"SqlNoteStore.supersede got a malformed replaced_by "
                f"{replaced_by!r}: not a UUID. A caller bug, not an absent row "
                f"— reporting 0 here would be indistinguishable from the target "
                f"not existing, the ERROR-as-nothing_found shape R-27 forbids."
            )
        if not _is_uuid(target):
            return 0
        if expected_head is not None and not _is_uuid(expected_head):
            return 0
        conditions = [
            NOTE.c.id == target,
            NOTE.c.unit == key,
            NOTE.c.retired_at.is_(None),
        ]
        if expected_head is not None:
            conditions.append(NOTE.c.head_revision_id == expected_head)
        stmt = (
            sa.update(NOTE)
            .where(*conditions)
            .values(
                retired_at=now_ms, replaced_by=replaced_by, retire_reason=because,
            )
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
        return int(result.rowcount)

    async def merge_into(
        self,
        *,
        unit: str,
        survivor_id: str,
        survivor_head: str,
        duplicate_id: str,
        duplicate_head: str,
        body: str,
        anchor_date: int | None,
        revisit_at: int,
        reset_strikes: bool,
        established_by: str,
        now_ms: int,
        instruction_sha256: str | None = None,
        model: str | None = None,
        on_reminder_outcome: Callable[[str], None] | None = None,
    ) -> NoteRevision:
        """Append the survivor revision, retire the duplicate and reconcile
        reminders atomically. A stale head must leave both notes untouched."""
        if survivor_id == duplicate_id:
            raise ValueError("a note cannot be folded into itself")
        revision = NoteRevision(
            id=str(uuid4()), note_id=survivor_id, body=body,
            parent_revision_id=survivor_head, written_at=now_ms,
            established_by=established_by,
            instruction_sha256=instruction_sha256, model=model,
        )
        if not all(_is_uuid(v) for v in (
            survivor_id, survivor_head, duplicate_id, duplicate_head,
        )):
            raise StaleNoteHeadError(
                "a note id this store could not look up — read it again",
                observed_head=None,
            )
        survivor_values: dict[str, Any] = {
            "head_revision_id": revision.id,
            "anchor_date": anchor_date,
            "revisit_at": revisit_at,
        }
        if reset_strikes:
            survivor_values["strikes"] = 0
        async with self._engine.begin() as conn:
            ref_rows = (await conn.execute(sa.select(NOTE.c.id, NOTE.c.object_refs).where(
                NOTE.c.unit == unit, NOTE.c.id.in_((survivor_id, duplicate_id)),
            ))).all()
            by_id = {r.id: tuple(ref for value in (r.object_refs or ())
                                if (ref := SourceRef.from_json(value)) is not None)
                     for r in ref_rows}
            refs = merged_source_refs(by_id.get(survivor_id, ()), by_id.get(duplicate_id, ()))
            survivor_values["object_refs"] = [r.to_json() for r in refs]
            # LINEAGE (migration `0073_lineage`): the survivor now rests on everything either note
            # rested on, and on what the folded body cites.
            derived: dict[str, Any] = {}
            survivor = await _head_lineage(conn, unit=unit, note_id=survivor_id)
            duplicate = await _head_lineage(conn, unit=unit, note_id=duplicate_id)
            if survivor is not None:
                origin, held, held_as_of = survivor
                lineage, cited_at = await _revision_lineage(
                    conn, body=revision.body, origin=origin, first=False, unit=unit,
                )
                as_of = cited_at if cited_at is not None else revision.written_at
                derived = {"lineage": lineage.to_json(), "as_of": as_of}
                union = held.union(lineage)
                newest = _newest(held_as_of, as_of)
                if duplicate is not None:
                    union = union.union(duplicate[1])
                    newest = _newest(newest, duplicate[2])
                survivor_values |= {"lineage": union.to_json(), "as_of": newest}
            swapped = await conn.execute(
                sa.update(NOTE)
                .where(
                    NOTE.c.id == survivor_id,
                    NOTE.c.unit == unit,
                    NOTE.c.head_revision_id == survivor_head,
                    NOTE.c.retired_at.is_(None),
                )
                .values(**survivor_values)
            )
            if swapped.rowcount == 0:
                raise StaleNoteHeadError(
                    f"note {survivor_id} moved or retired before the fold — "
                    f"read it again",
                    observed_head=None,
                )
            await conn.execute(sa.insert(NOTE_REVISION).values(
                id=revision.id, note_id=revision.note_id, body=revision.body,
                parent_revision_id=revision.parent_revision_id,
                written_at=revision.written_at,
                established_by=revision.established_by,
                instruction_sha256=revision.instruction_sha256,
                model=revision.model,
                citations=list(revision.citations),
                **derived,
            ))
            retired = await conn.execute(
                sa.update(NOTE)
                .where(
                    NOTE.c.id == duplicate_id,
                    NOTE.c.unit == unit,
                    NOTE.c.head_revision_id == duplicate_head,
                    NOTE.c.retired_at.is_(None),
                )
                .values(
                    retired_at=now_ms, replaced_by=survivor_id,
                    retire_reason=NoteSupersedeReason.RETIRED_MERGED,
                )
            )
            if retired.rowcount == 0:
                # Raising inside `begin()` rolls back the survivor's swap and
                # the revision above: the fold is all or nothing.
                raise StaleNoteHeadError(
                    f"note {duplicate_id} moved or retired before the fold — "
                    f"read it again",
                    observed_head=None,
                )
            await self._repoint_proactive_rows(
                conn, survivor_id=survivor_id, duplicate_id=duplicate_id,
                duplicate_head=duplicate_head, revision_id=revision.id,
                now_ms=now_ms, on_reminder_outcome=on_reminder_outcome,
            )
        return revision

    @staticmethod
    async def _repoint_proactive_rows(
        conn: AsyncConnection, *, survivor_id: str, duplicate_id: str,
        duplicate_head: str, revision_id: str, now_ms: int,
        on_reminder_outcome: Callable[[str], None] | None,
    ) -> None:
        """Check both chains for staleness before choosing. Never cancel an in-flight send."""
        # Cancel before re-point, never the reverse: the unique index is not deferrable.
        rows = (await conn.execute(
            sa.select(
                REMINDERS.c.id, REMINDERS.c.state, REMINDERS.c.due_at,
                REMINDERS.c.created_at,
                REMINDERS.c.payload["note_id"].astext.label("note_id"),
                REMINDERS.c.payload["revision_id"].astext.label("revision_id"),
            )
            .where(
                REMINDERS.c.kind == PROACTIVE_KIND,
                REMINDERS.c.state.in_(OPEN_STATES),
                REMINDERS.c.payload["note_id"].astext.in_(
                    (survivor_id, duplicate_id)
                ),
            )
            .with_for_update()
        )).all()
        by_note = {r.note_id: r for r in rows}
        d_row = by_note.get(duplicate_id)
        if d_row is None:
            return
        fired_at = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
        if d_row.state != ReminderState.FIRING.value:
            moved = proactive_row_forwarded_is_moved(
                duplicate_head=duplicate_head,
                duplicate_chain=await SqlNoteStore._chain_by_id(conn, duplicate_id),
                revision_id=d_row.revision_id,
                created_at_ms=int(d_row.created_at.timestamp() * 1000),
                survivor_chain=await SqlNoteStore._chain_pairs(conn, survivor_id),
            )
            if moved:
                result = await conn.execute(_cancel_stmt(
                    d_row.id, d_row.state, CANCELLED_NOTE_MOVED, fired_at,
                ))
                _require_row_changed(
                    result, what=f"cancel reminder {d_row.id} (cancelled_note_moved)",
                )
                log.info(
                    "merge_into: reminder %s cancelled cancelled_note_moved "
                    "— the duplicate's or the survivor's tag path wrote "
                    "after the row was linked", d_row.id,
                )
                if on_reminder_outcome is not None:
                    on_reminder_outcome("moved")
                return
        s_row = by_note.get(survivor_id)
        if s_row is not None and s_row.state != ReminderState.FIRING.value and (
            tag_path_progressed_since_wake(
                head_revision_id=revision_id,
                last_wake_revision_id=s_row.revision_id,
                chain=await SqlNoteStore._chain_by_id(conn, survivor_id),
            )
        ):
            # Eliminate a stale survivor first or its earlier due time could displace
            # the only live reminder.
            result = await conn.execute(_cancel_stmt(
                s_row.id, s_row.state, CANCELLED_NOTE_MOVED, fired_at,
            ))
            _require_row_changed(
                result, what=f"cancel reminder {s_row.id} (cancelled_note_moved)",
            )
            log.info(
                "merge_into: reminder %s cancelled cancelled_note_moved — "
                "the survivor's tag path wrote after its own row was linked",
                s_row.id,
            )
            if on_reminder_outcome is not None:
                on_reminder_outcome("moved")
            s_row = None
        if s_row is None:
            await SqlNoteStore._repoint_row(
                conn, row=d_row, survivor_id=survivor_id,
                revision_id=revision_id, on_reminder_outcome=on_reminder_outcome,
                outcome="repointed",
            )
            return
        keep, drop = _keep_open_row(d_row, s_row)
        if drop.state == ReminderState.FIRING.value:
            # Both sends are in flight. Let the heartbeat settle each row.
            log.info(
                "merge_into: reminders %s and %s both stay firing, "
                "untouched — both were in flight; the heartbeat's own "
                "mark() resolves each", drop.id, keep.id,
            )
            if on_reminder_outcome is not None:
                on_reminder_outcome("skipped_firing_collision")
            return
        # Cancel before repointing because PostgreSQL checks open-note uniqueness per statement.
        result = await conn.execute(_cancel_stmt(
            drop.id, drop.state, CANCELLED_DUPLICATE_NOTE, fired_at,
        ))
        _require_row_changed(
            result, what=f"cancel reminder {drop.id} (cancelled_duplicate_note)",
        )
        log.info(
            "merge_into: reminder %s cancelled cancelled_duplicate_note "
            "— note %s already had an open reminder", drop.id, survivor_id,
        )
        if keep.id == d_row.id:
            await SqlNoteStore._repoint_row(
                conn, row=keep, survivor_id=survivor_id,
                revision_id=revision_id, on_reminder_outcome=on_reminder_outcome,
                outcome="collision_repointed",
            )
        elif on_reminder_outcome is not None:
            on_reminder_outcome("collision_kept_survivor")

    @staticmethod
    async def _chain_by_id(
        conn: AsyncConnection, note_id: str,
    ) -> dict[str, tuple[str | None, str]]:
        """Index parent and writer by revision for ancestry checks."""
        rows = (await conn.execute(
            sa.select(
                NOTE_REVISION.c.id, NOTE_REVISION.c.parent_revision_id,
                NOTE_REVISION.c.established_by,
            ).where(NOTE_REVISION.c.note_id == note_id)
        )).all()
        return {r.id: (r.parent_revision_id, r.established_by) for r in rows}

    @staticmethod
    async def _chain_pairs(
        conn: AsyncConnection, note_id: str,
    ) -> list[tuple[int, str]]:
        """Forwarded survivor checks need write times and authorship only."""
        rows = (await conn.execute(
            sa.select(NOTE_REVISION.c.written_at, NOTE_REVISION.c.established_by)
            .where(NOTE_REVISION.c.note_id == note_id)
        )).all()
        return [(r.written_at, r.established_by) for r in rows]

    @staticmethod
    async def _repoint_row(
        conn: AsyncConnection, *, row: Row[*tuple[Any, ...]], survivor_id: str,
        revision_id: str, on_reminder_outcome: Callable[[str], None] | None,
        outcome: str,
    ) -> None:
        """Translate a concurrent reminder collision into a stale head refusal."""
        try:
            result = await conn.execute(
                _repoint_stmt(row.id, row.state, survivor_id, revision_id)
            )
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) != _PG_UNIQUE_VIOLATION:
                raise
            # FOR UPDATE cannot lock a missing row. A new survivor reminder can
            # therefore collide here and requires a fresh read.
            raise StaleNoteHeadError(
                f"note {survivor_id} gained a new open proactive reminder "
                f"while this fold was re-pointing one onto it — read it "
                f"again",
                observed_head=None,
            ) from exc
        _require_row_changed(result, what=f"re-point reminder {row.id}")
        log.info(
            "merge_into: reminder %s re-pointed to survivor %s (revision %s)",
            row.id, survivor_id, revision_id,
        )
        if on_reminder_outcome is not None:
            on_reminder_outcome(outcome)

    # ---- the create path -----------------------------------

    @staticmethod
    def _head_join() -> sa.Select[Any]:
        """Join only the current revision so reads and searches see the same body."""
        return sa.select(
            NOTE,
            NOTE_REVISION.c.id.label("rev_id"),
            NOTE_REVISION.c.note_id.label("rev_note_id"),
            NOTE_REVISION.c.body,
            NOTE_REVISION.c.parent_revision_id,
            NOTE_REVISION.c.written_at,
            NOTE_REVISION.c.established_by,
            # Project all revision fields to reconstruct the domain object even when a
            # particular renderer ignores them.
            NOTE_REVISION.c.instruction_sha256,
            NOTE_REVISION.c.model,
        ).join_from(
            NOTE, NOTE_REVISION, NOTE.c.head_revision_id == NOTE_REVISION.c.id,
        )
