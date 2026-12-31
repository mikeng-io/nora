"""For which times the past days of somebody a viewer may locate can be told, and what of each stay
and trip that lets through: the times in which they shared and their circle was read. An unknown
time is told apart from one in which nothing happened."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import islice, pairwise
from zoneinfo import ZoneInfo

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.mobility import CHUNK_GAP_MS, DWELL_CAP_MS
from nora.domain.observation_render import object_handle
from nora.domain.past_days import (
    EpisodeRow,
    Episodes,
    Interval,
    Readings,
    StayRow,
    TripRow,
)
from nora.domain.presence import PresenceFix, WireState, haversine_distance_m
from nora.location.domain.places import place_handle
from nora.location.domain.positions import PlaceName, StayingNow
from nora.location.domain.rides import Guess

MAX_WINDOW = timedelta(days=31)
HOUR_MS = 3_600_000
#: How far today's days may lag behind the clock before their missing end is called unread:
#: a resting phone reports only every half hour, and a day is computed after that.
SETTLING_MS = HOUR_MS
#: How far around a window its trips and their places are looked for.
MARGIN_MS = 24 * HOUR_MS
#: From here on the time between two legs is said to be one in which somebody was not seen.
UNSEEN_MS = HOUR_MS // 2

#: How far from its centre a stay in progress still reaches a newer position, at the least.
REACH_M = 150.0
#: The longest stretch missing from our own records that a stay at one place goes on through: a
#: release takes minutes, and the longest seen, a move of the whole installation, took 98.
BRIDGE_MS = 2 * HOUR_MS


@dataclass(frozen=True, slots=True)
class PastPerson:
    """Somebody the viewer may locate now and who shares now: who they are, the circles they share
    with and the units whose records may tell it."""

    person_id: str
    name: str | None
    subject_ids: tuple[str, ...]
    circles: frozenset[str]
    units: frozenset[str]
    #: Whether the viewer may be told which place is their home.
    home_told: bool = True


@dataclass(frozen=True, slots=True)
class Grant:
    """A time for which one circle's positions, in one unit's copy, tell of a person's days."""

    circle_id: str
    unit: str
    from_ms: int
    to_ms: int


@dataclass(frozen=True, slots=True)
class Told:
    """When somebody's days may be told: `grants` are the times that were shared and read, and
    `shown` the parts of them that the circle's own positions cover. Of `unknown` it
    cannot be said whether they were."""

    grants: tuple[Grant, ...]
    shown: tuple[Grant, ...]
    unknown: tuple[Interval, ...]
    #: Where only our own records are missing, while the person shared all along.
    missed: tuple[Grant, ...] = ()
    #: Known not to have been shared.
    barred: tuple[Grant, ...] = ()


@dataclass(frozen=True, slots=True)
class ShownStay:
    id: str
    person: PastPerson
    place: PlaceName | None
    from_ms: int
    to_ms: int
    row: StayRow
    #: When the leg before it ended, where that is `UNSEEN_MS` or more ago.
    unseen_from: int | None = None


@dataclass(frozen=True, slots=True)
class ShownTrip:
    """`id` is one of `ids`: each unit keeps a copy of the trip under an id of its own."""

    id: str
    ids: frozenset[str]
    person: PastPerson
    from_place: PlaceName | None
    to_place: PlaceName | None
    from_ms: int
    to_ms: int
    grants: tuple[Grant, ...]
    #: As of a stay.
    unseen_from: int | None = None
    #: The positions received on the way, where they were asked for.
    line: tuple[PresenceFix, ...] | None = None
    #: Beside the line and never in it: what its silent stretches probably were.
    guesses: tuple[Guess, ...] = ()


@dataclass(frozen=True, slots=True)
class ShownTogether:
    id: str
    people: tuple[PastPerson, ...]
    place: PlaceName | None
    from_ms: int
    to_ms: int


@dataclass(frozen=True, slots=True)
class PastDays:
    stays: tuple[ShownStay, ...]
    trips: tuple[ShownTrip, ...]
    #: Everyone of whom part of the window could not be told.
    unread: frozenset[str]
    #: Those of them of whom nothing of it could: no record says who might see them.
    blind: frozenset[str] = frozenset()


def day_bounds(day: date, timezone: str) -> tuple[datetime, datetime]:
    """The calendar day in the installation's timezone, 23 or 25 hours where a clock changes."""
    zone = ZoneInfo(timezone)
    return (datetime.combine(day, time.min, tzinfo=zone),
            datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone))


