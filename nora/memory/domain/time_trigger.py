"""The stored time trigger of a choose-moment intention."""

from calendar import monthrange
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from sys import maxsize
from typing import cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nora.domain.reminders import Recurrence, RecurrenceRule, occurrence_at
from nora.domain.ticks import due_tick_of_at


def aware_instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(UTC) if at.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True, slots=True)
class TimeTrigger:
    at: datetime
    zone: str
    recurrence: RecurrenceRule | None = None
    series_anchor: datetime | None = None
    series_offset: int = 0
    #: A repeating look: its first fulfilling delivery ends it, whatever its silent looks.
    stop_after_delivery: bool = False

    def occurrence(self, index: int) -> datetime | None:
        rule = self.recurrence
        if index >= (rule.count if rule else 1):
            return None
        try:
            at = (
                occurrence_at(anchor=self.series_anchor or self.at, rule=rule,
                              index=self.series_offset + index)
                if index and rule else self.at
            )
        except (ValueError, OverflowError):
            return None
        return at if rule is None or rule.until is None or at <= rule.until else None

    def occurrences_around(self, now: datetime) -> tuple[datetime | None, datetime | None]:
        """Find the last elapsed and first future slots without walking a long series."""
        elapsed = self.elapsed(now)
        return self.occurrence(elapsed - 1) if elapsed else None, self.occurrence(elapsed)

    def elapsed(self, now: datetime) -> int:
        """How many slots are at or before `now`."""
        low, high = 0, 1
        while (at := self.occurrence(high)) is not None and at <= now:
            low, high = high + 1, high * 2
        while low < high:
            mid = (low + high) // 2
            if (at := self.occurrence(mid)) is not None and at <= now:
                low = mid + 1
            else:
                high = mid
        return low

    def index_of(self, at: datetime) -> int | None:
        """Which slot `at` is, or None when it is none."""
        index = self.elapsed(at) - 1
        return index if index >= 0 and self.occurrence(index) == at else None

    def due_occurrences(self, tick: int, start: int) -> Iterator[datetime]:
        index = start
        while (at := self.occurrence(index)) is not None:
            if due_tick_of_at(at) > tick:
                return
            yield at
            index += 1


#: The rules that have a day of the month. For the others the start says it all.
_BY_DAY = (Recurrence.MONTHLY, Recurrence.YEARLY)


def decode_time_trigger(value: object) -> TimeTrigger | None:
    """Read the authoritative instant, IANA zone, and optional finite recurrence."""
    if not isinstance(value, Mapping) or value.get("kind") != "time":
        return None
    at, zone = aware_instant(value.get("at")), value.get("zone")
    if at is None or not isinstance(zone, str):
        return None
    try:
        ZoneInfo(zone)
        recurrence = value.get("recurrence")
        if recurrence is None:
            return TimeTrigger(at, zone)
        if not isinstance(recurrence, Mapping):
            return None
        anchor, offset = recurrence.get("anchor"), recurrence.get("offset", 0)
        start, stops = aware_instant(anchor), recurrence.get("stop_after_delivery", False)
        rule = _rule(zone, recurrence)
        if rule.day is None and rule.every in _BY_DAY:
            rule = replace(rule, day=(start or at).astimezone(ZoneInfo(zone)).day)
        if type(offset) is not int or offset < 0 or type(stops) is not bool:
            return None
        if start is None and (anchor is not None or offset):
            return None
        return TimeTrigger(at, zone, rule, start, offset, stops)
    except (ValueError, ZoneInfoNotFoundError):
        return None


def repeats(value: object) -> bool:
    trigger = decode_time_trigger(value)
    return trigger is not None and trigger.recurrence is not None


#: She reads the clock to the minute, and her call takes a moment to arrive.
_JUST_NOW = timedelta(minutes=2)


def starts_anew(value: object, held: object) -> bool:
    """Whether this is a time trigger that does not start at the instant `held` starts at."""
    trigger, base = decode_time_trigger(value), decode_time_trigger(held)
    return trigger is not None and (base is None or trigger.at != base.at)


def missed_field(value: object, now: datetime, held: object = None) -> str | None:
    """Name the leaf that makes a time trigger come due late or never. A revision keeps the start
    of the trigger `held`, however it writes that instant."""
    trigger = decode_time_trigger(value)
    if trigger is None or same_schedule(value, held):
        return None
    if trigger.occurrence(0) is None:
        return "trigger.recurrence.until"
    if not starts_anew(value, held):
        return None
    return "trigger.at" if trigger.at < now - _JUST_NOW else None


