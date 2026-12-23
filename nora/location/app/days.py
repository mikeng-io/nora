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
from nora.domain.mobility import DWELL_CAP_MS
from nora.domain.past_days import EpisodeTarget, PastDayStore, RecordedAudiences, TripTime
from nora.domain.presence import (
    MemberPositionData,
    PositionTarget,
    PresencePositionsStore,
    WireState,
)
from nora.location.app.positions import LocationUnit, PositionReads
from nora.location.domain.days import (
    MARGIN_MS,
    MAX_WINDOW,
    Allowed,
    DayCursor,
    PastDays,
    PastPerson,
    ShownStay,
    ShownTogether,
    ShownTrip,
    allowed_times,
    past_days,
    staying_now,
    together,
)
from nora.location.domain.positions import AdmittedPerson, PersonPosition, StayingNow

log = logging.getLogger("nora.location.days")

T = TypeVar("T")
AnyShown = TypeVar("AnyShown", ShownStay, ShownTrip, ShownTogether)

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_NOT_SHARED = frozenset({WireState.SHARING_OFF, WireState.UNAVAILABLE})
ORDER = "since desc,id"
#: A position older than this says nothing of where somebody is staying now.
_NOW_WITHIN = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class DaySources:
    """What past days are read from, and the installation's own settings for them."""

    episodes: PastDayStore
    audiences: RecordedAudiences
    timezone: str
    #: How long positions are kept: an older day cannot be shown through what its circle saw.
    kept: timedelta
    together_radius_m: float
    together_min_ms: int


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """What the read needs could not be told, or changed while it ran."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _target_order(target: EpisodeTarget) -> tuple[str, str, str]:
    return target.person_id, target.circle_id, target.unit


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
                if days.unread:
                    raise _Unsettled
                return None, False
            (drawn,) = await self._drawn([trip])
            await self._recheck(viewer, people, {owner.person_id})
            return drawn, False

        return await self._answer("presence.trips", work)

    async def staying(
        self, viewer: str, admitted: Mapping[str, AdmittedPerson], names: Mapping[str, str],
        targets: Sequence[PositionTarget], read: Mapping[str, MemberPositionData],
        placed: Sequence[PersonPosition],
    ) -> dict[str, StayingNow]:
        """The stay each newest position is in, through the audience of the stay's own time."""
        now = self._clock()
        recent = {p.person_id: p.position for p in placed if p.position is not None
                  and now - p.position.taken_at < _NOW_WITHIN}
        everyone, _ = await self._sharing(admitted, names, targets, read)
        people = {k: p for k, p in everyone.items() if k in recent}
        if not people:
            return {}
        oldest = min(_ms(position.taken_at) for position in recent.values())
        found = await self._sources.episodes.episodes(sorted({
            EpisodeTarget(p.person_id, p.subject_ids, circle, unit)
            for p in people.values() for circle in p.circles for _, unit in p.rooms
        }, key=_target_order), oldest, _ms(now), margin_ms=DWELL_CAP_MS + 1)
        if not found.stays:
            return {}
        start = max(min(row.started_ms for row in found.stays), _ms(now - MAX_WINDOW))
        spans = await self._sources.audiences(
            sorted({room for p in people.values() for room, _ in p.rooms}), start, _ms(now) + 1)
        asker = everyone.get(viewer) or await self._asker(viewer)
        out: dict[str, StayingNow] = {}
        for person_id, person in people.items():
            position = recent[person_id]
            staying = staying_now(
                person, (row for row in found.stays if row.person_id == person_id),
                allowed_times(asker, person, spans).grants,
                (position.latitude, position.longitude), _ms(position.taken_at))
            if staying is not None:
                out[person_id] = staying
        return out

    async def _drawn(self, trips: Sequence[ShownTrip]) -> list[ShownTrip]:
        """The trips with their lines, read together."""
        lines = await self._sources.episodes.lines([
            TripTime(t.id, EpisodeTarget(
                t.person.person_id, t.person.subject_ids, g.circle_id, g.unit), t.from_ms, t.to_ms)
            for t in trips for g in t.grants])
        if any(not lines.get(t.id) for t in trips):
            raise _Unsettled
        return [replace(t, line=lines[t.id]) for t in trips]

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
                raise _Unsettled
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

    async def _people(self, viewer: str) -> tuple[dict[str, PastPerson], frozenset[str]]:
        """Who may be seen and shares now, and of whom that cannot be told."""
        admitted = await self._positions.snapshot_access(viewer)
        names, targets = await self._positions.resolve_targets(sorted(admitted), admitted)
        read = await self._store.read_positions(targets) if targets else {}
        return await self._sharing(admitted, names, targets, read)

    async def _sharing(
        self, admitted: Mapping[str, AdmittedPerson], names: Mapping[str, str],
        targets: Sequence[PositionTarget], read: Mapping[str, MemberPositionData],
    ) -> tuple[dict[str, PastPerson], frozenset[str]]:
        people: dict[str, PastPerson] = {}
        unsure: set[str] = set()
        for target in targets:
            person_id = target.person_id
            states = {circle: read[person_id].states.get(circle, WireState.UNAVAILABLE)
                      for circle in target.circles}
            sharing = frozenset(c for c, state in states.items() if state not in _NOT_SHARED)
            if not sharing:
                if WireState.UNAVAILABLE in states.values():
                    unsure.add(person_id)
                continue
            rooms = tuple((room, unit) for room in sorted(admitted[person_id].rooms)
                          if (unit := self._location_unit(*room)))
            people[person_id] = PastPerson(
                person_id=person_id, name=names[person_id], subject_ids=target.identity_ids,
                circles=sharing, rooms=rooms,
                accounts=frozenset(
                    (account.platform, identifier.value)
                    for account in await self._bindings.accounts_for(person_id)
                    for identifier in account.identifiers),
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
        kept = _ms(now - self._sources.kept)
        rooms = sorted({room for p in chosen.values() for room, _ in p.rooms})
        spans = await self._sources.audiences(rooms, lo, hi)
        # The viewer who does not share themselves is still who is asking.
        asker = people.get(viewer) or await self._asker(viewer)
        allowed: dict[str, Allowed] = {}
        for person_id, person in chosen.items():
            allowed[person_id] = allowed_times(asker, person, spans).kept_from(kept)
        targets = sorted({
            EpisodeTarget(p.person_id, p.subject_ids, g.circle_id, g.unit)
            for p in chosen.values() for g in allowed[p.person_id].grants
        }, key=_target_order)
        found = await self._sources.episodes.episodes(
            targets, start, min(end, _ms(now)), margin_ms=MARGIN_MS)
        return past_days(chosen, allowed, found, from_ms=start, to_ms=end, now_ms=_ms(now))

    async def _asker(self, viewer: str) -> PastPerson:
        family = await self._bindings.identity_ids(viewer)
        if not family:
            raise _Unsettled
        accounts = await self._bindings.accounts_for(viewer)
        return PastPerson(viewer, "", family, frozenset(), (), frozenset(
            (a.platform, i.value) for a in accounts for i in a.identifiers))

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