def merged(intervals: Iterable[Interval]) -> tuple[Interval, ...]:
    """The union, with intervals that touch joined."""
    out: list[Interval] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return tuple(out)


def common(one: Iterable[Interval], other: Iterable[Interval]) -> tuple[Interval, ...]:
    """The time in both."""
    held = tuple(other)
    return merged((max(a, c), min(b, d)) for a, b in one for c, d in held)


def without(whole: Interval, parts: Iterable[Interval]) -> tuple[Interval, ...]:
    """What `parts` leave of `whole`."""
    out, at = [], whole[0]
    for start, end in merged(parts):
        out.append((at, min(start, whole[1])))
        at = max(at, end)
    return merged((*out, (at, whole[1])))


def _grants(times: Mapping[tuple[str, str], Iterable[Interval]]) -> tuple[Grant, ...]:
    return tuple(Grant(circle, unit, start, end) for (circle, unit), held in sorted(times.items())
                 for start, end in merged(held))


def told(person: PastPerson, readings: Readings, over: Interval, *, kept_ms: int) -> Told:
    """Nobody is said to have been anywhere outside what was shared and read, nor from before
    `kept_ms`, since when positions are kept. That they paused sharing is known; whether they
    shared, or the circle was read, may be unknown."""
    whole = (max(over[0], kept_ms), over[1])
    grants: list[Grant] = []
    unknown: list[Interval] = [(over[0], min(kept_ms, over[1]))]
    missed: dict[tuple[str, str], tuple[Interval, ...]] = {}
    barred: dict[tuple[str, str], tuple[Interval, ...]] = {}
    for circle in sorted(person.circles):
        states = readings.states.get((person.person_id, circle), ())
        polled = readings.polled.get(circle, ())
        shared, unsure = _shared(states, whole)
        unknown += [*unsure, *without(whole, polled)]
        seen = common(shared, polled)
        if not seen:
            continue
        # Before the first word of it nobody is known not to have shared.
        unheard = (over[0], states[0][0] if states else over[1])
        for unit in sorted(person.units):
            grants += [Grant(circle, unit, start, end) for start, end in seen]
            missed[(circle, unit)] = common(shared, without(whole, polled))
            barred[(circle, unit)] = without(over, common(
                (whole,), merged((*_shared(states, over)[0], unheard))))
    return Told(tuple(grants), tuple(
        replace(g, from_ms=a, to_ms=b) for g in grants for a, b in common(
            ((g.from_ms, g.to_ms),),
            readings.seen.get((person.person_id, g.circle_id, g.unit), ()))), merged(unknown),
        _grants(missed), _grants(barred))


def _shared(
    states: Sequence[tuple[int, WireState]], whole: Interval,
) -> tuple[tuple[Interval, ...], tuple[Interval, ...]]:
    """When a person shared with a circle, and when that is not known."""
    shared: list[Interval] = []
    unsure = [(whole[0], states[0][0] if states else whole[1])]
    for (at, state), (end, _) in pairwise((*states, (whole[1], None))):
        if state is WireState.UNAVAILABLE:
            unsure.append((at, end))
        elif state is not WireState.SHARING_OFF:
            shared.append((at, end))
    return common(shared, (whole,)), common(unsure, (whole,))


def _through(row: EpisodeRow, grants: Iterable[Grant]) -> list[Interval]:
    """The part of an episode that its own circle saw, at the times that may be told."""
    if row.seen_from is None or row.seen_to is None:
        return []
    return [
        (start, end) for g in grants
        if (g.circle_id, g.unit) == (row.circle_id, row.unit)
        and (end := min(row.ended_ms, row.seen_to, g.to_ms))
        > (start := max(row.started_ms, row.seen_from, g.from_ms))
    ]


def _whole_stay(row: StayRow, parts: Iterable[Interval], times: Told) -> list[Interval]:
    """The parts of one stay, and what lies between two where only our own records are missing."""
    held = merged(parts)
    return [*held, *(
        (a, b) for (_, a), (b, _) in pairwise(held) if b - a <= BRIDGE_MS and any(
            (g.circle_id, g.unit) == (row.circle_id, row.unit) and g.from_ms <= a and b <= g.to_ms
            for g in times.missed))]


def _place(rows: Iterable[StayRow], *, home_told: bool) -> PlaceName | None:
    """The place as the circles that saw the stay know it, by name before street."""
    seen = list(rows)
    for row in seen:
        if row.saved_id is not None and row.saved_name:
            return PlaceName(place_handle(row.circle_id, row.saved_id), row.saved_name,
                             "home" if row.home and home_told else "saved")
    street = next((row.street for row in seen if row.street), None)
    return None if street is None else PlaceName(None, street, None)