#: Where a changed series stands in its own days. Only `continue_series` writes these.
_POSITION = ("anchor", "offset")


def without_position(value: object) -> object:
    """A trigger as a person or Nora can say it: when, where and how often."""
    if not isinstance(value, Mapping) or not isinstance(rule := value.get("recurrence"), Mapping):
        return value
    return {**value, "recurrence": {k: v for k, v in rule.items() if k not in _POSITION}}


def with_day(value: object, held: object = None) -> object:
    """A trigger whose monthly or yearly rule, and no other, says its day of the month. One left
    out is the day `held` has, where the start still falls on it, or else the day it starts on."""
    trigger = decode_time_trigger(value)
    if trigger is None or trigger.recurrence is None:
        return value
    rule = {**cast(Mapping[str, object], cast(Mapping[str, object], value)["recurrence"])}
    said = rule.pop("day", None)
    if day := trigger.recurrence.day:
        rule["day"] = said or _day_held(trigger, held) or day
    return {**cast(Mapping[str, object], value), "recurrence": rule}


def day_unclear(value: object, held: object = None) -> bool:
    """Whether a monthly trigger leaves out its day and starts at the end of a short month, so that
    it may mean that day or the last of every month."""
    trigger = decode_time_trigger(value)
    if trigger is None or trigger.recurrence is None or trigger.recurrence.day == 31 \
            or trigger.recurrence.every is not Recurrence.MONTHLY:
        return False
    rule = cast(Mapping[str, object], cast(Mapping[str, object], value)["recurrence"])
    return rule.get("day") is None and _falls_on(trigger, 31) and _day_held(trigger, held) is None


def _day_held(trigger: TimeTrigger, held: object) -> int | None:
    base = decode_time_trigger(held)
    day = base.recurrence.day if base and base.recurrence else None
    return day if day and _falls_on(trigger, day) else None


def _falls_on(trigger: TimeTrigger, day: int) -> bool:
    """Whether it starts on that day of the month, or on the last of a month without one."""
    start = trigger.at.astimezone(ZoneInfo(trigger.zone))
    return start.day == min(day, monthrange(start.year, start.month)[1])


def same_schedule(value: object, held: object) -> bool:
    """Whether two triggers say the same, whatever offset their instants are written in."""
    value, held = without_position(with_day(value, held)), without_position(with_day(held))
    return (decode_time_trigger(value) or value) == (decode_time_trigger(held) or held)


@dataclass(frozen=True, slots=True)
class Continuation:
    """What a revised series still sends: the days already `due`, then `trigger` from there on."""

    trigger: Mapping[str, object]
    due: tuple[datetime, ...] = ()


def continue_series(
    value: Mapping[str, object], held: object, published: Mapping[datetime, bool], now: datetime,
    said: Collection[date] = (),
) -> Continuation | None:
    """Go on with the series `held` as `value` now writes it, or None where nothing is to come.

    `published` holds the days of `held` that came due, each with whether it is settled; `said`
    the calendar days on which any version of the series was said (`calendar_day`).
    """
    trigger, base = decode_time_trigger(value), decode_time_trigger(held)
    if trigger is None or base is None or base.recurrence is None:
        return Continuation(value)
    rule, settled = trigger.recurrence, sum(published.values())
    if rule is None:
        return None if published.get(trigger.at) else Continuation(value)
    now = max((now, *published))  # the clock may have run on since `now` was read
    slots, resumes = _slots(trigger, rule, base, base.recurrence)
    counted, left = rule.count != maxsize, rule.count
    if counted and (trigger.at == base.at or rule.count == base.recurrence.count):
        left -= settled
    due = tuple(at for at in _unsettled(base, published, now)
                if at >= slots.at and slots.index_of(at) is not None)[:max(left, 0)] \
        if resumes else ()
    index = slots.elapsed(now) if resumes else 0
    while (ahead := slots.occurrence(index)) and calendar_day(slots, ahead) in said:
        index += 1
    if not due and (ahead is None or left <= 0):
        return None
    first, anchor = due[0] if due else cast(datetime, ahead), slots.series_anchor or slots.at
    offset = slots.series_offset + index - len(due)
    written = cast(Mapping[str, object], without_position(value))
    recurrence = {
        **cast(Mapping[str, object], written["recurrence"]), **({"count": left} if counted else {}),
        **({} if (anchor, offset) == (first, 0)
           else {"anchor": anchor.isoformat(), "offset": offset}),
    }
    at = value["at"] if first == trigger.at else first.isoformat()
    return Continuation({**written, "at": at, "recurrence": recurrence}, due)


