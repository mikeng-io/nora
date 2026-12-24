"""The day a stored plan is on, where its own words name it. Unsure is no day."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Literal, get_args

from nora.memory.domain.events import PartOfDay
from nora.memory.domain.matters import last_day

NoDay = Literal[
    "no day in its words", "not clear which day they mean", "its day has passed",
    "it is said to end on another day", "not answered",
]
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = re.compile(rf"\b({'|'.join(_MONTHS)})[a-z]*\b", re.IGNORECASE)
#: 3/4 is a day in March to some and in April to others; a date that begins with its year is not.
_EITHER_WAY = re.compile(r"(?<![\d/.-])\d{1,2}[/.-]\d{1,2}(?!\d)")


@dataclass(frozen=True, slots=True)
class HeldPlan:
    unit: str
    id: str
    text: str
    #: When it was told, from which "the 27th" is counted.
    told_at: datetime
    valid_to: datetime | None
    #: Who may read it. Only plans with the same one are asked about together.
    audience: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class PlanDay:
    unit: str
    id: str
    valid_from: datetime
    valid_to: datetime
    part_of_day: PartOfDay | None


def day_of(
    held: HeldPlan, said: Mapping[str, object] | None, now: datetime, zone: tzinfo,
) -> PlanDay | NoDay:
    """What a reading of the plan's note comes to. The reading only copies the words that name the
    day; whether they do, and whether it is still to come, is decided here."""
    if said is None:
        return "not answered"
    words = said.get("words")
    if not isinstance(words, str) or not words.strip() or (
            " ".join(words.split()) not in " ".join(held.text.split())):
        return "no day in its words"
    last = _date(said.get("last_day"))
    first = _date(said.get("first_day")) or last
    if first is None or last is None or first > last:
        return "no day in its words"
    told = held.told_at.astimezone(zone).date()
    for day in (first, last):
        if (unclear := _unclear(day, words, told)) is not None:
            return unclear
    if last < now.astimezone(zone).date():
        return "its day has passed"
    if held.valid_to is not None and last_day(held.valid_to, zone)[0].date() != last:
        return "it is said to end on another day"
    part = said.get("part_of_day")
    return PlanDay(
        held.unit, held.id, datetime.combine(first, time.min, zone),
        held.valid_to or datetime.combine(last, time.max, zone),
        part if part in get_args(PartOfDay) else None)  # type: ignore[arg-type]


def _unclear(day: date, words: str, told: date) -> NoDay | None:
    # A day without its month, or a month without its year, is the nearest one to when it was told,
    # so that one that is past never becomes the next.
    numbers = [int(number) for number in re.findall(r"\d+", words)]
    if day.day not in numbers:
        return "no day in its words"
    if _EITHER_WAY.search(words) and day.day != day.month and max(day.day, day.month) <= 12:
        return "not clear which day they mean"
    named = {_MONTHS.index(month.lower()) + 1 for month in _MONTH.findall(words)}
    others = list(numbers)
    others.remove(day.day)
    if day.month in named or day.month in others:
        if day.year in numbers:
            return None
        before = _same_day(day, day.year - 1)
        return None if before is None or abs(day - told) < abs(told - before) else (
            "not clear which day they mean")
    if named or day.year in numbers:
        return "no day in its words"
    if (day.year, day.month) == (told.year, told.month):
        return None
    month_before = day.replace(day=1) - timedelta(days=1)
    before = _same_day(day, month_before.year, month_before.month)
    return None if before is not None and timedelta() < day - told < told - before else (
        "not clear which day they mean")


def _same_day(day: date, year: int, month: int | None = None) -> date | None:
    try:
        return day.replace(year=year, month=month or day.month)
    except ValueError:
        return None


def _date(given: object) -> date | None:
    try:
        return date.fromisoformat(given) if isinstance(given, str) else None
    except ValueError:
        return None
