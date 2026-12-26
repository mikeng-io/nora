"""Read use cases for `presence` `stays`, `trips` and `times-together`: where the people a
viewer may see were, through the audience recorded for that time and the one now."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from nora.domain.api import Page, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.managed_ports import BindingStore
from nora.domain.mobility import CHUNK_GAP_MS, DWELL_CAP_MS
from nora.domain.past_days import (
    AudienceSpan,
    EpisodeTarget,
    PastDayStore,
    RecordedAudiences,
    TripTime,
)
from nora.domain.presence import (
    MemberPositionData,
    PositionTarget,
    PresencePositionsStore,
    WireState,
)
from nora.location.app.positions import LocationUnit, PositionReads
from nora.location.domain.days import (
    MARGIN_MS,
    Allowed,
    DayCursor,
    PastDays,
    PastPerson,
    ShownStay,
    ShownTogether,
    ShownTrip,
    Told,
    allowed_times,
    arrived_there,
    past_days,
    reaching,
    staying_now,
    together,
    told,
)
from nora.location.domain.positions import AdmittedPerson, PersonPosition, StayingNow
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
    audiences: RecordedAudiences
    timezone: str
    #: How long positions are kept: an older day cannot be shown through what its circle saw.
    kept: timedelta
    #: The longest quiet between two readings of a circle that is read without a break.
    poll_gap_ms: int
    together_radius_m: float
    together_min_ms: int
    #: What finds a ride in a silent stretch, where an installed plugin knows the railway.
    rides: RideGuesser | None = None


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """What the read needs could not be told, or changed while it ran."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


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


def _targets(
    people: Mapping[str, PastPerson], times: Mapping[str, Allowed] | Mapping[str, Told],
) -> list[EpisodeTarget]:
    return sorted({
        EpisodeTarget(p.person_id, p.subject_ids, g.circle_id, g.unit)
        for p in people.values() for g in times[p.person_id].grants
    }, key=_target_order)