def calendar_day(trigger: TimeTrigger, at: datetime) -> date | None:
    """The day `at` is said on where the series lives; None for one that can repeat within a day."""
    if trigger.recurrence is None or trigger.recurrence.period_seconds:
        return None
    return at.astimezone(ZoneInfo(trigger.zone)).date()


def _slots(
    trigger: TimeTrigger, rule: RecurrenceRule, base: TimeTrigger, held: RecurrenceRule,
) -> tuple[TimeTrigger, bool]:
    """The days `trigger` has from its start on, and whether it starts at one that `base` had."""
    start = base.series_anchor or base.at
    grid = TimeTrigger(start, base.zone, replace(held, count=maxsize, until=None))
    index = grid.index_of(trigger.at)
    resumes = index is not None or trigger.at == base.at
    if replace(rule, count=held.count, until=held.until) != held:
        index = None  # another step, day or zone counts from where it now starts
    return replace(
        trigger, recurrence=replace(rule, count=maxsize),
        series_anchor=None if index is None else start, series_offset=index or 0,
    ), resumes


def _unsettled(
    base: TimeTrigger, published: Mapping[datetime, bool], now: datetime,
) -> list[datetime]:
    """The elapsed days of `base` that nothing has settled, whether or not the clock saw them."""
    missed = (base.occurrence(index) for index in range(len(published), base.elapsed(now)))
    return sorted([*(at for at, done in published.items() if not done),
                   *(at for at in missed if at is not None)])


def time_trigger_field(value: Mapping[str, object]) -> str | None:
    """Name the leaf that keeps a time trigger from decoding, or None when it decodes."""
    if (trigger := decode_time_trigger(value)) is not None:
        day = trigger.recurrence.day if trigger.recurrence else None
        return None if day is None or _falls_on(trigger, day) else "trigger.recurrence.day"
    if aware_instant(value.get("at")) is None:
        return "trigger.at"
    zone = value.get("zone")
    if not isinstance(zone, str) or not _known_zone(zone):
        return "trigger.zone"
    recurrence = value.get("recurrence")
    if not isinstance(recurrence, Mapping):
        return "trigger.recurrence"
    if "count" not in recurrence and "until" not in recurrence:
        return "trigger.recurrence.count"
    for key in _SOUND:
        alone = {**_SOUND, key: recurrence[key]} if key in recurrence else {
            other: held for other, held in _SOUND.items() if other != key
        }
        try:
            _rule(zone, alone)
        except ValueError:
            return f"trigger.recurrence.{key}"
    if type(recurrence.get("stop_after_delivery", False)) is not bool:
        return "trigger.recurrence.stop_after_delivery"
    if "day" in recurrence:
        try:
            _rule(zone, {**_SOUND, "every": recurrence["every"], "day": recurrence["day"]})
        except ValueError:
            return "trigger.recurrence.day"
    return "trigger.recurrence"


#: A value each recurrence field accepts: a field is at fault when it fails beside these.
_SOUND: dict[str, object] = {
    "every": "daily", "count": 1, "interval": 1, "until": "2099-01-01T00:00:00+00:00",
}


def _known_zone(zone: str) -> bool:
    try:
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        return False
    return True


def _rule(zone: str, value: Mapping) -> RecurrenceRule:
    every, count, interval = value.get("every"), value.get("count"), value.get("interval", 1)
    until, day = value.get("until"), value.get("day") if every in _BY_DAY else None
    end = aware_instant(until)
    if "count" not in value and end is not None:
        count = maxsize  # The stored end date bounds this series.
    if (
        not isinstance(every, str) or type(count) is not int or type(interval) is not int
        or (until is not None and end is None) or type(day) not in (int, type(None))
    ):
        raise ValueError("invalid recurrence")
    return RecurrenceRule(Recurrence(every), zone, count, until=end, interval=interval, day=day)
