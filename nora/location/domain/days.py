"""Whose past days a viewer may see, for which times, and what of each stay and trip that lets
through: allowed only by an audience recorded for the time, denied by one, and otherwise
unknown. An unknown time is told apart from one in which nothing happened."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.mobility import DWELL_CAP_MS
from nora.domain.observations import object_handle
from nora.domain.past_days import AudienceSpan, EpisodeRow, Episodes, RoomKey, StayRow, TripRow
from nora.domain.presence import PresenceFix, haversine_distance_m
from nora.domain.rollup import StaySpan, colocations
from nora.location.domain.places import place_handle
from nora.location.domain.positions import PlaceName, StayingNow

MAX_WINDOW = timedelta(days=31)
HOUR_MS = 3_600_000
#: How far today's days may lag behind the clock before their missing end is called unread:
#: a resting phone reports only every half hour, and a day is computed after that.
SETTLING_MS = HOUR_MS
#: How far around a window its trips and their places are looked for.
MARGIN_MS = 24 * HOUR_MS

#: How far from its centre a stay in progress still reaches a newer position, at the least.
REACH_M = 150.0

Interval = tuple[int, int]


@dataclass(frozen=True, slots=True)
class PastPerson:
    """Somebody the viewer may see now and who shares now: who they are, the circles they share
    with the viewer, the rooms that admit them with each room's unit, and every id a platform's
    roster may list them under."""

    person_id: str
    name: str
    subject_ids: tuple[str, ...]
    circles: frozenset[str]
    rooms: tuple[tuple[RoomKey, str], ...]
    accounts: frozenset[tuple[str, str]]


@dataclass(frozen=True, slots=True)
class Grant:
    """A time for which one circle and one unit let the viewer see a person's days."""

    circle_id: str
    unit: str
    from_ms: int
    to_ms: int


@dataclass(frozen=True, slots=True)
class Allowed:
    grants: tuple[Grant, ...]
    unknown: tuple[Interval, ...]

    def kept_from(self, kept_ms: int) -> Allowed:
        """The same where positions are still kept; what was allowed before that is unknown."""
        return Allowed(
            grants=tuple(replace(g, from_ms=max(g.from_ms, kept_ms))
                         for g in self.grants if g.to_ms > kept_ms),
            unknown=merged((*self.unknown, *(
                (g.from_ms, min(g.to_ms, kept_ms)) for g in self.grants if g.from_ms < kept_ms))),
        )


@dataclass(frozen=True, slots=True)
class ShownStay:
    id: str
    person: PastPerson
    place: PlaceName | None
    from_ms: int
    to_ms: int
    row: StayRow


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
    #: The positions received on the way, where they were asked for.
    line: tuple[PresenceFix, ...] | None = None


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


def allowed_times(
    viewer: PastPerson, person: PastPerson, spans: Sequence[AudienceSpan],
) -> Allowed:
    """When the recorded audience let `viewer` see `person`: in a room that admits them both now
    and did then, in the unit it has now, and through a circle they share now and shared then."""
    times: dict[tuple[str, str], list[Interval]] = {}
    unknown: list[Interval] = []
    for span in spans:
        at = (span.from_ms, span.to_ms)
        circles = None if span.circles is None else {
            circle for circle in person.circles
            if span.circles.get(circle, frozenset()) & set(viewer.subject_ids)
            and span.circles.get(circle, frozenset()) & set(person.subject_ids)
        }
        if circles is not None and not circles:
            continue
        units: set[str] = set()
        unread = False
        for room, unit in person.rooms:
            then = span.rooms.get(room)
            if then is None or (then.unit == unit and then.members is None):
                unread = True
            elif then.unit == unit and then.members is not None and all(
                any((room[0], member) in who.accounts for member in then.members)
                for who in (viewer, person)
            ):
                units.add(unit)
        if circles is not None and units:
            for circle in circles:
                for unit in units:
                    times.setdefault((circle, unit), []).append(at)
        elif units or unread:
            unknown.append(at)
    return Allowed(
        grants=tuple(Grant(circle, unit, start, end)
                     for (circle, unit), held in sorted(times.items())
                     for start, end in merged(held)),
        unknown=merged(unknown),
    )


def _through(row: EpisodeRow, grants: Iterable[Grant]) -> list[Interval]:
    """The part of an episode that its own circle saw, at the times the viewer may see."""
    if row.seen_from is None or row.seen_to is None:
        return []
    return [
        (start, end) for g in grants
        if (g.circle_id, g.unit) == (row.circle_id, row.unit)
        and (end := min(row.ended_ms, row.seen_to, g.to_ms))
        > (start := max(row.started_ms, row.seen_from, g.from_ms))
    ]


def _place(rows: Iterable[StayRow]) -> PlaceName | None:
    """The place as the viewer's own circles know it, by name before street."""
    seen = list(rows)
    for row in seen:
        if row.saved_id is not None and row.saved_name:
            return PlaceName(place_handle(row.circle_id, row.saved_id), row.saved_name,
                             "home" if row.home else "saved")
    street = next((row.street for row in seen if row.street), None)
    return None if street is None else PlaceName(None, street, None)


