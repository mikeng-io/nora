"""Saved places for one signed-in person, as far as their own clearance opens them: those people
saved for a unit and the provider's, and saving, renaming or removing one of a unit's. Any other
does not exist for them: the list, the item and an operation answer as if it were not there."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from nora.domain.api import (
    InvalidCursorError,
    OperationAnswer,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.clearance import Clearance
from nora.domain.lineage import split_room
from nora.domain.managed import PersonLifecycle, room_scope_id
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope as ManagedScope
from nora.domain.management import ScopeKind as ManagedScopeKind
from nora.location.app.positions import PositionReads, circles_named
from nora.location.domain.page_limits import home_told
from nora.location.domain.positions import NamedGround, Reach, RoomKey
from nora.location.domain.saved_places import (
    CircleScope,
    PlaceAsk,
    PlaceCommitUncertainError,
    PlaceReason,
    PlaceRecord,
    PlaceStore,
    PlacesView,
    ProvidedPlace,
    Resident,
    Saver,
    ShownPlace,
    may_alter,
    room_of,
    shown_to,
)

log = logging.getLogger("nora.location.places")

_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "presence.places"
_ORDER = "id"
#: How long a stream's check waits for the circles, which the collector holds.
PATIENCE_SECONDS = 2.0

#: The units a person is a member of now, asked in one question.
MemberUnits = Callable[[str], Awaitable[tuple[str, ...]]]
#: The unit of a room where location is on, by its platform and address.
LocationUnit = Callable[[str, str], str | None]
Answer = OperationAnswer[PlaceRecord]


def _now() -> datetime:
    return datetime.now(UTC)


class _AccessMovedError(Exception):
    """More may be seen after the read than before it, so the read is not the whole answer."""


def _after(cursor: str | None) -> str:
    if cursor is None:
        return ""
    place = decode_cursor(cursor)
    if set(place) != {"id"} or not isinstance(place["id"], str):
        raise InvalidCursorError("invalid cursor")
    return place["id"]


def _units_open(clearances: Mapping[str, Clearance]) -> frozenset[str]:
    """The units whose saved places may be known."""
    return frozenset(unit for unit, clearance in clearances.items() if clearance.permits(
        None, origin=None, source="presence_places"))


def _circles_told(reach: Reach) -> dict[CircleScope, frozenset[str]]:
    """Each circle whose places may be named, with the people of it whose home may be told."""
    return {(circle, unit): frozenset(
        person for person in reach.circles[circle] if reach.clearances[unit].locates((person,))
        and home_told(reach.viewer, person, reach.circles.values()))
        for circle, unit in circles_named(reach)}


def _residents(
    copies: Iterable[ProvidedPlace], homes: Mapping[tuple[CircleScope, str], frozenset[str]],
    told: Mapping[CircleScope, frozenset[str]],
) -> list[str]:
    """Who lives at a place and may be told, over every unit's copy the viewer may see."""
    return sorted({person for row in copies
                   for person in homes.get((row.scope, row.place_id), frozenset())
                   & told[row.scope]})


