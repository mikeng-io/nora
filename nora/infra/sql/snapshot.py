"""Reconstruct a room without changing the evidence. Supply culture and unit keys from policy
because room ids cannot determine them. Note heads and loop state and reminder payloads remain
current. Media appears as a bare handle such as `[image a3f2c1]`, not its description, because
the description join lives above this layer. Omit cancelled reminders because an unknown
cancellation time could invent a pending turn.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.culture import (
    CultureRevision,
    character_key,
    nora_character_key,
    unit_culture_key,
)
from nora.domain.models import TranscriptRow
from nora.domain.notes import Note, NoteRevision
from nora.domain.reminders import Reminder, ReminderState
from nora.domain.standing import Standing
from nora.infra.sql.migrations_runner import (
    SourceRevisionMismatchError,
    current_revision,
    head_revision,
)
from nora.infra.sql.notes import _row_to_note, _row_to_revision
from nora.infra.sql.record_store import transcript_row, transcript_select
from nora.infra.sql.reminders import _row_to_reminder
from nora.infra.sql.schema import (
    CULTURE_REVISION,
    LESSON,
    LESSON_REVISION,
    MESSAGES,
    NOTE,
    NOTE_REVISION,
    REMINDERS,
)
from nora.infra.sql.standing import SqlStandingStore

__all__ = ["Snapshot", "snapshot"]

#: Check SQLSTATE through the wrapped driver because both PostgreSQL drivers report missing
#: schema objects this way.
_MISSING_SCHEMA_SQLSTATES = frozenset({"42703", "42P01"})


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Label reconstructed state with room and instant so snapshots from different contexts
    remain distinguishable.
    """

    platform: str
    conversation_id: str
    #: The instant reconstructed, epoch ms. Every field below is «at or before»
    #: this — inclusive, because a fold or a message landing exactly here is
    #: part of what she knew here.
    before_ms: int

    #: Return messages oldest first because renderers expect chronological conversation.
    transcript: tuple[TranscriptRow, ...]

    #: The position she held, or `None` if no fold had happened here yet. The
    #: cold start, the same meaning `last_folded_row_id is null` carries.
    standing: Standing | None

    #: The culture account current at `before_ms`, or `None`.
    culture: CultureRevision | None

    #: Keep the notebook's oldest-first order so replay does not suggest a change. Pair notes
    #: with historical bodies because today's head may point to a later revision.
    notes: tuple[tuple[Note, NoteRevision], ...]

    #: Clear later resolutions to show what was pending. Omit cancelled rows because
    #: cancellation time may be unknown.
    reminders: tuple[Reminder, ...]

    #: The UNIT's own account as it stood at `before_ms` (`unit_culture_key`),
    #: what `<unit_culture>` renders in every room of the unit; `None` when it
    #: had none. Read as the room's account is, by `written_at`.
    unit_culture: CultureRevision | None = None

    #: Preserve request order and omit people without an account at the requested instant.
    characters: tuple[tuple[str, CultureRevision], ...] = ()

    #: Her own account in this unit as it stood at `before_ms`
    #: (`nora_character_key(unit)`), what `<self>` renders; `None` when it had
    #: none.
    nora_account: CultureRevision | None = None

    #: Her active lessons in this unit as they stood at `before_ms`, oldest
    #: first, what `<lessons>` renders: each lesson's
    #: revision current at the instant, kept when that revision is active.
    lessons: tuple[str, ...] = ()


