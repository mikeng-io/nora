"""Store deferred requests in the requester's own words. Require UTC-aware datetimes in both
directions because PostgreSQL normalizes offsets while in-memory storage can retain them. Equal
instants with different offsets would render different clock times.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Protocol, runtime_checkable
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nora.domain.errors import NoraError


class NaiveDatetimeError(ValueError):
    """Reject naive datetimes because choosing a timezone would invent the requested instant."""


class DuplicateReminderError(NoraError):
    """Normalize duplicate ids to one error so neither store can silently overwrite a reminder."""

    def __init__(self, reminder_id: UUID) -> None:
        super().__init__(f"reminder {reminder_id} already exists")
        self.reminder_id = reminder_id


#: Keep the proactive kind in domain because storage enforces uniqueness without importing
#: application code.
PROACTIVE_KIND = "proactive"

#: The states in which a proactive row is still going to be said, or is being
#: said now. A note may have at most ONE proactive row in them.
OPEN_STATES: frozenset[str] = frozenset({"pending", "firing"})

#: Cancel duplicates on merge because forwarding both rows would target the same survivor.
CANCELLED_DUPLICATE_NOTE = "cancelled_duplicate_note"

#: Cancel before forwarding if the survivor's tag path advanced after booking. Keep the label
#: here because the store cannot import the application.
CANCELLED_NOTE_MOVED = "cancelled_note_moved"


def open_proactive_note(row: Reminder) -> str | None:
    """Resolve the note held by an open proactive row, or None. Enforce uniqueness at insertion
    because concurrent schedulers can choose the same note.
    """
    if row.kind != PROACTIVE_KIND or row.state.value not in OPEN_STATES:
        return None
    note_id = (row.payload or {}).get("note_id")
    return note_id if isinstance(note_id, str) and note_id else None


class DuplicateProactiveNoteError(NoraError):
    """Reject a second open proactive booking for one note. Keep check and insert indivisible
    across stores.
    """

    def __init__(self, note_id: str) -> None:
        super().__init__(f"note {note_id} already has an open proactive reminder")
        self.note_id = note_id


def open_proactive_subject(row: Reminder) -> tuple[str, str, str] | None:
    """Return the resolved subject and action or None for an unresolved row, which has no
    conflict key. Enforce one open act per subject, action and destination at insert.
    """
    if row.kind != PROACTIVE_KIND or row.state.value not in OPEN_STATES:
        return None
    return proactive_subject(row)


def proactive_subject(row: Reminder) -> tuple[str, str, str] | None:
    """Include closed proactive rows so fire-time checks can recognize already delivered acts."""
    if row.kind != PROACTIVE_KIND:
        return None
    payload = row.payload or {}
    kind = payload.get("subject_kind")
    sid = payload.get("subject_id")
    if not isinstance(kind, str) or not kind or not isinstance(sid, str) or not sid:
        return None
    action = payload.get("action")
    return (kind, sid, action if isinstance(action, str) else "")


class ConflictingProactiveActError(NoraError):
    """Reject an existing act at an undeclared destination under lock because preflight can race
    another booking.
    """

    def __init__(
        self, subject: tuple[str, str, str], platform: str, conversation_id: str,
    ) -> None:
        super().__init__(
            f"act {subject} already pending at {platform}:{conversation_id}"
        )
        self.subject = subject
        self.platform = platform
        self.conversation_id = conversation_id


class DuplicateProactiveSubjectError(NoraError):
    """Enforce one open booking per subject, action and destination atomically."""

    def __init__(
        self, subject: tuple[str, str, str], platform: str, conversation_id: str
    ) -> None:
        kind, sid, action = subject
        super().__init__(
            f"{kind}:{sid} already has an open proactive "
            f"{action or 'act'} for {platform}:{conversation_id}"
        )
        self.subject = subject


class UnknownRecurrenceZoneError(ValueError):
    """Reject unknown zones because a fallback cannot preserve the requester's local clock
    through offset changes.
    """


class ReminderState(StrEnum):
    PENDING = "pending"
    FIRING = "firing"
    DONE = "done"
    CANCELLED = "cancelled"
    FAILED = "failed"


class Recurrence(StrEnum):
    """NONE represents a one-shot request. Each recurrence unit must round-trip through
    scheduling, storage and tool arguments.
    """

    NONE = "none"
    # SUB-DAY. These two are DURATIONS, not calendar steps —
    # see `occurrence_at`, where they take a different branch on purpose.
    MINUTELY = "minutely"
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"


# Sub-day steps preserve elapsed seconds across daylight changes. Daily and longer rules
# preserve local time.
UNIT_SECONDS: dict[Recurrence, int] = {
    Recurrence.MINUTELY: 60,
    Recurrence.HOURLY: 3600,
}

# Derived, never hand-listed beside the table above: two collections that must
# agree can drift. One definition, one source.
DURATION_UNITS: frozenset[Recurrence] = frozenset(UNIT_SECONDS)

# Reject intervals shorter than a heartbeat because undeliverable occurrences would accumulate
# and fire in bursts.
MIN_PERIOD_SECONDS = 60

# Bound the multiplier because large calendar steps overflow Python's representable years.
MAX_INTERVAL = 1000


@dataclass(frozen=True, slots=True)
class RecurrenceRule:
    """A recurrence names its local clock and requires a finite count so an unlimited series
    cannot be represented.
    """

    every: Recurrence
    tz: str
    count: int
    until: datetime | None = None
    # An interval of one selects every unit.
    interval: int = 1
    #: The day of a monthly or yearly rule: in a shorter month its last. None: the anchor's.
    day: int | None = None

    def __post_init__(self) -> None:
        if self.every is Recurrence.NONE:
            raise ValueError(
                "a RecurrenceRule is never NONE — a one-shot reminder carries "
                "`series=None` instead, so the two states cannot both exist"
            )
        if self.count < 1:
            raise ValueError(f"count must be >= 1; got {self.count}")
        if not 1 <= self.interval <= MAX_INTERVAL:
            raise ValueError(
                f"interval must be between 1 and {MAX_INTERVAL}; "
                f"got {self.interval}"
            )
        if self.day is not None and (
            self.every not in (Recurrence.MONTHLY, Recurrence.YEARLY) or not 1 <= self.day <= 31
        ):
            raise ValueError(f"day {self.day} does not fit a {self.every.value} rule")
        # Enforce the floor at construction because a background firing failure cannot inform
        # the requester.
        period = self.period_seconds
        if period is not None and period < MIN_PERIOD_SECONDS:
            raise ValueError(
                f"a recurrence may not repeat faster than every "
                f"{MIN_PERIOD_SECONDS}s (the heartbeat tick); "
                f"{self.every.value} x {self.interval} is {period}s"
            )

        try:
            ZoneInfo(self.tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise UnknownRecurrenceZoneError(
                f"unknown recurrence timezone {self.tz!r}; a recurrence keeps a "
                "LOCAL wall clock and cannot guess one"
            ) from exc
        if self.until is not None and self.until.utcoffset() is None:
            raise NaiveDatetimeError(
                f"until must be timezone-aware; got naive {self.until!r}."
            )

    @property
    def period_seconds(self) -> int | None:
        """Return None for calendar steps. They are coarser than sub-day rules and must never be
        treated as zero seconds.
        """
        unit = UNIT_SECONDS.get(self.every)
        return None if unit is None else unit * self.interval


@dataclass(frozen=True, slots=True)
class Series:
    """Compute every occurrence from the original anchor because stepping from a clamped
    February date permanently shifts later months.
    """

    id: UUID
    anchor_at: datetime
    occurrence: int
    rule: RecurrenceRule

    def __post_init__(self) -> None:
        if self.occurrence < 0:
            raise ValueError(f"occurrence must be >= 0; got {self.occurrence}")
        if self.occurrence >= self.rule.count:
            raise ValueError(
                f"occurrence {self.occurrence} is past the series' own bound of "
                f"{self.rule.count} — a row outside its series cannot exist"
            )


@dataclass(frozen=True, slots=True)
class ReminderCaps:
    """Supply deployment caps and timezone through the domain because agents cannot import
    configuration.
    """

    max_pending_per_requester: int = 20
    min_lead_seconds: int = 120
    # Match the deployed default because offline evaluation constructs the registry without
    # explicit caps.
    max_horizon_days: int = 365
    # A series occupies only one pending slot, so bound its lifetime separately to prevent
    # indefinite work.
    max_occurrences_per_series: int = 60
    # Store the zone name because a fixed offset cannot follow seasonal changes.
    timezone: str = "Asia/Hong_Kong"
    # Limit room load separately from heartbeat capacity. A 300-second floor permits twelve
    # firings per hour.
    min_interval_seconds: int = 300

@dataclass(frozen=True, slots=True)
class Reminder:
    id: UUID
    requester_person_id: str
    platform: str
    conversation_id: str
    conversation_type: str
    text: str
    created_at: datetime
    due_at: datetime
    state: ReminderState
    fired_at: datetime | None
    outcome: str | None
    # None means one-shot. The constructor and database both require recurrence fields to be set
    # together.
    series: Series | None = None
    # Keep kind-specific payloads opaque so scheduling stays independent of delivery behavior.
    kind: str = "reminder"
    payload: Mapping[str, str] | None = None


def ensure_utc(value: datetime, *, field: str) -> datetime:
    """The port's datetime rule, in one place. Raises on a naive input."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetimeError(
            f"{field} must be timezone-aware; got naive {value!r}. "
            "Reminders store instants, and a naive datetime names none."
        )
    return value.astimezone(UTC)