class PlaceReads:
    """Reads the places a viewer may see, asking access again before release."""

    def __init__(
        self, *, store: PlaceStore, positions: PositionReads, bindings: BindingStore,
        member_units: MemberUnits, location_unit: LocationUnit,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._store = store
        self._positions = positions
        self._bindings = bindings
        self._member_units = member_units
        self._location_unit = location_unit
        self._clock = clock

    async def units(self, viewer: str) -> frozenset[str]:
        """The units `viewer` belongs to now, in which they may save a place and change one."""
        return frozenset(await self._member_units(viewer))

    async def open_units(self, viewer: str) -> frozenset[str]:
        """The units whose own places `viewer` may know now, whoever says where they are."""
        return _units_open(await self._positions.clearances(viewer))

    async def view(self, viewer: str) -> PlacesView:
        """Where `viewer` sees places now; raises when that cannot be read."""
        reach = await self._positions.reach(viewer)
        return PlacesView(_units_open(reach.clearances), _circles_told(reach))

    async def grounds(self, reach: Reach) -> list[NamedGround]:
        """The places that may be named within `reach`, for what somebody is at."""
        return [*await self._store.of_units(_units_open(reach.clearances)),
                *await self._store.provided(circles_named(reach))]

    async def _rooms(self, reach: Reach) -> dict[str, dict[RoomKey, frozenset[str]]]:
        """In each unit the rooms of the viewer's where location is on, with who is listed there."""
        located = {
            ManagedScope(ManagedScopeKind.ROOM, room_scope_id(platform, address)):
            ((platform, address), unit)
            for unit, clearance in reach.clearances.items()
            for platform, address in map(split_room, sorted(
                clearance.rooms - clearance.here - clearance.open_to_anyone))
            if platform is not None and self._location_unit(platform, address) == unit}
        found: dict[str, dict[RoomKey, frozenset[str]]] = {}
        listed = await self._bindings.rosters_of(located) if located else {}
        for scope, (room, unit) in located.items():
            known = reach.clearances[unit].aliases
            found.setdefault(unit, {})[room] = frozenset(
                known.get(member.person_id, member.person_id) for member in listed[scope])
        return found

    async def saver(self, saved_by: str) -> Saver | None:
        """Who saved a place, as they are now; None once they are no active person."""
        person_id = await self._bindings.canonical_person(saved_by)
        person = None if person_id is None else await self._bindings.person(person_id)
        if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
            return None
        return Saver(person.person_id, person.display_name or None,
                     await self.units(person.person_id))

    async def shown(self, viewer: str) -> list[ShownPlace]:
        """Every place `viewer` may see now, by id; raises when that cannot be read."""
        reach = await self._positions.reach(viewer)
        units, told, admitted = _units_open(reach.clearances), _circles_told(reach), reach.people
        saved = await self._store.of_units(units)
        savers = {known: await self.saver(known) for known in {row.saved_by for row in saved}}
        provided = await self._store.provided(frozenset(told))
        names, targets = await self._positions.position_targets(sorted(admitted), admitted)
        ids = {target.person_id: target.identity_ids for target in targets}
        homes = await self._store.homes_of({
            scope: tuple(Resident(p, ids[p]) for p in sorted(told[scope]) if p in ids)
            for scope in {row.scope for row in provided}})
        rooms = await self._rooms(reach) if provided else {}
        # Asked once more, last: only what is still allowed is told.
        now = await self.view(viewer)
        if not (now.units <= units and now.circles.keys() <= told.keys() and all(
                people <= told[scope] for scope, people in now.circles.items())):
            raise _AccessMovedError
        shown = [shown_to(viewer, row, savers[row.saved_by])
                 for row in saved if row.unit in now.units]
        copies: dict[str, list[ProvidedPlace]] = {}
        for copy in sorted(provided, key=lambda row: row.unit):
            if copy.scope in now.circles:
                copies.setdefault(copy.id, []).append(copy)
        for place, held in copies.items():
            first, residents = held[0], _residents(held, homes, now.circles)
            shown.append(ShownPlace(
                id=place, name=first.name, lat=first.lat, lng=first.lng, radius_m=first.radius_m,
                room=room_of(reach.circles[first.circle_id], rooms.get(first.unit, {})),
                units=frozenset(row.unit for row in held),
                kind="home" if residents else "saved",
                people=tuple((person, names[person]) for person in residents)))
        return sorted(shown, key=lambda place: place.id)

    async def list(
        self, viewer: str, *, cursor: str | None, limit: int,
    ) -> Read[Page[ShownPlace]]:
        """A page of the places `viewer` may see, by id."""
        after = _after(cursor)
        try:
            # ponytail: every place the viewer may see is read; a unit keeps a few dozen.
            rest = [place for place in await self.shown(viewer) if place.id > after]
        except Exception as exc:  # noqa: BLE001 — fail closed; names no place and nobody
            return self._unavailable(exc)
        items = tuple(rest[:limit])
        more = encode_cursor({"id": items[-1].id}) if len(rest) > limit else None
        return Read(outcome=ReadOutcome.OK, payload=Page(items, _ORDER, more),
                    observed_at=self._clock(), source=_SOURCE, scope=_SCOPE)

    async def item(self, viewer: str, place_id: str) -> Read[ShownPlace]:
        """One place `viewer` may see; any other is nothing found, whether or not it exists."""
        try:
            found = next((p for p in await self.shown(viewer) if p.id == place_id), None)
        except Exception as exc:  # noqa: BLE001 — fail closed; names no place and nobody
            return self._unavailable(exc)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
                    payload=found, observed_at=self._clock(), source=_SOURCE, scope=_SCOPE)

    def _unavailable(self, exc: Exception) -> Read[Any]:
        log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=self._clock(),
                    source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)


