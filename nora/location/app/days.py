"""Read use cases for `presence` `stays`, `trips` and `times-together`: where the people a
viewer may locate were, by the clearance of the viewer's own pages now."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, TypeVar

from nora.domain.api import Page, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.managed_ports import BindingStore
from nora.domain.mobility import CHUNK_GAP_MS, DWELL_CAP_MS
from nora.domain.past_days import (
    EpisodeTarget,
    PastDayStore,
    TripTime,
)
from nora.domain.presence import (
    MemberPositionData,
    PositionTarget,
    PresencePositionsStore,
    WireState,
)
from nora.domain.values import now_utc
from nora.location.app.positions import PositionReads
from nora.location.domain.days import (
    MARGIN_MS,
    DayCursor,
    PastDays,
    PastPerson,
    ShownStay,
    ShownTogether,
    ShownTrip,
    Told,
    arrived_there,
    past_days,
    reaching,
    staying_now,
    together,
    told,
)
from nora.location.domain.page_limits import home_told
from nora.location.domain.positions import PersonPosition, Reach, StayingNow
from nora.location.domain.rides import RideGuesser
from nora.location.domain.statistics import Spent, spent

log = logging.getLogger("nora.location.days")

T = TypeVar("T")
AnyShown = TypeVar("AnyShown", ShownStay, ShownTrip, ShownTogether)

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_NOT_SHARED = frozenset({WireState.SHARING_OFF, WireState.UNAVAILABLE})
ORDER = "since desc,id"
#: A position older than this says nothing of where somebody is staying now.
_NOW_WITHIN = timedelta(days=1)
#: How far back it is told since when: an open map asks all the time.
_SINCE_WITHIN = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class DaySources:
    """What past days are read from, and the installation's own settings for them."""

    episodes: PastDayStore
    timezone: str
    #: How long positions are kept: of an older day it cannot be shown what a circle saw.
    kept: timedelta
    #: The longest quiet between two readings of a circle that is read without a break.
    poll_gap_ms: int
    together_radius_m: float
    together_min_ms: int
    #: What finds a ride in a silent stretch, where an installed plugin knows the railway.
    rides: RideGuesser | None = None


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """What the read needs could not be told, or changed while it ran."""


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _some_told(
    days: PastDays, read: Mapping[str, PastPerson], unsure: frozenset[str], asked: str | None,
) -> None:
    """Refuse an empty answer only where nobody asked about could be told anything."""
    hidden = days.blind | (unsure - read.keys())
    if ({*read, *unsure} if asked is None else {asked}) <= hidden:
        raise _Unsettled


def _target_order(target: EpisodeTarget) -> tuple[str, str, str]:
    return target.person_id, target.circle_id, target.unit


def _targets(people: Mapping[str, PastPerson]) -> list[EpisodeTarget]:
    return sorted((
        EpisodeTarget(p.person_id, p.subject_ids, circle, unit)
        for p in people.values() for circle in p.circles for unit in p.units
    ), key=_target_order)


