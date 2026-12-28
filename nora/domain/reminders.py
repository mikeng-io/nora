"""Store deferred requests in the requester's own words. Require UTC-aware datetimes in both
directions because PostgreSQL normalizes offsets while in-memory storage can retain them. Equal
instants with different offsets would render different clock times.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class NaiveDatetimeError(ValueError):
    """Reject naive datetimes because choosing a timezone would invent the requested instant."""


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