def _person_stays(
    person: PastPerson, rows: Iterable[StayRow], times: Told,
) -> list[ShownStay]:
    copies: dict[int, list[tuple[StayRow, list[Interval]]]] = {}
    for row in rows:
        if not row.held and (
                parts := _whole_stay(row, _through(row, times.shown), times)):
            copies.setdefault(row.started_ms, []).append((row, parts))
    out = []
    for held in copies.values():
        place = _place((row for row, _ in held), home_told=person.home_told)
        out += [
            ShownStay(object_handle("stay", f"{person.person_id}/{start}"), person, place,
                      start, end, held[0][0])
            for start, end in merged(part for _, parts in held for part in parts)
        ]
    return sorted(out, key=lambda stay: stay.from_ms)


def _whole(row: TripRow, grants: Iterable[Grant]) -> tuple[Grant, ...]:
    """The grants a whole trip passes: half a trip would say where the hidden half led."""
    if (row.seen_from, row.seen_to) != (row.started_ms, row.ended_ms):
        return ()
    return tuple(g for g in grants if (g.circle_id, g.unit) == (row.circle_id, row.unit)
                 and g.from_ms <= row.started_ms and row.ended_ms <= g.to_ms)


def _person_trips(
    person: PastPerson, rows: Sequence[TripRow], grants: tuple[Grant, ...],
    stays: Sequence[ShownStay],
) -> list[ShownTrip]:
    copies: dict[Interval, list[tuple[TripRow, tuple[Grant, ...]]]] = {}
    every = sorted({(row.started_ms, row.ended_ms) for row in rows})
    after = {a: b[0] for a, b in pairwise(every)}
    before = {b: a[1] for a, b in pairwise(every)}
    for row in rows:
        if not row.held and (passed := _whole(row, grants)):
            copies.setdefault((row.started_ms, row.ended_ms), []).append((row, passed))
    out = []
    for span in sorted(copies):
        start, end = span
        # A place names an end of the trip only when no time passed there unobserved.
        left = next((s for s in reversed(stays) if s.to_ms <= start
                     and s.to_ms >= max(start - DWELL_CAP_MS, before.get(span, 0))), None)
        reached = next((s for s in stays if s.from_ms >= end
                        and s.from_ms <= min(end + DWELL_CAP_MS,
                                             after.get(span, end + DWELL_CAP_MS))), None)
        ids = frozenset(row.id for row, _ in copies[span])
        out.append(ShownTrip(
            id=min(ids), ids=ids, person=person,
            from_place=left.place if left else None, to_place=reached.place if reached else None,
            from_ms=start, to_ms=end,
            grants=tuple(dict.fromkeys(g for _, passed in copies[span] for g in passed)),
        ))
    return out


def past_days(
    people: Mapping[str, PastPerson], times: Mapping[str, Told], found: Episodes, *,
    from_ms: int, to_ms: int, now_ms: int,
) -> PastDays:
    """What the viewer may see of the window's stays and trips, and of whom part is unread:
    a time that is unknown, days not computed so far, or inputs that changed."""
    stays: list[ShownStay] = []
    trips: list[ShownTrip] = []
    unread: set[str] = set()
    unsaid: set[str] = set()
    until = min(to_ms, now_ms)
    for person_id, person in people.items():
        if until <= from_ms:
            break
        grants, shown_in = times[person_id].grants, times[person_id].shown
        mine = [r for r in found.stays if r.person_id == person_id]
        moved = [r for r in found.trips if r.person_id == person_id]
        around = _person_stays(person, mine, times[person_id])
        ways = _person_trips(person, moved, shown_in, around)
        unseen = _unseen((*around, *ways))
        around = [replace(stay, unseen_from=unseen.get(stay.from_ms)) for stay in around]
        shown = [
            _cut(stay, from_ms, until) for stay in around
            if stay.from_ms < until and stay.to_ms > from_ms
        ]
        ridden = [replace(t, unseen_from=unseen.get(t.from_ms)) for t in ways
                  if t.from_ms < until and t.to_ms > from_ms]
        stays += shown
        trips += ridden
        due = min(until, now_ms - SETTLING_MS)
        reached = found.reached.get(person_id)
        inside = [g for g in grants if g.from_ms < until and g.to_ms > from_ms]
        # A trip across the window's edge is hidden by what is unknown on its other side.
        blind = any(s < b and e > a for s, e in times[person_id].unknown for a, b in (
            (from_ms, until), *((r.started_ms, r.ended_ms) for r in moved
                                if r.started_ms < until and r.ended_ms > from_ms)))
        behind = reached is None or any(
            max(g.from_ms, reached, from_ms) < min(g.to_ms, due) for g in inside)
        changed = any(row.held and _through(row, inside) for row in (*mine, *moved))
        if blind or (inside and (behind or changed)):
            unread.add(person_id)
        if blind and not inside:
            unsaid.add(person_id)
    return PastDays(tuple(stays), tuple(trips), frozenset(unread), frozenset(unsaid))