class PastDayReads:
    def __init__(
        self, *, sources: DaySources, positions: PositionReads, store: PresencePositionsStore,
        bindings: BindingStore, clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._sources = sources
        self._positions = positions
        self._store = store
        self._bindings = bindings
        self._clock = clock

    async def stays(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int,
    ) -> Read[Page[ShownStay]]:
        return await self._page("presence.stays", viewer, since, until, person, cursor, limit,
                                lambda days, _: days.stays)

    async def trips(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int, lines: bool = False,
    ) -> Read[Page[ShownTrip]]:
        return await self._page("presence.trips", viewer, since, until, person, cursor, limit,
                                lambda days, _: days.trips, fill=self._drawn if lines else None)

    async def times_together(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int,
    ) -> Read[Page[ShownTogether]]:
        def met(days: PastDays, reach: Reach) -> tuple[ShownTogether, ...]:
            return tuple(t for t in self._together(days, reach)
                         if person is None or person in {p.person_id for p in t.people})

        # Everybody's stays are read: who else was there is the answer.
        return await self._page("presence.times-together", viewer, since, until, None, cursor,
                                limit, met, asked_of=person)

    async def statistics(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
    ) -> Read[Page[Spent]]:
        """How everybody the viewer may see spent the window, or `person` alone."""
        async def work(now: datetime) -> tuple[Page[Spent] | None, bool]:
            reach, people, unsure = await self._people(viewer)
            start, end = _ms(since), min(_ms(until), _ms(now))
            # Everybody's stays are read here too, for whom they were with.
            days = await self._days(people, start, end, now)
            met = self._together(days, reach)
            asked = [p for k, p in sorted(people.items()) if person is None or k == person]
            items = tuple(found for one in asked if (found := spent(
                one, days.stays, days.trips, met, from_ms=start, to_ms=end,
                timezone=self._sources.timezone)) is not None)
            partial = any(person in (None, one) for one in (*days.unread, *unsure))
            if not items and partial:
                _some_told(days, people, unsure, person)
            await self._recheck(viewer, (reach, people), set(people))
            return Page(items=items, order="person", next_cursor=None,
                        complete=not partial), partial

        return await self._answer("presence.statistics", work)

    async def trip(self, viewer: str, *, trip_id: str) -> Read[ShownTrip]:
        """One trip with its line. One the viewer may not see is not told from none."""
        async def work(now: datetime) -> tuple[ShownTrip | None, bool]:
            reach, people, unsure = await self._people(viewer)
            found = await self._sources.episodes.trip(trip_id)
            if found is None:
                return None, False
            subject, start, end = found
            owner = next((p for p in people.values() if subject in p.subject_ids), None)
            if owner is None:
                if await self._bindings.canonical_person(subject) in unsure:
                    raise _Unsettled
                return None, False
            days = await self._days({owner.person_id: owner}, start, end + 1, now)
            trip = next((t for t in days.trips if trip_id in t.ids), None)
            if trip is None:
                if days.unread or owner.person_id in unsure:
                    raise _Unsettled
                return None, False
            (drawn,) = await self._drawn([trip])
            await self._recheck(viewer, (reach, people), {owner.person_id})
            return drawn, False

        return await self._answer("presence.trips", work)

    async def staying(
        self, reach: Reach, names: Mapping[str, str | None], targets: Sequence[PositionTarget],
        read: Mapping[str, MemberPositionData], placed: Sequence[PersonPosition],
    ) -> tuple[dict[str, StayingNow], frozenset[str]]:
        """The stay each newest position is in, by the rule of a past stay, and everyone of whom
        that could not be told."""
        now = self._clock()
        recent = {p.person_id: p.position for p in placed if p.position is not None
                  and now - p.position.taken_at < _NOW_WITHIN}
        everyone, unsure = await self._sharing(reach, names, targets, read)
        people = {k: p for k, p in everyone.items() if k in recent}
        if not people:
            return {}, frozenset()
        taken = {one: _ms(recent[one].taken_at) for one in people}
        earliest = _ms(now - _SINCE_WITHIN)
        came = {one: max(_ms(at), earliest) for one in people
                if (at := recent[one].arrived_at) is not None}
        found = await self._sources.episodes.episodes(
            _targets(people), min((min(taken.values()) - CHUNK_GAP_MS - 1, *came.values())),
            _ms(now), trips=False)
        reached = {one: reaching(
            (row for row in found.stays if row.person_id == one),
            (recent[one].latitude, recent[one].longitude), at) for one, at in taken.items()}
        # Each person's positions are read from the beginning of their own stay only.
        begun = {one: max(min(row.started_ms for row in holding or ended), earliest)
                 for one, (holding, ended) in reached.items() if holding or ended}
        # A little further, to learn whether the time before a stay could have been told.
        start = min(*taken.values(), *begun.values(), *came.values(),
                    _ms(now)) - DWELL_CAP_MS
        times = await self._told(people, now, start, _ms(now) + 1, begun)
        out: dict[str, StayingNow] = {}
        unread: set[str] = set()
        for person_id in people:
            staying, unknown = staying_now(
                *reached[person_id], times[person_id], taken[person_id],
                home_told=people[person_id].home_told,
                reached=found.reached.get(person_id), from_ms=earliest,
                arrived_ms=arrived_there(
                    (row for row in found.stays if row.person_id == person_id),
                    (recent[person_id].latitude, recent[person_id].longitude),
                    came.get(person_id)))
            if staying is not None:
                out[person_id] = staying
            elif unknown or person_id in unsure:
                unread.add(person_id)
        return out, frozenset(unread)

    async def _drawn(self, trips: Sequence[ShownTrip]) -> list[ShownTrip]:
        """The trips with their lines, read together."""
        lines = await self._sources.episodes.lines([
            TripTime(t.id, EpisodeTarget(
                t.person.person_id, t.person.subject_ids, g.circle_id, g.unit), t.from_ms, t.to_ms)
            for t in trips for g in t.grants])
        if any(not lines.get(t.id) for t in trips):
            raise _Unsettled
        rides = self._sources.rides
        return [replace(t, line=lines[t.id],
                        guesses=() if rides is None else rides.guesses(lines[t.id]))
                for t in trips]

    async def _page(
        self, source: str, viewer: str, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int, pick: Callable[[PastDays, Reach], Sequence[AnyShown]],
        asked_of: str | None = None,
        fill: Callable[[Sequence[AnyShown]], Awaitable[Sequence[AnyShown]]] | None = None,
    ) -> Read[Page[AnyShown]]:
        start, end = _ms(since), _ms(until)
        asked = f"{source}|{start}|{end}|{person or asked_of or ''}"
        after = None if cursor is None else DayCursor.parse(cursor, asked)

        async def work(now: datetime) -> tuple[Page[AnyShown] | None, bool]:
            reach, people, unsure = await self._people(viewer)
            chosen = {k: p for k, p in people.items() if person is None or k == person}
            days = await self._days(chosen, start, end, now)
            partial = bool(days.unread) or any(
                (person or asked_of) in (None, one) for one in unsure)
            items = sorted(pick(days, reach), key=lambda item: (-item.from_ms, item.id))
            if not items and partial:
                _some_told(days, chosen, unsure, person or asked_of)
            if after is not None:
                items = [i for i in items if (-i.from_ms, i.id) > (-after.from_ms, after.id)]
            page: Sequence[AnyShown] = items[:limit]
            follows = DayCursor(asked, page[-1].from_ms, page[-1].id).token() if len(
                items) > limit else None
            if fill is not None:
                page = await fill(page)
            await self._recheck(viewer, (reach, people), set(chosen))
            return Page(items=tuple(page), order=ORDER, next_cursor=follows,
                        complete=not partial), partial

        return await self._answer(source, work)

    async def shared_now(self, viewer: str) -> dict[str, PastPerson]:
        """Whom `viewer` may locate and who shares at this moment."""
        return (await self._people(viewer))[1]

    async def _people(
        self, viewer: str,
    ) -> tuple[Reach, dict[str, PastPerson], frozenset[str]]:
        """What may be told, who of it shares now, and of whom a circle's sharing is unknown."""
        reach = await self._positions.reach(viewer)
        admitted = reach.people
        names, targets = await self._positions.position_targets(sorted(admitted), admitted)
        read = await self._store.read_positions(targets) if targets else {}
        return reach, *await self._sharing(reach, names, targets, read)

    def _together(self, days: PastDays, reach: Reach) -> tuple[ShownTogether, ...]:
        """The times together in `days`, each of people of whom that may be told as one."""
        found = together(days.stays, among=reach.together,
                         radius_m=self._sources.together_radius_m,
                         min_overlap_ms=self._sources.together_min_ms)
        return tuple(met for met in found if reach.tells({p.person_id for p in met.people}))

    async def _sharing(
        self, reach: Reach, names: Mapping[str, str | None], targets: Sequence[PositionTarget],
        read: Mapping[str, MemberPositionData],
    ) -> tuple[dict[str, PastPerson], frozenset[str]]:
        """Who of them shares now, and of whom that is unknown; the viewer themselves always is."""
        people: dict[str, PastPerson] = {}
        unsure: set[str] = set()
        for target in targets:
            person_id = target.person_id
            states = {circle: read[person_id].states.get(circle, WireState.UNAVAILABLE)
                      for circle in target.circles}
            sharing = frozenset(c for c, state in states.items()
                                if state not in _NOT_SHARED or person_id == reach.viewer)
            if WireState.UNAVAILABLE in states.values() and person_id != reach.viewer:
                unsure.add(person_id)
            if not sharing:
                continue
            people[person_id] = PastPerson(
                person_id=person_id, name=names[person_id], subject_ids=target.identity_ids,
                circles=sharing, units=target.units,
                home_told=home_told(reach.viewer, person_id, reach.circles.values()),
            )
        return people, frozenset(unsure)

    async def _days(
        self, chosen: dict[str, PastPerson], start: int, end: int, now: datetime,
    ) -> PastDays:
        """The chosen people's window, read wide enough for the ends of its trips."""
        if not chosen or start >= _ms(now):
            return PastDays((), (), frozenset())
        lo, hi = start - MARGIN_MS, min(end + MARGIN_MS, _ms(now) + 1)
        times = await self._told(chosen, now, lo, hi)
        found = await self._sources.episodes.episodes(_targets(chosen), lo, hi)
        return past_days(chosen, times, found, from_ms=start, to_ms=end, now_ms=_ms(now))

    async def _told(
        self, people: Mapping[str, PastPerson], now: datetime, from_ms: int, to_ms: int,
        seen_from: Mapping[str, int] | None = None,
    ) -> dict[str, Told]:
        """Of each person, when both hold: shared and read."""
        readings = await self._sources.episodes.readings(
            _targets(people), from_ms, to_ms, now_ms=_ms(now),
            poll_gap_ms=self._sources.poll_gap_ms, seen_from=seen_from)
        kept = _ms(now - self._sources.kept)
        return {one: told(person, readings, (from_ms, to_ms), kept_ms=kept)
                for one, person in people.items()}

    async def _recheck(
        self, viewer: str, before: tuple[Reach, dict[str, PastPerson]], chosen: set[str],
    ) -> None:
        """Ask again what may be told and who shares, now that the rows are read."""
        reach, after, _ = await self._people(viewer)
        if reach.together != before[0].together or any(
                after.get(one) != before[1].get(one) for one in chosen | {viewer}):
            raise _Unsettled

    async def _answer(
        self, source: str, work: Callable[[datetime], Awaitable[tuple[T | None, bool]]],
    ) -> Read[T]:
        now = self._clock()
        try:
            payload, partial = await work(now)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log an id or a coordinate
            log.error("%s read failed: error=%s", source, type(exc).__name__)
            return self._read(ReadOutcome.UNAVAILABLE, None, now, source,
                              (source,))
        if payload is None:
            return self._read(ReadOutcome.NOTHING_FOUND, None, now, source, ())
        return self._read(ReadOutcome.OK, payload, now, source, (source,) if partial else ())

    @staticmethod
    def _read(
        outcome: ReadOutcome, payload: Any, now: datetime, source: str, failed: tuple[str, ...],
    ) -> Read[Any]:
        return Read(outcome=outcome, payload=payload, observed_at=now, source=source,
                    scope=_SELF_SCOPE, failed_sources=failed, complete=not failed)
