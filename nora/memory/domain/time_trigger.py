"""The stored time trigger of a choose-moment intention."""

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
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

    def due_occurrences(self, tick: int, start: int) -> Iterator[datetime]:
        index = start
        while (at := self.occurrence(index)) is not None:
            if due_tick_of_at(at) > tick:
                return
            yield at
            index += 1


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
        rule = _rule(zone, recurrence)
        anchor, offset = recurrence.get("anchor"), recurrence.get("offset", 0)
        start, stops = aware_instant(anchor), recurrence.get("stop_after_delivery", False)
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
    trigger, base = decode_time_trigger(value), decode_time_trigger(held)
    if trigger is None or trigger == base:
        return None
    if trigger.occurrence(0) is None:
        return "trigger.recurrence.until"
    if not starts_anew(value, held):
        return None
    return "trigger.at" if trigger.at < now - _JUST_NOW else None


@dataclass(frozen=True, slots=True)
class Continuation:
    """What a revised series still sends: the days already `due`, then `trigger` from there on."""

    trigger: Mapping[str, object]
    due: tuple[datetime, ...] = ()


def continue_series(
    value: Mapping[str, object], held: object, published: Mapping[datetime, bool], now: datetime,
) -> Continuation | None:
    """Go on with the series `held` as `value` now writes it, or None where nothing is to come.

    `published` holds the days of `held` that came due, each with whether it is settled.
    """
    trigger, base = decode_time_trigger(value), decode_time_trigger(held)
    if trigger is None or base is None or base.recurrence is None:
        return Continuation(value)
    rule, same_start = trigger.recurrence, trigger.at == base.at
    settled = {at for at, done in published.items() if done}
    if rule is None:
        return None if trigger.at in settled else Continuation(value)
    if not published and not (same_start and base.elapsed(now)):
        return Continuation(value)
    counted = rule.count != maxsize
    left = rule.count
    if counted and (same_start or rule.count == base.recurrence.count):
        left -= len(settled)
    slots = replace(trigger, recurrence=replace(rule, count=maxsize))
    if same_start and _step(rule) == _step(base.recurrence):  # a month's end keeps its day
        slots = replace(slots, series_anchor=base.series_anchor, series_offset=base.series_offset)
    due = _still_due(slots, base, published, now)[:max(left, 0)] if same_start else ()
    index = _first_ahead(slots, base.recurrence, settled, slots.elapsed(now) if same_start else 0)
    ahead = slots.occurrence(index) if left > len(due) else None
    if not due and ahead is None:
        return None
    recurrence = {
        **cast(Mapping[str, object], value["recurrence"]),
        "anchor": (slots.series_anchor or slots.at).isoformat(),
        "offset": slots.series_offset + index - len(due), **({"count": left} if counted else {}),
    }
    first = due[0] if due else cast(datetime, ahead)
    return Continuation({**value, "at": first.isoformat(), "recurrence": recurrence}, due)


def _step(rule: RecurrenceRule) -> tuple[Recurrence, int, str]:
    return rule.every, rule.interval, rule.tz


def _still_due(
    slots: TimeTrigger, base: TimeTrigger, published: Mapping[datetime, bool], now: datetime,
) -> tuple[datetime, ...]:
    """The elapsed days of `base` that nothing has settled and that `slots` has too."""
    waiting = [at for at, done in published.items() if not done]
    waiting += [at for index in range(len(published), base.elapsed(now))
                if (at := base.occurrence(index)) is not None]
    return tuple(at for at in sorted(waiting)
                 if (count := slots.elapsed(at)) and slots.occurrence(count - 1) == at)


def _first_ahead(
    slots: TimeTrigger, base: RecurrenceRule, settled: Collection[datetime], index: int,
) -> int:
    """The first slot from `index` on whose day `base` has not settled at another hour."""
    rule = slots.recurrence
    if rule is None or rule.period_seconds or base.period_seconds:
        return index  # steps shorter than a day may share one
    zone = ZoneInfo(slots.zone)
    days = {at.astimezone(zone).date() for at in settled}
    while (at := slots.occurrence(index)) is not None and at.astimezone(zone).date() in days:
        index += 1
    return index


def time_trigger_field(value: Mapping[str, object]) -> str | None:
    """Name the leaf that keeps a time trigger from decoding, or None when it decodes."""
    if decode_time_trigger(value) is not None:
        return None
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
    until = value.get("until")
    end = aware_instant(until)
    if "count" not in value and end is not None:
        count = maxsize  # The stored end date bounds this series.
    if (
        not isinstance(every, str) or type(count) is not int or type(interval) is not int
        or (until is not None and end is None)
    ):
        raise ValueError("invalid recurrence")
    return RecurrenceRule(Recurrence(every), zone, count, until=end, interval=interval)