def _unseen(legs: Iterable[ShownStay | ShownTrip]) -> dict[int, int]:
    """When each leg after a long gap began and the one before it ended, by the legs alone."""
    out: dict[int, int] = {}
    last: int | None = None
    for leg in sorted(legs, key=lambda leg: leg.from_ms):
        if last is not None and leg.from_ms - last >= UNSEEN_MS:
            out[leg.from_ms] = last
        last = max(leg.to_ms, last or leg.to_ms)
    return out


def _cut(stay: ShownStay, from_ms: int, to_ms: int) -> ShownStay:
    start, end = max(stay.from_ms, from_ms), min(stay.to_ms, to_ms)
    return replace(stay, id=object_handle("stay", f"{stay.person.person_id}/{start}"),
                   from_ms=start, to_ms=end,
                   unseen_from=stay.unseen_from if start == stay.from_ms else None)


def together(
    stays: Sequence[ShownStay], *, among: Sequence[frozenset[str]], radius_m: float,
    min_overlap_ms: int,
) -> tuple[ShownTogether, ...]:
    """Time together, worked out from what the viewer sees and nothing else: cut wherever a stay
    begins or ends, a part names only people all there for the whole of it, all near one another
    and all of one of the sets `among`."""
    near: dict[str, set[str]] = {stay.id: set() for stay in stays}
    ordered = sorted(stays, key=lambda stay: stay.from_ms)
    for i, one in enumerate(ordered):
        for other in islice(ordered, i + 1, None):
            # Passing by is not being together.
            if other.from_ms > one.to_ms - min_overlap_ms:
                break
            if (one.person.person_id != other.person.person_id
                    and other.to_ms - other.from_ms >= min_overlap_ms
                    and haversine_distance_m(
                        one.row.lat, one.row.lng, other.row.lat, other.row.lng) <= radius_m):
                near[one.id].add(other.id)
                near[other.id].add(one.id)
    by_id = {stay.id: stay for stay in ordered if near[stay.id]}
    begins, ends = defaultdict[int, set[str]](set), defaultdict[int, set[str]](set)
    for stay in by_id.values():
        begins[stay.from_ms].add(stay.id)
        ends[stay.to_ms].add(stay.id)
    here: set[str] = set()
    open_: dict[frozenset[str], int] = {}
    out: list[ShownTogether] = []
    for at in sorted({*begins, *ends}):
        here = (here - ends[at]) | begins[at]
        every = {ids for people in among for ids in _groups(
            {one for one in here if by_id[one].person.person_id in people}, near)}
        groups = {ids for ids in every if not any(ids < other for other in every)}
        for ids in [ids for ids in open_ if ids not in groups]:
            out.append(_met([by_id[one] for one in sorted(ids)], open_.pop(ids), at))
        for ids in groups:
            open_.setdefault(ids, at)
    return tuple(out)


def _groups(here: set[str], near: Mapping[str, set[str]]) -> Iterable[frozenset[str]]:
    """Every largest group of two or more in which each is near each (Bron and Kerbosch)."""
    def grow(group: set[str], more: set[str], done: set[str]) -> Iterable[frozenset[str]]:
        if not more and not done and len(group) > 1:
            yield frozenset(group)
        # Those near the best connected are reached through it.
        pivot = max(more | done, key=lambda one: len(near[one] & more), default="")
        for one in more - near.get(pivot, set()):
            yield from grow(group | {one}, more & near[one], done & near[one])
            more, done = more - {one}, done | {one}

    return grow(set(), here, set())


def _met(stays: Sequence[ShownStay], start: int, end: int) -> ShownTogether:
    people = sorted((stay.person for stay in stays), key=lambda p: p.person_id)
    places = sorted((stay.place for stay in stays if stay.place is not None),
                    key=lambda place: place.id is None)
    return ShownTogether(
        id=object_handle("together", f"{'/'.join(p.person_id for p in people)}/{start}"),
        people=tuple(people), place=places[0] if places else None, from_ms=start, to_ms=end)


