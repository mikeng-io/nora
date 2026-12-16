"""Claim due work and create its recurrence successor atomically because a crash after claiming
must not break the series. cancel matches the conversation too: a uuid carries no scope of its
own, so the store enforces it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.reminders import (
    OPEN_STATES,
    PROACTIVE_KIND,
    ConflictingProactiveActError,
    DuplicateProactiveNoteError,
    DuplicateProactiveSubjectError,
    DuplicateReminderError,
    Recurrence,
    RecurrenceRule,
    Reminder,
    ReminderState,
    Series,
    check_limit,
    ensure_utc,
    normalise_reminder,
    open_proactive_note,
    open_proactive_subject,
    plan_successor,
    proactive_subject,
)
from nora.domain.ticks import due_tick_of_at, tick_of_at
from nora.infra.sql.schema import REMINDERS

# Match only unique violations because check failures also raise IntegrityError but do not
# establish a duplicate.
_PG_UNIQUE_VIOLATION = "23505"


log = logging.getLogger("nora.infra.sql.reminders")


def _row_to_series(r: Row[*tuple[Any, ...]]) -> Series | None:
    """Trust the recurrence discriminator because a constraint keeps all seven fields consistent."""
    if r.recurrence == Recurrence.NONE.value:
        return None
    return Series(
        id=r.series_id,
        anchor_at=r.series_anchor_at,
        occurrence=r.occurrence,
        rule=RecurrenceRule(
            every=Recurrence(r.recurrence),
            tz=r.recurrence_tz,
            count=r.recurrence_count,
            until=r.recurrence_until,
            interval=r.recurrence_interval,
        ),
    )


def _row_to_reminder(r: Row[*tuple[Any, ...]]) -> Reminder:
    """Normalize on read to enforce UTC independently of driver behavior."""
    return normalise_reminder(
        Reminder(
            id=r.id,
            requester_person_id=r.requester_person_id,
            platform=r.platform,
            conversation_id=r.conversation_id,
            conversation_type=r.conversation_type,
            text=r.text,
            created_at=r.created_at,
            due_at=r.due_at,
            state=ReminderState(r.state),
            fired_at=r.fired_at,
            outcome=r.outcome,
            series=_row_to_series(r),
            kind=r.kind,
            payload=r.payload,
        )
    )


def _insert_values(row: Reminder) -> dict[str, Any]:
    """Share insert fields because omitting recurrence on a successor ends the series."""
    series = row.series
    return {
        "id": row.id,
        "requester_person_id": row.requester_person_id,
        "platform": row.platform,
        "conversation_id": row.conversation_id,
        "conversation_type": row.conversation_type,
        "text": row.text,
        "created_at": row.created_at,
        "due_at": row.due_at,
        # The writable eligibility authority (node 18): every writer names
        # the tick its instant means; `ck_reminders_due_tick` binds it.
        "due_tick": due_tick_of_at(row.due_at),
        "state": row.state.value,
        "fired_at": row.fired_at,
        "outcome": row.outcome,
        "recurrence": (
            Recurrence.NONE.value if series is None else series.rule.every.value
        ),
        "recurrence_tz": None if series is None else series.rule.tz,
        "recurrence_count": None if series is None else series.rule.count,
        # 1 rather than None on a one-shot: the column is NOT NULL (it is
        # meaningful on every row, unlike the nullable recurrence fields around
        # it) and 1 is the identity for a step that never repeats.
        "recurrence_interval": 1 if series is None else series.rule.interval,
        "recurrence_until": None if series is None else series.rule.until,
        "series_id": None if series is None else series.id,
        "series_anchor_at": None if series is None else series.anchor_at,
        "occurrence": 0 if series is None else series.occurrence,
        "kind": row.kind,
        "payload": row.payload,
    }


class SqlReminderStore:
    """Satisfies `nora.domain.reminders.ReminderStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(self, reminder: Reminder) -> None:
        """Translate unique violations by key so callers distinguish duplicate ids from occupied
        proactive bookings.
        """
        row = normalise_reminder(reminder)
        try:
            async with self._engine.begin() as conn:
                await self._insert_one(conn, row)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) != _PG_UNIQUE_VIOLATION:
                raise
            raise DuplicateReminderError(row.id) from exc

    async def create_many(
        self, reminders: Sequence[Reminder], *, arbitration_key: str | None = None,
        arbitration_rooms: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Lock the unit before checking and inserting because destination indexes cannot
        prevent cross-room races. Roll back every destination on conflict.
        """
        rows = [normalise_reminder(r) for r in reminders]
        if not rows:
            return
        dests = {(r.platform, r.conversation_id) for r in rows}
        try:
            async with self._engine.begin() as conn:
                if arbitration_key is not None:
                    await conn.execute(
                        sa.text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                        {"k": arbitration_key},
                    )
                if arbitration_rooms:
                    await self._check_act_conflicts(
                        conn, rows, dests, set(arbitration_rooms),
                    )
                for row in rows:
                    await self._insert_one(conn, row)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) != _PG_UNIQUE_VIOLATION:
                raise
            raise DuplicateReminderError(rows[0].id) from exc

    async def _check_act_conflicts(
        self, conn: Any, rows: Sequence[Reminder],
        dests: set[tuple[str, str]], rooms: set[tuple[str, str]],
    ) -> None:
        """Check conflicting rooms under lock because preflight can race another writer."""
        subjects = {
            s for r in rows if (s := proactive_subject(r)) is not None
        }
        if not subjects:
            return
        in_rooms = sa.or_(*(
            sa.and_(REMINDERS.c.platform == p, REMINDERS.c.conversation_id == c)
            for p, c in rooms
        ))
        existing = (await conn.execute(
            sa.select(
                REMINDERS.c.platform, REMINDERS.c.conversation_id,
                REMINDERS.c.payload["subject_kind"].astext.label("sk"),
                REMINDERS.c.payload["subject_id"].astext.label("sid"),
                sa.func.coalesce(
                    REMINDERS.c.payload["action"].astext, "").label("act"),
            ).where(
                REMINDERS.c.kind == PROACTIVE_KIND,
                REMINDERS.c.state.in_(OPEN_STATES),
                in_rooms,
            )
        )).all()
        for row in existing:
            key = (row.sk, row.sid, row.act)
            if key in subjects and (row.platform, row.conversation_id) not in dests:
                raise ConflictingProactiveActError(
                    key, row.platform, row.conversation_id,
                )

    async def _insert_one(self, conn: Any, row: Reminder) -> None:
        """Share conflict classification so batch and single writes enforce identical keys."""
        note_id = open_proactive_note(row)
        subject = open_proactive_subject(row)
        stmt = pg_insert(REMINDERS).values(**_insert_values(row))
        if note_id is not None or subject is not None:
            stmt = stmt.on_conflict_do_nothing()
        result = await conn.execute(stmt)
        if result.rowcount:
            return
        if (
            await conn.execute(
                sa.select(REMINDERS.c.id).where(REMINDERS.c.id == row.id),
            )
        ).first() is not None:
            raise DuplicateReminderError(row.id)
        if note_id is not None and (
            await conn.execute(
                sa.select(REMINDERS.c.id).where(
                    REMINDERS.c.kind == PROACTIVE_KIND,
                    REMINDERS.c.state.in_(OPEN_STATES),
                    REMINDERS.c.payload["note_id"].astext == note_id,
                )
            )
        ).first() is not None:
            raise DuplicateProactiveNoteError(note_id)
        if subject is not None and (
            await conn.execute(
                sa.select(REMINDERS.c.id).where(
                    REMINDERS.c.kind == PROACTIVE_KIND,
                    REMINDERS.c.state.in_(OPEN_STATES),
                    REMINDERS.c.payload["subject_kind"].astext == subject[0],
                    REMINDERS.c.payload["subject_id"].astext == subject[1],
                    sa.func.coalesce(
                        REMINDERS.c.payload["action"].astext, ""
                    ) == subject[2],
                    REMINDERS.c.platform == row.platform,
                    REMINDERS.c.conversation_id == row.conversation_id,
                )
            )
        ).first() is not None:
            raise DuplicateProactiveSubjectError(
                subject, row.platform, row.conversation_id,
            )
        raise DuplicateReminderError(row.id)

    async def get(self, reminder_id: UUID) -> Reminder | None:
        stmt = sa.select(REMINDERS).where(REMINDERS.c.id == reminder_id)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        return None if row is None else _row_to_reminder(row)

    async def due(self, *, now: datetime, limit: int) -> Sequence[Reminder]:
        """Select by tick because rounding up prevents early firing. Preserve requested time and
        id for deterministic ordering.
        """
        stmt = (
            sa.select(REMINDERS)
            .where(
                REMINDERS.c.state == ReminderState.PENDING.value,
                REMINDERS.c.due_tick <= tick_of_at(ensure_utc(now, field="now")),
            )
            .order_by(REMINDERS.c.due_at.asc(), REMINDERS.c.id.asc())
            .limit(check_limit(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return self._decode_due(rows)

    def _decode_due(self, rows: Sequence[Any]) -> list[Reminder]:
        """Log and skip undecodable legacy rows independently."""
        out: list[Reminder] = []
        for row in rows:
            try:
                out.append(_row_to_reminder(row))
            except Exception:
                log.exception(
                    "skipping an undecodable reminder row (id=%s); the rest of "
                    "this tick is unaffected", getattr(row, "id", "?"),
                )
        return out

    async def pending_for(self, conversation_id: str) -> Sequence[Reminder]:
        stmt = (
            sa.select(REMINDERS)
            .where(
                REMINDERS.c.conversation_id == conversation_id,
                REMINDERS.c.state == ReminderState.PENDING.value,
            )
            .order_by(REMINDERS.c.due_at.asc(), REMINDERS.c.id.asc())
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_reminder(r) for r in rows]

    async def all_pending(self, *, limit: int) -> Sequence[Reminder]:
        """Every PENDING row, `due_at` then `id` ascending — the operator's view.

        `idx_reminders_due` (`state, due_at`) serves this exactly as it serves
        `due()`; the only difference is that there is no `due_at <= now`.
        """
        stmt = (
            sa.select(REMINDERS)
            .where(REMINDERS.c.state == ReminderState.PENDING.value)
            .order_by(REMINDERS.c.due_at.asc(), REMINDERS.c.id.asc())
            .limit(check_limit(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_reminder(r) for r in rows]

    async def in_rooms(
        self, rooms: Sequence[tuple[str, str]], *, limit: int,
    ) -> Sequence[Reminder]:
        """Include all states because a reminder can be scheduled and delivered within the same
        window.
        """
        if not rooms:
            return ()
        in_rooms = sa.or_(*(
            sa.and_(REMINDERS.c.platform == p,
                    REMINDERS.c.conversation_id == c)
            for p, c in rooms))
        stmt = (
            sa.select(REMINDERS)
            .where(in_rooms)
            .order_by(REMINDERS.c.due_at.asc(), REMINDERS.c.id.asc())
            .limit(check_limit(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_reminder(r) for r in rows]

    async def count_pending(self, requester_person_id: str) -> int:
        stmt = (
            sa.select(sa.func.count())
            .select_from(REMINDERS)
            .where(
                REMINDERS.c.requester_person_id == requester_person_id,
                REMINDERS.c.state == ReminderState.PENDING.value,
            )
        )
        async with self._engine.connect() as conn:
            total = (await conn.execute(stmt)).scalar_one()
        return int(total)

    async def pending_of(self, requester_person_id: str) -> Sequence[Reminder]:
        stmt = (
            sa.select(REMINDERS)
            .where(
                REMINDERS.c.requester_person_id == requester_person_id,
                REMINDERS.c.state == ReminderState.PENDING.value,
            )
            .order_by(REMINDERS.c.due_at.asc(), REMINDERS.c.id.asc())
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return self._decode_due(rows)

    async def history(
        self, *, requester_person_id: str, since: datetime, limit: int,
    ) -> Sequence[Reminder]:
        """Read every state in creation order. Report and skip malformed records so a single row
        cannot hide the remaining history.
        """
        stmt = (
            sa.select(REMINDERS)
            .where(
                REMINDERS.c.requester_person_id == requester_person_id,
                REMINDERS.c.created_at >= ensure_utc(since, field="since"),
            )
            .order_by(REMINDERS.c.created_at.asc(), REMINDERS.c.id.asc())
            .limit(check_limit(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return self._decode_due(rows)

    async def recent_in(
        self, rooms: Sequence[tuple[str, str]], *, requester_person_id: str,
        since: datetime, limit: int,
    ) -> Sequence[Reminder]:
        """Current executions and recent handled/created rows, scoped before
        the bound; a long-scheduled act must survive its claim."""
        if not rooms:
            return ()
        in_rooms = sa.or_(*(
            sa.and_(REMINDERS.c.platform == p, REMINDERS.c.conversation_id == c)
            for p, c in rooms
        ))
        handled_at = sa.func.coalesce(REMINDERS.c.fired_at, REMINDERS.c.created_at)
        firing = REMINDERS.c.state == ReminderState.FIRING.value
        stmt = (
            sa.select(REMINDERS)
            .where(
                REMINDERS.c.requester_person_id == requester_person_id,
                sa.or_(firing, handled_at >= ensure_utc(since, field="since")),
                in_rooms,
            )
            .order_by(firing.desc(), handled_at.desc(), REMINDERS.c.id.desc())
            .limit(check_limit(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return self._decode_due(rows)

    async def claim(self, reminder_id: UUID, *, now: datetime) -> bool:
        """Only the conditional update decides ownership because a prior read can race
        cancellation. Insert the successor only after a winning row count, in the same
        transaction.
        """
        take = (
            sa.update(REMINDERS)
            .where(
                REMINDERS.c.id == reminder_id,
                REMINDERS.c.state == ReminderState.PENDING.value,
            )
            .values(state=ReminderState.FIRING.value)
        )
        read = sa.select(REMINDERS).where(REMINDERS.c.id == reminder_id)
        async with self._engine.begin() as conn:
            before = (await conn.execute(read)).one_or_none()
            result = await conn.execute(take)
            if not result.rowcount:
                return False
            successor = None if before is None else plan_successor(
                _row_to_reminder(before), now=now,
            )
            if successor is not None:
                await conn.execute(
                    sa.insert(REMINDERS).values(
                        **_insert_values(normalise_reminder(successor)),
                    )
                )
        return True

    async def mark(
        self, reminder_id: UUID, state: ReminderState, *,
        fired_at: datetime | None = None, outcome: str | None = None,
    ) -> bool:
        """False means already resolved. Omit an unspecified fired_at because writing NULL would
        erase a prior stamp.
        """
        values: dict[str, Any] = {"state": state.value}
        if fired_at is not None:
            values["fired_at"] = ensure_utc(fired_at, field="fired_at")
        if outcome is not None:
            values["outcome"] = outcome
        stmt = sa.update(REMINDERS).where(REMINDERS.c.id == reminder_id).values(**values)
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
        return bool(result.rowcount)

    async def cancel(self, reminder_id: UUID, *, conversation_id: str) -> bool:
        stmt = (
            sa.update(REMINDERS)
            .where(
                REMINDERS.c.id == reminder_id,
                REMINDERS.c.conversation_id == conversation_id,
                REMINDERS.c.state == ReminderState.PENDING.value,
            )
            .values(state=ReminderState.CANCELLED.value, fired_at=datetime.now(UTC))
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
        return bool(result.rowcount)

    async def sweep_firing(self, *, now: datetime) -> int:
        """Stamp recovery time because the interrupted process left no other record of when the
        row became terminal. FAILED, never PENDING: a re-queue double-sends past egress.
        """
        stmt = (
            sa.update(REMINDERS)
            .where(REMINDERS.c.state == ReminderState.FIRING.value)
            .values(
                state=ReminderState.FAILED.value,
                fired_at=ensure_utc(now, field="now"),
                outcome="failed_error",
            )
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
        return int(result.rowcount or 0)

    async def aclose(self) -> None:
        await self._engine.dispose()

    async def delivered_subject(
        self, rooms: Sequence[tuple[str, str]], *,
        requester_person_id: str, subject_kind: str, subject_id: str,
        action: str, limit: int = 5,
    ) -> Sequence[Reminder]:
        """Check delivered outcomes within the named rooms. A full page leaves an unproven
        remainder and cannot establish absence.
        """
        if not rooms:
            return ()
        in_rooms = sa.or_(*(
            sa.and_(REMINDERS.c.platform == p, REMINDERS.c.conversation_id == c)
            for p, c in rooms
        ))
        stmt = (
            sa.select(REMINDERS)
            .where(
                REMINDERS.c.kind == PROACTIVE_KIND,
                REMINDERS.c.requester_person_id == requester_person_id,
                REMINDERS.c.outcome == "sent",
                REMINDERS.c.state == ReminderState.DONE.value,
                REMINDERS.c.payload["subject_kind"].astext == subject_kind,
                REMINDERS.c.payload["subject_id"].astext == subject_id,
                sa.func.coalesce(
                    REMINDERS.c.payload["action"].astext, "") == action,
                in_rooms,
            )
            .order_by(REMINDERS.c.created_at.desc(), REMINDERS.c.id.asc())
            .limit(check_limit(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return self._decode_due(rows)