class PlaceOperations:
    """Saves a place for a unit of the actor's, and renames or removes one."""

    def __init__(
        self, *, store: PlaceStore, reads: PlaceReads, clock: Callable[[], datetime] = _now,
    ) -> None:
        self._store = store
        self._reads = reads
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, record: PlaceRecord | None) -> Answer:
        failed = record is None
        return OperationAnswer(
            outcome=outcome, payload=record, observed_at=self._clock(), source=_SOURCE,
            scope=_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    async def apply(self, actor: str, ask: PlaceAsk) -> Answer:
        """Apply `ask` once for `actor`; the same identity again answers its first record."""
        try:
            record = await self._store.recorded(actor, ask.id)
            if record is None:
                record = await self._apply(actor, ask)
        except PlaceCommitUncertainError as exc:
            log.error("place operation commit uncertain: kind=%s error=%s", ask.kind,
                      type(exc.__cause__ or exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, None)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging what was asked
            log.error("place operation failed: kind=%s error=%s", ask.kind, type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, None)
        if record.digest != ask.digest():
            # A conflict changes nothing and is never recorded over the first record.
            record = self._refused(actor, ask, "operation_conflict")
        return self._answer(OperationOutcome(record.outcome), record)

    async def _apply(self, actor: str, ask: PlaceAsk) -> PlaceRecord:
        # Asked once, right before the effect: what follows is one transaction.
        units = await self._reads.units(actor)
        if ask.kind == "save_place":
            if ask.unit in units:
                return await self._store.save(actor, ask)
            return await self._store.reject(self._refused(actor, ask, "no_such_unit"))
        place = next((p for p in await self._store.of_units(units) if p.id == ask.subject), None)
        if place is not None and may_alter(
                ask.kind, actor, place, await self._reads.saver(place.saved_by)):
            return await self._store.alter(actor, ask, place.unit)
        return await self._store.reject(
            self._refused(actor, ask, "no_such_place" if place is None else "not_yours"))

    def _refused(self, actor: str, ask: PlaceAsk, reason: PlaceReason) -> PlaceRecord:
        return PlaceRecord(
            actor=actor, id=ask.id, kind=ask.kind, digest=ask.digest(), reason=reason,
            outcome="denied" if reason == "not_yours" else "rejected", subject=ask.subject,
            recorded_at=self._clock())

    async def get_operation(self, actor: str, operation_id: str) -> Read[PlaceRecord]:
        """The actor's own record, and nothing found for anybody else's."""
        observed = self._clock()
        try:
            record = await self._store.recorded(actor, operation_id)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("place operation read failed: error=%s", type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed,
                        source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if record is None else ReadOutcome.OK,
                    payload=record, observed_at=observed, source=_SOURCE, scope=_SCOPE)


class PlaceChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience`. Circles are read from the collector, so one
    that is away takes its places from an open map and never ends the whole connection."""

    def __init__(self, reads: PlaceReads, *, patience: float = PATIENCE_SECONDS) -> None:
        self._reads = reads
        self._patience = patience

    async def reach(self, person_id: str) -> PlacesView | None:
        try:
            units = await self._reads.open_units(person_id)
        except Exception as exc:  # noqa: BLE001 — no answer is no reach; names no person
            log.info("places audience unanswered: %s", type(exc).__name__)
            return None
        try:
            return await asyncio.wait_for(self._reads.view(person_id), self._patience)
        except Exception:  # noqa: BLE001 — unread is unseen; a look repeats, so it logs nothing
            return PlacesView(units, {})