def reaching(
    rows: Iterable[StayRow], at: tuple[float, float], at_ms: int,
) -> tuple[list[StayRow], list[StayRow]]:
    """The stays that hold the position received at `at_ms`: computed with it, or in progress
    where it was received; and those that ended there before it, which may go on or not."""
    holding: list[StayRow] = []
    ended: list[StayRow] = []
    for row in rows:
        if row.started_ms > at_ms:
            continue
        if row.ended_ms >= at_ms:
            holding.append(row)
        elif at_ms - row.ended_ms <= CHUNK_GAP_MS and haversine_distance_m(
                row.lat, row.lng, *at) <= max(row.radius_m, REACH_M):
            (holding if row.ongoing else ended).append(row)
    return holding, ended


def arrived_there(
    rows: Iterable[StayRow], at: tuple[float, float], arrived_ms: int | None,
) -> int | None:
    """When the provider says somebody came to where they are, unless they were seen staying
    elsewhere after that."""
    if arrived_ms is None or any(
            row.ended_ms > arrived_ms and haversine_distance_m(row.lat, row.lng, *at)
            > max(row.radius_m, REACH_M) for row in rows):
        return None
    return arrived_ms


def _back_to(arrived_ms: int, since: int, rows: Iterable[StayRow], times: Told) -> int:
    """How far back towards an arrival nothing known forbids to tell it."""
    return min(max((min(g.to_ms, since) for g in times.barred
                    if (g.circle_id, g.unit) == key and g.from_ms < since and g.to_ms > arrived_ms),
                   default=arrived_ms)
               for key in {(row.circle_id, row.unit) for row in rows})


def staying_now(
    holding: Sequence[StayRow], ended: Sequence[StayRow], times: Told, at_ms: int, *,
    home_told: bool, reached: int | None, from_ms: int, arrived_ms: int | None = None,
) -> tuple[StayingNow | None, bool]:
    """The newest stay `holding` the position received at `at_ms`, back as far as it may be told,
    to the provider's arrival where that is earlier and `from_ms` at most; and whether none could
    be told although there may be one."""
    def parts(row: StayRow) -> list[Interval]:
        first = row.seen_from
        return [] if first is None else _whole_stay(row, (
            (max(g.from_ms, first), min(g.to_ms, max(row.ended_ms, at_ms) + 1))
            for g in times.shown if (g.circle_id, g.unit) == (row.circle_id, row.unit)
            and g.from_ms <= row.ended_ms), times)

    for started in sorted({row.started_ms for row in holding}, reverse=True):
        rows = [r for r in holding if r.started_ms == started and not r.held and parts(r)]
        since = next((a for a, b in merged(part for row in rows for part in parts(row))
                      if a <= at_ms <= b), None)
        if since is not None:
            # Read off what may be told alone: that a stay began in a time that may not is not said.
            before = since - DWELL_CAP_MS
            seen = before >= from_ms and any(
                g.from_ms <= before and since <= g.to_ms for g in times.grants
                if any((g.circle_id, g.unit) == (row.circle_id, row.unit) for row in rows))
            if arrived_ms is not None and arrived_ms < since:
                back = max(from_ms, _back_to(arrived_ms, since, rows, times))
                if back < since:
                    since, seen = back, from_ms < back == arrived_ms
            return StayingNow(
                _place(rows, home_told=home_told), datetime.fromtimestamp(since / 1000, tz=UTC),
                longer=not seen), False
    unsure = any(row.held for row in (*holding, *ended)) or any(
        a <= at_ms <= b for a, b in times.unknown) or any(
        a <= row.ended_ms <= b for row in (*holding, *ended) if row.ended_ms < at_ms
        for a, b in parts(row))
    return None, unsure or reached is None or reached < at_ms - SETTLING_MS


@dataclass(frozen=True, slots=True)
class DayCursor:
    """The last item of a page, in the list and window that it was a page of."""

    asked: str
    from_ms: int
    id: str

    def token(self) -> str:
        return encode_cursor({"q": self.asked, "t": self.from_ms, "i": self.id})

    @classmethod
    def parse(cls, token: str, asked: str) -> DayCursor:
        data = decode_cursor(token)
        at, row = data.get("t"), data.get("i")
        if (set(data) != {"q", "t", "i"} or data["q"] != asked or type(at) is not int
                or not isinstance(row, str)):
            raise InvalidCursorError("invalid cursor")
        return cls(asked, at, row)