def _person_stays(
    person: PastPerson, rows: Iterable[StayRow], grants: tuple[Grant, ...],
) -> list[ShownStay]:
    copies: dict[int, list[tuple[StayRow, list[Interval]]]] = {}
    for row in rows:
        if not row.held and (parts := _through(row, grants)):
            copies.setdefault(row.started_ms, []).append((row, parts))
    out = []
    for held in copies.values():
        place = _place(row for row, _ in held)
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
    people: Mapping[str, PastPerson], allowed: Mapping[str, Allowed], found: Episodes, *,
    from_ms: int, to_ms: int, now_ms: int,
) -> PastDays:
    """What the viewer may see of the window's stays and trips, and of whom part is unread:
    no usable audience, days not computed so far, inputs that changed, or no reading at all."""
    stays: list[ShownStay] = []
    trips: list[ShownTrip] = []
    unread: set[str] = set()
    until = min(to_ms, now_ms)
    for person_id, person in people.items():
        if until <= from_ms:
            break
        grants = allowed[person_id].grants
        mine = [r for r in found.stays if r.person_id == person_id]
        moved = [r for r in found.trips if r.person_id == person_id]
        around = _person_stays(person, mine, grants)
        shown = [
            _cut(stay, from_ms, until) for stay in around
            if stay.from_ms < until and stay.to_ms > from_ms
        ]
        ridden = [t for t in _person_trips(person, moved, grants, around)
                  if t.from_ms < until and t.to_ms > from_ms]
        stays += shown
        trips += ridden
        due = min(until, now_ms - SETTLING_MS)
        reached = found.reached.get(person_id)
        inside = [g for g in grants if g.from_ms < until and g.to_ms > from_ms]
        blind = any(s < until and e > from_ms for s, e in allowed[person_id].unknown)
        behind = reached is None or any(
            max(g.from_ms, reached, from_ms) < min(g.to_ms, due) for g in inside)
        changed = any(row.held and _through(row, inside) for row in (*mine, *moved))
        silent = not shown and not ridden and person_id not in found.polled
        if blind or (inside and (behind or changed or silent)):
            unread.add(person_id)
    return PastDays(tuple(stays), tuple(trips), frozenset(unread))


def _cut(stay: ShownStay, from_ms: int, to_ms: int) -> ShownStay:
    start, end = max(stay.from_ms, from_ms), min(stay.to_ms, to_ms)
    return replace(stay, id=object_handle("stay", f"{stay.person.person_id}/{start}"),
                   from_ms=start, to_ms=end)


def together(
    stays: Sequence[ShownStay], *, radius_m: float, min_overlap_ms: int,
) -> tuple[ShownTogether, ...]:
    """Time together worked out from what the viewer sees and from nothing else, so that
    somebody hidden is neither named nor what joins two others."""
    people = {stay.person.person_id: stay.person for stay in stays}
    spans = {
        stay.id: StaySpan(
            person_id=stay.person.person_id, started_ts=stay.from_ms, ended_ts=stay.to_ms,
            lat=stay.row.lat, lng=stay.row.lng, radius_m=stay.row.radius_m,
            place_label=stay.id if stay.place is not None else None,
            saved_place_id=stay.id if stay.place is not None and stay.place.id else None,
        )
        for stay in stays
    }
    places = {stay.id: stay.place for stay in stays}
    return tuple(
        ShownTogether(
            id=object_handle("together", f"{'/'.join(found.persons)}/{found.valid_from_ms}"),
            people=tuple(people[p] for p in found.persons),
            place=places.get(found.saved_place_id or found.place_label or ""),
            from_ms=found.valid_from_ms, to_ms=found.valid_to_ms,
        )
        for found in colocations("", tuple(spans.values()), homes={}, radius_m=radius_m,
                                 min_overlap_ms=min_overlap_ms, as_of_ms=0)
    )


def staying_now(
    person: PastPerson, rows: Iterable[StayRow], grants: tuple[Grant, ...],
    at: tuple[float, float], at_ms: int,
) -> StayingNow | None:
    """The newest stay that holds the position received at `at_ms`: it was computed with it, or
    is still in progress and reaches it, with no longer gap than a stay may have."""
    held = [row for row in rows if row.ended_ms >= at_ms or (
        row.ongoing and at_ms - row.ended_ms <= DWELL_CAP_MS and (
            haversine_distance_m(row.lat, row.lng, *at) <= max(row.radius_m, REACH_M)))]
    stays = _person_stays(person, held, grants)
    # Nothing is said of now by a part that access cut off before the stay's own end.
    newest = next((s for s in reversed(stays) if s.to_ms == s.row.ended_ms), None)
    return None if newest is None else StayingNow(
        newest.place, datetime.fromtimestamp(newest.from_ms / 1000, tz=UTC))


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