def normalise_reminder(reminder: Reminder) -> Reminder:
    """Normalize every datetime including the anchor because one guessed zone shifts every
    future occurrence.
    """
    series = reminder.series
    if series is not None:
        rule = series.rule
        series = replace(
            series,
            anchor_at=ensure_utc(series.anchor_at, field="series.anchor_at"),
            rule=(
                rule if rule.until is None
                else replace(rule, until=ensure_utc(rule.until, field="until"))
            ),
        )
    return replace(
        reminder,
        created_at=ensure_utc(reminder.created_at, field="created_at"),
        due_at=ensure_utc(reminder.due_at, field="due_at"),
        fired_at=(
            None if reminder.fired_at is None
            else ensure_utc(reminder.fired_at, field="fired_at")
        ),
        series=series,
    )


def _add_months(day: date, months: int, on: int | None = None) -> date:
    """Clamp to month end so short months still get an occurrence."""
    # Safe only because callers step from the series anchor, never the previous occurrence.
    total = (day.year * 12 + day.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    first_of_next = (
        date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    )
    last = (first_of_next - timedelta(days=1)).day
    return date(year, month, min(on or day.day, last))


def occurrence_at(*, anchor: datetime, rule: RecurrenceRule, index: int) -> datetime:
    """Count from zero. Step calendar rules locally before converting to UTC to preserve wall
    time. Use fold=0 so gaps fire late and repeated hours fire once at the earlier instant.
    """
    # Step durations in UTC because wall-clock transitions would skip or repeat elapsed
    # intervals.
    period = rule.period_seconds
    if period is not None:
        return anchor + timedelta(seconds=period * index)
    zone = ZoneInfo(rule.tz)
    local = anchor.astimezone(zone)
    step = rule.interval * index
    if rule.every is Recurrence.DAILY:
        target = local.date() + timedelta(days=step)
    elif rule.every is Recurrence.WEEKLY:
        target = local.date() + timedelta(weeks=step)
    elif rule.every is Recurrence.MONTHLY:
        target = _add_months(local.date(), step, rule.day)
    elif rule.every is Recurrence.YEARLY:
        target = _add_months(local.date(), 12 * step, rule.day)
    else:  # pragma: no cover - RecurrenceRule refuses NONE at construction
        raise ValueError(f"unsupported recurrence {rule.every!r}")
    return datetime.combine(target, local.time()).replace(tzinfo=zone).astimezone(UTC)


def _floor_index(*, anchor: datetime, rule: RecurrenceRule, now: datetime) -> int:
    """Round down because overshooting silently consumes occurrences."""
    # Clamp at zero because a future anchor has no negative occurrence.
    period = rule.period_seconds
    if period is not None:
        return max(0, int((now - anchor).total_seconds()) // period)
    zone = ZoneInfo(rule.tz)
    a = anchor.astimezone(zone)
    n = now.astimezone(zone)
    if rule.every is Recurrence.DAILY:
        return (n.date() - a.date()).days // rule.interval
    if rule.every is Recurrence.WEEKLY:
        return ((n.date() - a.date()).days // 7) // rule.interval
    if rule.every is Recurrence.MONTHLY:
        return ((n.year - a.year) * 12 + (n.month - a.month)) // rule.interval
    return (n.year - a.year) // rule.interval


# Bound correction steps so an inaccurate floor cannot monopolize the heartbeat.
_MAX_CATCHUP_WALK = 8


def plan_successor(reminder: Reminder, *, now: datetime) -> Reminder | None:
    """Resume strictly after now to avoid replay bursts. Skips consume slots and series plus
    index determine a stable retry id. None ends the series or marks a one-shot.
    """
    series = reminder.series
    if series is None:
        return None
    rule = series.rule
    now = ensure_utc(now, field="now")
    anchor = ensure_utc(series.anchor_at, field="series.anchor_at")
    index = max(
        series.occurrence + 1,
        _floor_index(anchor=anchor, rule=rule, now=now),
    )
    for _ in range(_MAX_CATCHUP_WALK):
        if index >= rule.count:
            return None
        due_at = occurrence_at(anchor=anchor, rule=rule, index=index)
        if rule.until is not None and due_at > rule.until:
            return None
        if due_at > now:
            break
        index += 1
    else:
        # End the series on exhausted correction because an endless search stalls every
        # heartbeat.
        return None
    return replace(
        reminder,
        id=uuid.uuid5(series.id, str(index)),
        due_at=due_at,
        state=ReminderState.PENDING,
        fired_at=None,
        outcome=None,
        series=replace(series, occurrence=index),
    )


def check_limit(limit: int) -> int:
    """Reject nonpositive batch sizes because SQL and Python disagree on negative limits."""
    if limit < 1:
        raise ValueError(f"limit must be >= 1; got {limit}")
    return limit


@runtime_checkable
class ReminderStore(Protocol):
    async def create(self, reminder: Reminder) -> None:
        """Reject duplicate ids and occupied proactive keys because overwriting would silently
        discard a request.
        """
        ...

    async def create_many(
        self, reminders: Sequence[Reminder], *, arbitration_key: str | None = None,
        arbitration_rooms: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Insert all destinations atomically because a refused batch must leave no orphaned
        reminders. arbitration_key takes a transaction-scoped advisory lock so check-and-insert
        cannot interleave across processes; None skips the lock.
        """
        ...

    async def get(self, reminder_id: UUID) -> Reminder | None:
        """Read by id because due() excludes every terminal state and cannot prove that an
        interrupted firing ended in failure.
        """
        ...

    async def delivered_subject(
        self, rooms: Sequence[tuple[str, str]], *,
        requester_person_id: str, subject_kind: str, subject_id: str,
        action: str, limit: int = 5,
    ) -> Sequence[Reminder]:
        """Check sent outcomes for this subject and action across the unit's rooms. A full page
        cannot prove absence.
        """
        ...
    async def due(self, *, now: datetime, limit: int) -> Sequence[Reminder]:
        """Select pending rows eligible by tick with an aware clock and positive batch size.
        Order by due_at then id: due_at alone leaves ties to physical order, so with a limit
        the batch membership would be unspecified."""
        ...

    async def pending_for(self, conversation_id: str) -> Sequence[Reminder]:
        """That conversation's PENDING rows, ordered like `due()`: `due_at`
        then `id`."""
        ...

    async def all_pending(self, *, limit: int) -> Sequence[Reminder]:
        """List pending rows across conversations in due order because operators may not know
        the destination.
        """
        ...

    async def count_pending(self, requester_person_id: str) -> int: ...

    async def pending_of(self, requester_person_id: str) -> Sequence[Reminder]:
        """Return one requester's pending rows in due order for quota and duplicate checks."""
        ...

    async def history(
        self, *, requester_person_id: str, since: datetime, limit: int,
    ) -> Sequence[Reminder]:
        """Include all states created since the cutoff because completed acts also inform the
        requester's history.
        """
        ...

    async def recent_in(
        self, rooms: Sequence[tuple[str, str]], *, requester_person_id: str,
        since: datetime, limit: int,
    ) -> Sequence[Reminder]:
        """Include all firing rows and recently handled rows. Scope by room before limiting so
        unrelated activity cannot hide executions.
        """
        ...

    async def claim(self, reminder_id: UUID, *, now: datetime) -> bool:
        """Claim and create the successor atomically before delivery because a crash mid-turn
        would otherwise end the series. False leaves both row and series untouched. The state
        predicate is in the statement so a cancel landing after due() wins.
        """
        ...

    async def mark(
        self, reminder_id: UUID, state: ReminderState, *,
        fired_at: datetime | None = None, outcome: str | None = None,
    ) -> bool:
        """Finish an already claimed row by id without a state predicate. False means already
        resolved. Store supplied aware firing times in UTC.
        """
        ...

    async def cancel(self, reminder_id: UUID, *, conversation_id: str) -> bool:
        """Scope cancellation because a UUID carries no scope. Cancelling the pending occurrence
        ends the series because only a claim creates a successor. The cancellation stamp proves
        handling alone.
        """
        ...

    async def sweep_firing(self, *, now: datetime) -> int:
        """Fail interrupted deliveries at boot because replay could duplicate a send. Use the
        supplied instant across stores.
        """
        ...

    async def aclose(self) -> None: ...
