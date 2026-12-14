"""Normalize writes to UTC as timestamptz does. Use IDs to break ties independently of insertion
order and reject duplicate creates instead of overwriting. Keep claims and successors atomic
without awaiting and share plan_successor so both stores follow one calendar."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from nora.domain.reminders import (
    ConflictingProactiveActError,
    DuplicateProactiveNoteError,
    DuplicateProactiveSubjectError,
    DuplicateReminderError,
    Reminder,
    ReminderState,
    check_limit,
    ensure_utc,
    normalise_reminder,
    open_proactive_note,
    open_proactive_subject,
    plan_successor,
    proactive_subject,
)
from nora.domain.ticks import due_tick_of_at, tick_of_at


def _order(r: Reminder) -> tuple[datetime, UUID]:
    """Break due-time ties by UUID integer, matching PostgreSQL big-endian byte order."""
    return (r.due_at, r.id)


class FakeReminderStore:

    def __init__(self) -> None:
        self._rows: dict[UUID, Reminder] = {}

    def _put(self, reminder: Reminder) -> None:
        """Centralize UTC normalization for every write."""
        self._rows[reminder.id] = normalise_reminder(reminder)

    async def create(self, reminder: Reminder) -> None:
        if reminder.id in self._rows:
            raise DuplicateReminderError(reminder.id)
        # Enforce one open proactive row per note without awaiting before _put so concurrent creates
        # cannot both pass.
        note_id = open_proactive_note(reminder)
        if note_id is not None and any(
            open_proactive_note(r) == note_id for r in self._rows.values()
        ):
            raise DuplicateProactiveNoteError(note_id)
        # `uq_reminders_proactive_open_subject`, spelled out the same way:
        # one open row per (subject, action, destination).
        subject = open_proactive_subject(reminder)
        if subject is not None and any(
            open_proactive_subject(r) == subject
            and r.platform == reminder.platform
            and r.conversation_id == reminder.conversation_id
            for r in self._rows.values()
        ):
            raise DuplicateProactiveSubjectError(
                subject, reminder.platform, reminder.conversation_id,
            )
        self._put(reminder)

    async def create_many(
        self, reminders: Sequence[Reminder], *, arbitration_key: str | None = None,
        arbitration_rooms: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Check the whole batch before any write so refusals leave no rows. Await-free writes need
        no advisory key, but still enforce cross-room arbitration."""
        if arbitration_rooms:
            room_set = set(arbitration_rooms)
            dests = {(r.platform, r.conversation_id) for r in reminders}
            subjects = {
                s for r in reminders if (s := proactive_subject(r)) is not None
            }
            for r in self._rows.values():
                key = proactive_subject(r)
                if (
                    key is not None and key in subjects
                    and open_proactive_subject(r) is not None
                    and (r.platform, r.conversation_id) in room_set
                    and (r.platform, r.conversation_id) not in dests
                ):
                    raise ConflictingProactiveActError(
                        key, r.platform, r.conversation_id,
                    )
        pending: list[Reminder] = []
        for reminder in reminders:
            if reminder.id in self._rows:
                raise DuplicateReminderError(reminder.id)
            note_id = open_proactive_note(reminder)
            if note_id is not None and any(
                open_proactive_note(r) == note_id
                for r in (*self._rows.values(), *pending)
            ):
                raise DuplicateProactiveNoteError(note_id)
            subject = open_proactive_subject(reminder)
            if subject is not None and any(
                open_proactive_subject(r) == subject
                and r.platform == reminder.platform
                and r.conversation_id == reminder.conversation_id
                for r in (*self._rows.values(), *pending)
            ):
                raise DuplicateProactiveSubjectError(
                    subject, reminder.platform, reminder.conversation_id,
                )
            pending.append(reminder)
        for reminder in pending:
            self._put(reminder)

    async def recent_in(
        self, rooms: Sequence[tuple[str, str]], *, requester_person_id: str,
        since: datetime, limit: int,
    ) -> Sequence[Reminder]:
        cutoff = ensure_utc(since, field="since")
        size = check_limit(limit)
        room_set = set(rooms)
        rows = [
            r for r in self._rows.values()
            if r.requester_person_id == requester_person_id
            and (r.state is ReminderState.FIRING or (r.fired_at or r.created_at) >= cutoff)
            and (r.platform, r.conversation_id) in room_set
        ]
        return sorted(rows, key=lambda r: (
            r.state is ReminderState.FIRING, r.fired_at or r.created_at, r.id,
        ), reverse=True)[:size]

    async def get(self, reminder_id: UUID) -> Reminder | None:
        return self._rows.get(reminder_id)

    async def due(self, *, now: datetime, limit: int) -> Sequence[Reminder]:
        cutoff = ensure_utc(now, field="now")
        size = check_limit(limit)
        # The SQL store's CHECK-bound `due_tick` computed on the way through
        # (`nora.domain.ticks`): `due_tick <= floor(now)`, the same
        # eligibility the column answers.
        tick = tick_of_at(cutoff)
        rows = [r for r in self._rows.values()
                if r.state is ReminderState.PENDING
                and due_tick_of_at(r.due_at) <= tick]
        return sorted(rows, key=_order)[:size]

    async def pending_for(self, conversation_id: str) -> Sequence[Reminder]:
        return sorted(
            (r for r in self._rows.values()
             if r.conversation_id == conversation_id
             and r.state is ReminderState.PENDING),
            key=_order,
        )

    async def all_pending(self, *, limit: int) -> Sequence[Reminder]:
        size = check_limit(limit)
        return sorted(
            (r for r in self._rows.values() if r.state is ReminderState.PENDING),
            key=_order,
        )[:size]

    async def count_pending(self, requester_person_id: str) -> int:
        return sum(1 for r in self._rows.values()
                   if r.requester_person_id == requester_person_id
                   and r.state is ReminderState.PENDING)

    async def pending_of(self, requester_person_id: str) -> Sequence[Reminder]:
        return sorted(
            (r for r in self._rows.values()
             if r.requester_person_id == requester_person_id
             and r.state is ReminderState.PENDING),
            key=_order,
        )

    async def history(
        self, *, requester_person_id: str, since: datetime, limit: int,
    ) -> Sequence[Reminder]:
        cutoff = ensure_utc(since, field="since")
        size = check_limit(limit)
        rows = [
            r for r in self._rows.values()
            if r.requester_person_id == requester_person_id and r.created_at >= cutoff
        ]
        # `ORDER BY created_at, id`, the same tiebreak `due()` has and for
        # the same reason: two rows minted in one millisecond must list in
        # the same order from both stores.
        return sorted(rows, key=lambda r: (r.created_at, r.id))[:size]

    async def claim(self, reminder_id: UUID, *, now: datetime) -> bool:
        """Move only pending rows to firing. Insert successors without awaiting for event-loop
        atomicity. Reject duplicate IDs explicitly because dict assignment would overwrite the
        protected row."""
        row = self._rows.get(reminder_id)
        if row is None or row.state is not ReminderState.PENDING:
            return False
        successor = plan_successor(row, now=now)
        if successor is not None:
            if successor.id in self._rows:
                raise DuplicateReminderError(successor.id)
            self._put(successor)
        self._put(replace(row, state=ReminderState.FIRING))
        return True

    async def mark(
        self, reminder_id: UUID, state: ReminderState, *,
        fired_at: datetime | None = None, outcome: str | None = None,
    ) -> bool:
        stamp = None if fired_at is None else ensure_utc(fired_at, field="fired_at")
        row = self._rows.get(reminder_id)
        if row is None:
            return False
        self._put(replace(
            row, state=state,
            fired_at=stamp if stamp is not None else row.fired_at,
            outcome=outcome if outcome is not None else row.outcome,
        ))
        return True

    async def cancel(self, reminder_id: UUID, *, conversation_id: str) -> bool:
        row = self._rows.get(reminder_id)
        if row is None or row.conversation_id != conversation_id:
            return False
        if row.state is not ReminderState.PENDING:
            return False
        self._put(replace(row, state=ReminderState.CANCELLED, fired_at=datetime.now(UTC)))
        return True

    async def sweep_firing(self, *, now: datetime) -> int:
        stamp = ensure_utc(now, field="now")
        stuck = [r for r in self._rows.values() if r.state is ReminderState.FIRING]
        for r in stuck:
            self._put(replace(
                r, state=ReminderState.FAILED, fired_at=stamp,
                outcome="failed_error",
            ))
        return len(stuck)

    async def aclose(self) -> None:
        return None

    async def delivered_subject(
        self, rooms: Sequence[tuple[str, str]], *,
        requester_person_id: str, subject_kind: str, subject_id: str,
        action: str, limit: int = 5,
    ) -> Sequence[Reminder]:
        room_set = set(rooms)
        rows = [
            r for r in self._rows.values()
            if r.kind == "proactive"
            and r.requester_person_id == requester_person_id
            and r.outcome == "sent"
            and r.state == ReminderState.DONE
            and proactive_subject(r) == (subject_kind, subject_id, action)
            and (r.platform, r.conversation_id) in room_set
        ]
        return sorted(rows, key=lambda r: (-r.created_at.timestamp(), r.id)
                      )[:limit]
