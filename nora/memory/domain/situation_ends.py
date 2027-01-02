"""When an old situation that was given no end was over. Unsure is no end."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Literal

#: A day is clearly past once this many whole days lie after it, whatever the zone.
CLEARLY_PAST = timedelta(days=2)
#: A one-off exchange is left alone until it is this old.
EXCHANGE_AGE = timedelta(days=30)
#: A date further before the day it was told on than this is a memory of something, not its end.
_TOLD_WITHIN = timedelta(days=366)

Kept = Literal[
    "open", "still to come", "too recent", "no day in its words", "not answered",
]
Why = Literal["its day has passed", "a one-off exchange"]


@dataclass(frozen=True, slots=True)
class OpenSituation:
    unit: str
    id: str
    text: str
    #: When it was held true, which is when it was told or happened.
    told_at: datetime
    valid_from: datetime | None
    #: Who may read it. Only situations with the same one are asked about together.
    audience: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class SituationEnd:
    unit: str
    id: str
    valid_to: datetime
    why: Why


def end_of(
    held: OpenSituation, said: Mapping[str, object] | None, now: datetime, zone: tzinfo,
) -> SituationEnd | Kept:
    """What a reading of the note comes to. The reading only says what the note tells of; whether
    that is over is decided here."""
    kind = said.get("kind") if said is not None else None
    if kind == "exchange":
        if held.told_at > now - EXCHANGE_AGE:
            return "too recent"
        end, why = held.told_at, "a one-off exchange"
    elif kind == "event" and said is not None:
        last = _day_in(said, held, zone)
        if last is None:
            return "no day in its words"
        end = datetime.combine(last + timedelta(days=1), time(), zone)
        if end + CLEARLY_PAST > now:
            return "still to come"
        why = "its day has passed"
    else:
        return "open" if kind == "open" else "not answered"
    if held.valid_from is not None and end <= held.valid_from:
        return "open"
    return SituationEnd(held.unit, held.id, end, why)  # type: ignore[arg-type]


def _day_in(
    said: Mapping[str, object], held: OpenSituation, zone: tzinfo,
) -> date | None:
    """The last day, only where the words given for it stand in the note and name that day."""
    given, words = said.get("last_day"), said.get("words")
    if not isinstance(given, str) or not isinstance(words, str) or not words.strip():
        return None
    try:
        last = date.fromisoformat(given)
    except ValueError:
        return None
    if " ".join(words.split()) not in " ".join(held.text.split()):
        return None
    if last.day not in {int(number) for number in re.findall(r"\d+", words)}:
        return None
    return last if last >= (held.told_at - _TOLD_WITHIN).astimezone(zone).date() else None
