"""The stored time trigger of a choose-moment intention."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from sys import maxsize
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
        low, high = 0, 1
        while (at := self.occurrence(high)) is not None and at <= now:
            low, high = high + 1, high * 2
        while low < high:
            mid = (low + high) // 2
            if (at := self.occurrence(mid)) is not None and at <= now:
                low = mid + 1
            else:
                high = mid
        return self.occurrence(low - 1) if low else None, self.occurrence(low)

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