class PastDayReads:
    def __init__(
        self, *, sources: DaySources, positions: PositionReads, store: PresencePositionsStore,
        bindings: BindingStore, location_unit: LocationUnit,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._sources = sources
        self._positions = positions
        self._store = store
        self._bindings = bindings
        self._location_unit = location_unit
        self._clock = clock

    async def stays(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int,
    ) -> Read[Page[ShownStay]]:
        return await self._page("presence.stays", viewer, since, until, person, cursor, limit,
                                lambda days: days.stays)

    async def trips(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int, lines: bool = False,
    ) -> Read[Page[ShownTrip]]:
        return await self._page("presence.trips", viewer, since, until, person, cursor, limit,
                                lambda days: days.trips, fill=self._drawn if lines else None)

    async def times_together(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
        cursor: str | None, limit: int,
    ) -> Read[Page[ShownTogether]]:
        def met(days: PastDays) -> tuple[ShownTogether, ...]:
            found = together(days.stays, radius_m=self._sources.together_radius_m,
                             min_overlap_ms=self._sources.together_min_ms)
            return tuple(t for t in found
                         if person is None or person in {p.person_id for p in t.people})

        # Everybody's stays are read: who else was there is the answer.
        return await self._page("presence.times-together", viewer, since, until, None, cursor,
                                limit, met, asked_of=person)

    async def statistics(
        self, viewer: str, *, since: datetime, until: datetime, person: str | None,
    ) -> Read[Page[Spent]]:
        """How everybody the viewer may see spent the window, or `person` alone."""
        async def work(now: datetime) -> tuple[Page[Spent] | None, bool]:
            people, unsure = await self._people(viewer)
            start, end = _ms(since), min(_ms(until), _ms(now))
            # Everybody's stays are read here too, for whom they were with.
            days = await self._days(people, viewer, people, start, end, now)
            met = together(days.stays, radius_m=self._sources.together_radius_m,
                           min_overlap_ms=self._sources.together_min_ms)
            asked = [p for k, p in sorted(people.items()) if person is None or k == person]
            items = tuple(found for one in asked if (found := spent(
                one, days.stays, days.trips, met, from_ms=start, to_ms=end,
                timezone=self._sources.timezone)) is not None)
            partial = any(person in (None, one) for one in (*days.unread, *unsure))
            if not items and partial:
                _some_told(days, people, unsure, person)
            await self._recheck(viewer, people, set(people))
            return Page(items=items, order="person", next_cursor=None,
                        complete=not partial), partial

        return await self._answer("presence.statistics", work)

    async def trip(self, viewer: str, *, trip_id: str) -> Read[ShownTrip]:
        """One trip with its line. One the viewer may not see is not told from none."""
        async def work(now: datetime) -> tuple[ShownTrip | None, bool]:
            people, unsure = await self._people(viewer)
            found = await self._sources.episodes.trip(trip_id)
            if found is None:
                return None, False
            subject, start, end = found
            owner = next((p for p in people.values() if subject in p.subject_ids), None)
            if owner is None:
                if await self._bindings.canonical_person(subject) in unsure:
                    raise _Unsettled
                return None, False
            days = await self._days(people, viewer, {owner.person_id: owner}, start, end + 1, now)
            trip = next((t for t in days.trips if trip_id in t.ids), None)
            if trip is None:
                if days.unread or owner.person_id in unsure:
                    raise _Unsettled
                return None, False
            (drawn,) = await self._drawn([trip])
            await self._recheck(viewer, people, {owner.person_id})
            return drawn, False

        return await self._answer("presence.trips", work)

    async def staying(
        self, viewer: str, admitted: Mapping[str, AdmittedPerson], names: Mapping[str, str | None],
        targets: Sequence[PositionTarget], read: Mapping[str, MemberPositionData],
        placed: Sequence[PersonPosition],
    ) -> tuple[dict[str, StayingNow], frozenset[str]]:
        """The stay each newest position is in, by the rule of a past stay, and everyone of whom
        that could not be told."""
        now = self._clock()
        recent = {p.person_id: p.position for p in placed if p.position is not None
                  and now - p.position.taken_at < _NOW_WITHIN}
        everyone, unsure = await self._sharing(admitted, names, targets, read)
        people = {k: p for k, p in everyone.items() if k in recent}
        if not people:
            return {}, frozenset()
        asked = sorted({
            EpisodeTarget(p.person_id, p.subject_ids, circle, unit)
            for p in people.values() for circle in p.circles for _, unit in p.rooms
        }, key=_target_order)
        taken = {one: _ms(recent[one].taken_at) for one in people}
        earliest = _ms(now - _SINCE_WITHIN)
        came = {one: max(_ms(at), earliest) for one in people
                if (at := recent[one].arrived_at) is not None}
        found = await self._sources.episodes.episodes(
            asked, min((min(taken.values()) - CHUNK_GAP_MS - 1, *came.values())), _ms(now),
            trips=False)
        reached = {one: reaching(
            (row for row in found.stays if row.person_id == one),
            (recent[one].latitude, recent[one].longitude), at) for one, at in taken.items()}
        # Each person's positions are read from the beginning of their own stay only.
        begun = {one: max(min(row.started_ms for row in holding or ended), earliest)
                 for one, (holding, ended) in reached.items() if holding or ended}
        # A little further, to learn whether the time before a stay could have been told.
        start = min(*taken.values(), *begun.values(), *came.values(),
                    _ms(now)) - DWELL_CAP_MS
        spans = await self._sources.audiences(
            sorted({room for p in people.values() for room, _ in p.rooms}), start, _ms(now) + 1)
        asker = everyone.get(viewer) or await self._asker(viewer)
        times = await self._told(asker, people, spans, now, start, _ms(now) + 1, begun)
        out: dict[str, StayingNow] = {}
        unread: set[str] = set()
        for person_id in people:
            staying, unknown = staying_now(
                *reached[person_id], times[person_id], taken[person_id],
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
        cursor: str | None, limit: int, pick: Callable[[PastDays], Sequence[AnyShown]],
        asked_of: str | None = None,
        fill: Callable[[Sequence[AnyShown]], Awaitable[Sequence[AnyShown]]] | None = None,
    ) -> Read[Page[AnyShown]]:
        start, end = _ms(since), _ms(until)
        asked = f"{source}|{start}|{end}|{person or asked_of or ''}"
        after = None if cursor is None else DayCursor.parse(cursor, asked)

        async def work(now: datetime) -> tuple[Page[AnyShown] | None, bool]:
            people, unsure = await self._people(viewer)
            chosen = {k: p for k, p in people.items() if person is None or k == person}
            days = await self._days(people, viewer, chosen, start, end, now)
            partial = bool(days.unread) or any(
                (person or asked_of) in (None, one) for one in unsure)
            items = sorted(pick(days), key=lambda item: (-item.from_ms, item.id))
            if not items and partial:
                _some_told(days, chosen, unsure, person or asked_of)
            if after is not None:
                items = [i for i in items if (-i.from_ms, i.id) > (-after.from_ms, after.id)]
            page: Sequence[AnyShown] = items[:limit]
            follows = DayCursor(asked, page[-1].from_ms, page[-1].id).token() if len(
                items) > limit else None
            if fill is not None:
                page = await fill(page)
            await self._recheck(viewer, people, set(chosen))
            return Page(items=tuple(page), order=ORDER, next_cursor=follows,
                        complete=not partial), partial

        return await self._answer(source, work)

    async def shared_now(self, viewer: str) -> dict[str, PastPerson]:
        """Who `viewer` may see and who shares at this moment."""
        return (await self._people(viewer))[0]

    async def _people(self, viewer: str) -> tuple[dict[str, PastPerson], frozenset[str]]:
        """Who may be seen and shares now, and of whom a circle's sharing cannot be told."""
        admitted = await self._positions.snapshot_access(viewer)
        names, targets = await self._positions.position_targets(sorted(admitted), admitted)
        read = await self._store.read_positions(targets) if targets else {}
        return await self._sharing(admitted, names, targets, read)

    async def _sharing(
        self, admitted: Mapping[str, AdmittedPerson], names: Mapping[str, str | None],
        targets: Sequence[PositionTarget], read: Mapping[str, MemberPositionData],
    ) -> tuple[dict[str, PastPerson], frozenset[str]]:
        people: dict[str, PastPerson] = {}
        unsure: set[str] = set()
        accounts = await self._bindings.identifiers_of([t.person_id for t in targets])
        for target in targets:
            person_id = target.person_id
            states = {circle: read[person_id].states.get(circle, WireState.UNAVAILABLE)
                      for circle in target.circles}
            sharing = frozenset(c for c, state in states.items() if state not in _NOT_SHARED)
            if WireState.UNAVAILABLE in states.values():
                unsure.add(person_id)
            if not sharing:
                continue
            rooms = tuple((room, unit) for room in sorted(admitted[person_id].rooms)
                          if (unit := self._location_unit(*room)))
            people[person_id] = PastPerson(
                person_id=person_id, name=names[person_id], subject_ids=target.identity_ids,
                circles=sharing, rooms=rooms,
                accounts=accounts.get(person_id, frozenset()),
            )
        return people, frozenset(unsure)

    async def _days(
        self, people: dict[str, PastPerson], viewer: str, chosen: dict[str, PastPerson],
        start: int, end: int, now: datetime,
    ) -> PastDays:
        """The chosen people's window, read wide enough for the ends of its trips."""
        if not chosen or start >= _ms(now):
            return PastDays((), (), frozenset())
        lo, hi = start - MARGIN_MS, min(end + MARGIN_MS, _ms(now) + 1)
        rooms = sorted({room for p in chosen.values() for room, _ in p.rooms})
        spans = await self._sources.audiences(rooms, lo, hi)
        # The viewer who does not share themselves is still who is asking.
        asker = people.get(viewer) or await self._asker(viewer)
        times = await self._told(asker, chosen, spans, now, lo, hi)
        found = await self._sources.episodes.episodes(_targets(chosen, times), lo, hi)
        return past_days(chosen, times, found, from_ms=start, to_ms=end, now_ms=_ms(now))

    async def _told(
        self, asker: PastPerson, people: Mapping[str, PastPerson],
        spans: Sequence[AudienceSpan], now: datetime, from_ms: int, to_ms: int,
        seen_from: Mapping[str, int] | None = None,
    ) -> dict[str, Told]:
        """Of each person, when all of it holds: granted, shared and read."""
        kept = _ms(now - self._sources.kept)
        allowed = {one: allowed_times(asker, person, spans).kept_from(kept)
                   for one, person in people.items()}
        readings = await self._sources.episodes.readings(
            _targets(people, allowed), from_ms, to_ms, now_ms=_ms(now),
            poll_gap_ms=self._sources.poll_gap_ms, seen_from=seen_from)
        return {one: told(allowed[one], person, readings, (from_ms, to_ms))
                for one, person in people.items()}

    async def _asker(self, viewer: str) -> PastPerson:
        family = await self._bindings.identity_ids(viewer)
        if not family:
            raise _Unsettled
        accounts = await self._bindings.identifiers_of([viewer])
        return PastPerson(viewer, "", family, frozenset(), (), accounts.get(viewer, frozenset()))

    async def _recheck(
        self, viewer: str, before: dict[str, PastPerson], chosen: set[str],
    ) -> None:
        """Ask again who may be seen and shares, now that the rows are read."""
        after, _ = await self._people(viewer)
        if any(after.get(one) != before.get(one) for one in chosen | {viewer}):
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
