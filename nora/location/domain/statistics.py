"""How somebody spent a time, summed over the stays, trips and times together that a viewer may
see. What was not observed is in no sum, and what is not known is absent, never nought."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from nora.domain.mobility import circular_mean_minute
from nora.location.domain.days import (
    PastPerson,
    ShownStay,
    ShownTogether,
    ShownTrip,
    day_bounds,
)
from nora.location.domain.positions import PlaceName

#: How many places, and how many people, are named.
MOST_PLACES = 5
MOST_PEOPLE = 3
#: From this many days on, an hour is called usual.
USUAL_FROM = 3
#: Who comes home after midnight came home that evening.
_DAY_BEGINS = timedelta(hours=4)

How = Literal["home", "away", "travel"]


@dataclass(frozen=True, slots=True)
class TimeAt:
    """How long they were at a place, and the local minutes of the day at which they usually come
    there and leave."""

    place: PlaceName
    ms: int
    arrival: int | None
    departure: int | None


@dataclass(frozen=True, slots=True)
class DaySpent:
    """One calendar day by what is known of it; `home` is None where no home is known."""

    date: date
    home: int | None
    away: int
    travel: int


@dataclass(frozen=True, slots=True)
class Spent:
    """`home` is None where no home is known, and then `away` is every stay."""

    person: PastPerson
    from_ms: int
    to_ms: int
    places: tuple[TimeAt, ...]
    home: int | None
    away: int
    trips: int
    travel: int
    days: tuple[DaySpent, ...]
    longest: ShownStay | None
    company: tuple[tuple[PastPerson, int], ...]


def _key(place: PlaceName | None) -> str | None:
    return None if place is None else place.id or place.name


def _times_at(
    stays: Iterable[ShownStay], lost: frozenset[int], timezone: str,
) -> tuple[TimeAt, ...]:
    """The places with a name, the longest first."""
    at: dict[str, list[ShownStay]] = {}
    for stay in stays:
        if (key := _key(stay.place)) is not None:
            at.setdefault(key, []).append(stay)
    held = {key: sum(s.to_ms - s.from_ms for s in there) for key, there in at.items()}
    out = []
    for key in sorted(held, key=lambda key: (-held[key], key))[:MOST_PLACES]:
        # A place is called what it is called now: the newest stay says it.
        place = at[key][-1].place
        if place is not None:
            out.append(TimeAt(place, held[key], *_usual(at[key], place, lost, timezone)))
    return tuple(out)


def _days(
    stays: Sequence[ShownStay], trips: Sequence[ShownTrip], from_ms: int, to_ms: int,
    timezone: str, home_known: bool,
) -> tuple[DaySpent, ...]:
    zone = ZoneInfo(timezone)
    first, last = (datetime.fromtimestamp(ms / 1000, tz=zone).date()
                   for ms in (from_ms, to_ms - 1))
    legs: list[tuple[int, int, How]] = [
        (s.from_ms, s.to_ms, "home" if s.place and s.place.kind == "home" else "away")
        for s in stays]
    legs += [(t.from_ms, t.to_ms, "travel") for t in trips]
    out = []
    for n in range((last - first).days + 1):
        day = first + timedelta(days=n)
        start, end = (int(at.timestamp() * 1000) for at in day_bounds(day, timezone))
        spent: dict[How, int] = {"home": 0, "away": 0, "travel": 0}
        for a, b, how in legs:
            spent[how] += max(0, min(b, end, to_ms) - max(a, start, from_ms))
        out.append(DaySpent(day, spent["home"] if home_known else None, spent["away"],
                            spent["travel"]))
    return tuple(out)


def _usual(
    stays: Iterable[ShownStay], place: PlaceName, lost: frozenset[int], timezone: str,
) -> tuple[int | None, int | None]:
    """When they usually come and go, by each day's outermost times that were seen."""
    # Beside a time in `lost`, in which they were not seen, or cut short, a stay does not say it.
    zone = ZoneInfo(timezone)
    came: dict[date, list[int]] = {}
    left: dict[date, list[int]] = {}
    for stay in stays:
        for ms, whole, into in (
            (stay.from_ms, stay.from_ms == stay.row.started_ms and stay.unseen_from is None, came),
            (stay.to_ms, stay.to_ms == stay.row.ended_ms and not stay.row.ongoing
             and stay.to_ms not in lost, left),
        ):
            if whole:
                at = datetime.fromtimestamp(ms / 1000, tz=UTC).astimezone(zone) - _DAY_BEGINS
                into.setdefault(at.date(), []).append(at.hour * 60 + at.minute)
    # Home is left first and come back to last; anywhere else it is the other way round.
    first, last = (max, min) if place.kind == "home" else (min, max)
    return _mean([first(day) for day in came.values()]), _mean([last(day) for day in left.values()])


def _mean(minutes: Sequence[int]) -> int | None:
    if len(minutes) < USUAL_FROM:
        return None
    begins = _DAY_BEGINS // timedelta(minutes=1)
    return round(circular_mean_minute([float(m) for m in minutes]) + begins) % 1440


def _company(
    person: PastPerson, together: Iterable[ShownTogether],
) -> tuple[tuple[PastPerson, int], ...]:
    """Whom they spent most time with; one time with two others counts for each of them."""
    held: dict[str, int] = {}
    others: dict[str, PastPerson] = {}
    for met in together:
        if all(p.person_id != person.person_id for p in met.people):
            continue
        for other in met.people:
            if other.person_id != person.person_id:
                others[other.person_id] = other
                held[other.person_id] = held.get(other.person_id, 0) + met.to_ms - met.from_ms
    ranked = sorted(held, key=lambda one: (-held[one], one))[:MOST_PEOPLE]
    return tuple((others[one], held[one]) for one in ranked)


def spent(
    person: PastPerson, stays: Iterable[ShownStay], trips: Iterable[ShownTrip],
    together: Iterable[ShownTogether], *, from_ms: int, to_ms: int, timezone: str,
) -> Spent | None:
    """One person's time in the window, or None where nothing of it was observed."""
    mine = sorted((s for s in stays if s.person.person_id == person.person_id),
                  key=lambda s: s.from_ms)
    moved = [t for t in trips if t.person.person_id == person.person_id]
    if not mine and not moved:
        return None
    since_when = [*(s.unseen_from for s in mine), *(t.unseen_from for t in moved)]
    lost = frozenset(ms for ms in since_when if ms is not None)
    # A trip is whole even where it passes the window's edge; its time is cut there.
    travel = sum(min(t.to_ms, to_ms) - max(t.from_ms, from_ms) for t in moved)
    at_home = [s for s in mine if s.place is not None and s.place.kind == "home"]
    home = sum(s.to_ms - s.from_ms for s in at_home) if at_home else None
    everywhere = sum(s.to_ms - s.from_ms for s in mine)
    return Spent(
        person=person, from_ms=from_ms, to_ms=to_ms, places=_times_at(mine, lost, timezone),
        home=home, away=everywhere - (home or 0), trips=len(moved), travel=travel,
        days=_days(mine, moved, from_ms, to_ms, timezone, home is not None),
        longest=max(mine, key=lambda s: s.to_ms - s.from_ms, default=None),
        company=_company(person, together),
    )