async def snapshot(
    engine: AsyncEngine,
    *,
    platform: str,
    conversation_id: str,
    culture_key: str,
    unit: str,
    before_ms: int,
    transcript_limit: int | None = None,
    person_ids: Sequence[str] = (),
) -> Snapshot:
    """Reconstruct all known state through the supplied instant. Leave history uncapped by
    default because a silent cut would change what the room knew.
    """
    try:
        transcript = await _transcript(
            engine, platform=platform, conversation_id=conversation_id,
            before_ms=before_ms, limit=transcript_limit,
        )
        # Bind the store explicitly because caller analysis cannot resolve chained constructor
        # calls.
        standing_store = SqlStandingStore(engine)
        standing = await standing_store.read_as_of(
            platform=platform, conversation_id=conversation_id, before_ms=before_ms,
        )
        culture = await _culture(engine, culture_key=culture_key, before_ms=before_ms)
        unit_culture = await _culture(
            engine, culture_key=unit_culture_key(unit), before_ms=before_ms,
        )
        nora_account = await _culture(
            engine, culture_key=nora_character_key(unit), before_ms=before_ms,
        )
        characters: list[tuple[str, CultureRevision]] = []
        for person_id in person_ids:
            account = await _culture(
                engine, culture_key=character_key(unit, person_id), before_ms=before_ms,
            )
            if account is not None:
                characters.append((person_id, account))
        lessons = await _lessons(engine, unit=unit, before_ms=before_ms)
        notes = await _notes(engine, unit=unit, before_ms=before_ms)
        reminders = await _reminders(
            engine, platform=platform, conversation_id=conversation_id,
            before_ms=before_ms,
        )
    except sa.exc.DBAPIError as exc:
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if sqlstate not in _MISSING_SCHEMA_SQLSTATES:
            raise
        source_rev = current_revision(
            engine.url.render_as_string(hide_password=False)
        )
        raise SourceRevisionMismatchError(
            f"source at {source_rev!r}, branch at {head_revision()!r}: a "
            f"read hit a missing column or table (SQLSTATE {sqlstate}) — "
            "the source predates a migration this checkout has. Refresh "
            "the source (`make eval-source`) or run on a branch at the "
            "source's head."
        ) from exc
    return Snapshot(
        platform=platform,
        conversation_id=conversation_id,
        before_ms=before_ms,
        transcript=transcript,
        standing=standing,
        culture=culture,
        notes=notes,
        reminders=reminders,
        unit_culture=unit_culture,
        characters=tuple(characters),
        nora_account=nora_account,
        lessons=lessons,
    )


async def _lessons(engine: AsyncEngine, *, unit: str, before_ms: int) -> tuple[str, ...]:
    """Select each lesson's latest revision by the cutoff before filtering for active state."""
    rev = LESSON_REVISION
    current = (
        sa.select(rev.c.lesson_id, sa.func.max(rev.c.seq).label("seq"))
        .where(rev.c.written_at <= before_ms)
        .group_by(rev.c.lesson_id)
        .subquery()
    )
    stmt = (
        sa.select(rev.c.body)
        .select_from(
            LESSON.join(current, current.c.lesson_id == LESSON.c.id)
            .join(rev, sa.and_(rev.c.lesson_id == current.c.lesson_id,
                               rev.c.seq == current.c.seq))
        )
        .where(LESSON.c.unit == unit, rev.c.state == "active")
        .order_by(LESSON.c.created_at, LESSON.c.id)
    )
    async with engine.connect() as conn:
        return tuple(r.body for r in (await conn.execute(stmt)).all())


