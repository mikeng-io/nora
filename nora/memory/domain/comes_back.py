"""What comes back at fixed times, such as every Tuesday at seven: as a fact holds it, and when it
comes next (docs/design/cognition/claims.md «The label»)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time
from typing import Final, Literal, NotRequired, TypedDict
from zoneinfo import ZoneInfo

from nora.domain.time_text import read_time
from nora.memory.domain.operation_fields import InvalidFieldError
from nora.memory.domain.time_trigger import TimeTrigger, decode_time_trigger

Every = Literal["daily", "weekly", "monthly", "yearly"]
_STEPS: Final = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}


class RepeatsInput(TypedDict):
    """How often, and one time that it takes place at."""

    every: Every
    at: str
    interval: NotRequired[int]
    until: NotRequired[str]


def read_repeats(raw: Mapping[str, object], zone: ZoneInfo) -> dict[str, object] | None:
    """The times a writer gives; None for none. What cannot be counted goes back to its writer."""
    said = raw.get("repeats")
    if said in (None, "", {}):
        return None
    if not isinstance(said, Mapping) or not {"every", "at"} <= said.keys() <= (
            RepeatsInput.__annotations__.keys()):
        raise InvalidFieldError("repeats")
    every, at = said["every"], read_time(said["at"], zone)
    until = read_time(said["until"], zone, end_of_day=True) if "until" in said else None
    if (at is None or at.year == date.max.year  # its hour here may be past the last day there is
            or not isinstance(every, str) or every not in _STEPS
            or ("until" in said and until is None)):
        raise InvalidFieldError("repeats")
    held: dict[str, object] = {
        "every": every, "at": at.isoformat(), "interval": said.get("interval", 1),
        **({"until": until.isoformat()} if until else {})}
    if _series(held, zone) is None:
        raise InvalidFieldError("repeats")
    return held


def next_time(held: object, now: datetime, zone: ZoneInfo) -> datetime | None:
    """The next time it takes place, the running day included where no hour is known."""
    series = _series(held, zone)
    if series is None:
        return None
    start = series.at.astimezone(zone)
    if start.time() == time.min:
        now = datetime.combine(now.astimezone(start.tzinfo).date(), time.min, start.tzinfo)
        elapsed = series.elapsed(now)
        if elapsed and (today := series.occurrence(elapsed - 1)) == now:
            return today
    return series.occurrences_around(now)[1]


def told(
    held: object, now: datetime, zone: ZoneInfo, ends: datetime | None = None,
) -> str | None:
    """How often it comes back and when next, in words, or that it is over: after its last time or
    once the fact itself `ends`. None where a fact says no times."""
    series = _series(held, zone)
    if series is None or series.recurrence is None:
        return None
    step, every = _STEPS[series.recurrence.every.value], series.recurrence.interval
    often = f"Comes back every {step}" if every == 1 else f"Comes back every {every} {step}s"
    ahead = next_time(held, now, zone)
    if ahead is None or (ends is not None and ahead > ends):
        return f"{often}, and is over"
    local = ahead.astimezone(zone)
    return f"{often}, next on {local:%a %Y-%m-%d}" + (
        f" at {local:%H:%M}" if local.time() != time.min else ", no hour said")


def _series(held: object, zone: ZoneInfo) -> TimeTrigger | None:
    if not isinstance(held, Mapping):
        return None
    rule = {name: held[name] for name in ("every", "interval", "until") if name in held}
    return decode_time_trigger({
        "kind": "time", "at": held.get("at"), "zone": zone.key,
        "recurrence": {**rule, **({} if "until" in rule else {"count": 100_000})}})