async def _transcript(
    engine: AsyncEngine,
    *,
    platform: str,
    conversation_id: str,
    before_ms: int,
    limit: int | None,
) -> tuple[TranscriptRow, ...]:
    """Filter by platform as well as room because networks can reuse conversation ids."""
    # `SqlRecordStore`'s own select and mapping, so an edit folds here as it
    # does on every live read — bounded AS OF the instant: a message or edit
    # sent or received after `before_ms` had not reached the room yet.
    select = transcript_select(edits_before=before_ms, known_before=before_ms)
    where = (
        MESSAGES.c.platform == platform,
        MESSAGES.c.conversation_id == conversation_id,
        MESSAGES.c.ts <= before_ms,
    )
    if limit is not None:
        if limit <= 0:
            return ()
        # Limit newest first, then reverse because an ascending limit would discard the most
        # recent conversation.
        stmt = (
            select.where(*where)
            .order_by(MESSAGES.c.ts.desc(), MESSAGES.c.id.desc())
            .limit(limit)
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(transcript_row(r) for r in reversed(rows))

    stmt = (
        select.where(*where)
        .order_by(MESSAGES.c.ts.asc(), MESSAGES.c.id.asc())
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    return tuple(transcript_row(r) for r in rows)


async def _culture(
    engine: AsyncEngine, *, culture_key: str, before_ms: int
) -> CultureRevision | None:
    """Break same-millisecond revision ties deterministically. None means no account yet."""
    stmt = (
        sa.select(CULTURE_REVISION)
        .where(
            CULTURE_REVISION.c.culture_key == culture_key,
            CULTURE_REVISION.c.written_at <= before_ms,
        )
        .order_by(
            CULTURE_REVISION.c.written_at.desc(), CULTURE_REVISION.c.id.desc()
        )
        .limit(1)
    )
    async with engine.connect() as conn:
        row = (await conn.execute(stmt)).one_or_none()
    if row is None:
        return None
    return CultureRevision(
        id=row.id,
        culture_key=row.culture_key,
        body=row.body,
        written_at=row.written_at,
        established_by=row.established_by,
        parent_revision_id=row.parent_revision_id,
        instruction_sha256=row.instruction_sha256,
        model=row.model,
    )


async def _notes(
    engine: AsyncEngine, *, unit: str, before_ms: int
) -> tuple[tuple[Note, NoteRevision], ...]:
    """Check creation, retirement and revision time because current heads miss retired notes."""
    visible = (
        sa.select(NOTE)
        .where(
            NOTE.c.unit == unit,
            NOTE.c.created_at <= before_ms,
            sa.or_(
                NOTE.c.retired_at.is_(None),
                NOTE.c.retired_at > before_ms,
            ),
        )
        .order_by(NOTE.c.created_at.asc(), NOTE.c.id.asc())
    )
    out: list[tuple[Note, NoteRevision]] = []
    async with engine.connect() as conn:
        note_rows = (await conn.execute(visible)).all()
        for note_row in note_rows:
            revision_row = (await conn.execute(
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
                .where(
                    NOTE_REVISION.c.note_id == note_row.id,
                    NOTE_REVISION.c.written_at <= before_ms,
                )
                .order_by(
                    NOTE_REVISION.c.written_at.desc(), NOTE_REVISION.c.id.desc()
                )
                .limit(1)
            )).one_or_none()
            if revision_row is None:
                continue
            out.append((
                _as_of_note(note_row, before_ms=before_ms),
                _row_to_revision(revision_row),
            ))
    return tuple(out)


async def _reminders(
    engine: AsyncEngine, *, platform: str, conversation_id: str, before_ms: int
) -> tuple[Reminder, ...]:
    """Use fired_at for the cutoff because today's state can reflect a later resolution."""
    instant = datetime.fromtimestamp(before_ms / 1000, tz=UTC)
    stmt = (
        sa.select(REMINDERS)
        .where(
            REMINDERS.c.platform == platform,
            REMINDERS.c.conversation_id == conversation_id,
            REMINDERS.c.created_at <= instant,
            REMINDERS.c.state != ReminderState.CANCELLED.value,
            # Outstanding AT the instant: either never stamped, or stamped
            # after it. A stamp at or before it means the row had already
            # been dealt with and was not in the queue she was looking at.
            sa.or_(
                REMINDERS.c.fired_at.is_(None),
                REMINDERS.c.fired_at > instant,
            ),
        )
        .order_by(REMINDERS.c.created_at.asc(), REMINDERS.c.id.asc())
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    return tuple(_as_of_reminder(_row_to_reminder(row)) for row in rows)


def _as_of_reminder(reminder: Reminder) -> Reminder:
    """Clear future outcomes and timestamps together so pending rows reveal no resolution."""
    if (
        reminder.state is ReminderState.PENDING
        and reminder.fired_at is None
        and reminder.outcome is None
    ):
        return reminder
    return replace(
        reminder, state=ReminderState.PENDING, fired_at=None, outcome=None,
    )


def _as_of_note(note_row: Any, *, before_ms: int) -> Note:
    """Clear all three fields because a replacement without a retirement is invalid."""
    note = _row_to_note(note_row)
    if note.retired_at is None or note.retired_at <= before_ms:
        return note
    return replace(
        note, retired_at=None, replaced_by=None, retire_reason=None,
    )
