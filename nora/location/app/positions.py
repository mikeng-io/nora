"""Read use case for `presence` `positions`: map current positions under managed authority."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol

from nora.agent.whereis import STALE_AFTER_MS
from nora.domain.api import (
    MAX_PAGE_LIMIT,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.managed import CheckResult, room_scope_id
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope as ManagedScope
from nora.domain.management import ScopeKind as ManagedScopeKind
from nora.domain.presence import MemberPositionData, PositionTarget, PresencePositionsStore
from nora.location.domain.positions import (
    AdmittedPerson,
    NamedGround,
    PersonPosition,
    RoomKey,
    StayingNow,
    admitted_people,
    place_of,
    resolve_person_position,
)

log = logging.getLogger("nora.location.positions")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_POSITIONS_SOURCE = "presence.positions"
_STAYS_SOURCE = "presence.stays"
_PLACES_SOURCE = "presence.places"

NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]
CurrentCircles = Callable[[], Awaitable[Mapping[str, frozenset[str]]]]
LocationUnit = Callable[[str, str], str | None]
#: The saved places a viewer may see, through who they may see on the map now.
Grounds = Callable[
    [str, Mapping[str, AdmittedPerson]], Awaitable[Sequence[NamedGround]]]


class Staying(Protocol):
    async def __call__(
        self, viewer: str, admitted: Mapping[str, AdmittedPerson], names: Mapping[str, str | None],
        targets: Sequence[PositionTarget], read: Mapping[str, MemberPositionData],
        placed: Sequence[PersonPosition],
    ) -> tuple[Mapping[str, StayingNow], frozenset[str]]:
        """The stay each of the newest positions is in, by person, and everyone of whom that
        could not be told."""
        ...


def _now_utc() -> datetime:
    return datetime.now(UTC)


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access could not be checked, or changed in a way that makes this read incomplete."""


class PositionReads:
    """Read current positions under managed rooms, circles and rosters, rechecked before release."""

    def __init__(
        self,
        *,
        store: PresencePositionsStore,
        bindings: BindingStore,
        named_rooms: NamedRooms,
        current_circles: CurrentCircles,
        location_unit: LocationUnit,
        clock: Callable[[], datetime] = _now_utc,
        staying: Staying | None = None,
        grounds: Grounds | None = None,
    ) -> None:
        self._store = store
        self._bindings = bindings
        self._named_rooms = named_rooms
        self._current_circles = current_circles
        self._location_unit = location_unit
        self._clock = clock
        self._staying = staying
        self._grounds = grounds

    async def snapshot_access(self, viewer: str) -> dict[str, AdmittedPerson]:
        """Everyone `viewer` may see on the map now, asked anew on every call."""
        rooms = await self._named_rooms(viewer)
        if isinstance(rooms, CheckResult):
            raise _Unsettled
        if not any(self._location_unit(*room) for room in rooms):
            return {}  # Nobody can be shown, so the collector is asked nothing.
        circles = await self._current_circles()
        located = {ManagedScope(ManagedScopeKind.ROOM, room_scope_id(*room)): (room, unit)
                   for room in sorted(rooms) if (unit := self._location_unit(*room))}
        rosters = await self._bindings.rosters_of(located)
        people = await self._bindings.standings_of(
            {member.person_id for members in rosters.values() for member in members})
        room_rosters: dict[RoomKey, tuple[str, frozenset[str]]] = {}
        for scope, (room, unit) in located.items():
            if any(member.person_id not in people for member in rosters[scope]):
                raise _Unsettled
            room_rosters[room] = (unit, frozenset(
                people[member.person_id].person.person_id for member in rosters[scope]))
        return admitted_people(viewer, circles=circles, room_rosters=room_rosters)

    async def position_targets(
        self,
        ordered_ids: list[str],
        admitted: Mapping[str, AdmittedPerson],
    ) -> tuple[dict[str, str | None], list[PositionTarget]]:
        """The name and identity family of each of `ordered_ids` who is active and not held."""
        names: dict[str, str | None] = {}
        targets: list[PositionTarget] = []
        people = await self._bindings.standings_of(ordered_ids)
        for person_id in ordered_ids:
            standing = people.get(person_id)
            if standing is None or not standing.usable:
                continue
            names[person_id] = standing.person.display_name or None
            entry = admitted[person_id]
            targets.append(
                PositionTarget(
                    person_id=person_id,
                    identity_ids=standing.identity_ids,
                    circles=entry.circles,
                    units=entry.units,
                )
            )
        return names, targets

    async def _stays_now(
        self, viewer: str, admitted: dict[str, AdmittedPerson], names: dict[str, str | None],
        targets: list[PositionTarget], fetched: Mapping[str, MemberPositionData],
        observed_at: datetime,
    ) -> tuple[Mapping[str, StayingNow], frozenset[str]]:
        """The stays the positions are in, and of whom that is not known."""
        if self._staying is None:
            return {}, frozenset()
        placed = [resolve_person_position(
            target.person_id, names[target.person_id], circles=target.circles,
            data=fetched.get(target.person_id), observed_at=observed_at,
            stale_after_ms=STALE_AFTER_MS) for target in targets]
        try:
            return await self._staying(viewer, admitted, names, targets, fetched, placed)
        except Exception as exc:  # noqa: BLE001 — never log coordinates or ids
            log.error("%s read failed: error=%s", _STAYS_SOURCE, type(exc).__name__)
            return {}, frozenset(names)

    async def _places(
        self, viewer: str, admitted: Mapping[str, AdmittedPerson],
    ) -> Sequence[NamedGround] | None:
        """The places somebody may be at, and None where they could not be read."""
        if self._grounds is None:
            return ()
        try:
            return await self._grounds(viewer, admitted)
        except Exception as exc:  # noqa: BLE001 — never log coordinates or ids
            log.error("%s read failed: error=%s", _PLACES_SOURCE, type(exc).__name__)
            return None

    async def list_positions(self, viewer: str) -> Read[Page[PersonPosition]]:
        """List current positions for every person `viewer` may see now, capped at
        `MAX_PAGE_LIMIT` and revalidated against rooms, circles and rosters before release."""
        observed_at = self._clock()
        try:
            before = await self.snapshot_access(viewer)
            ordered_before = sorted(before)[:MAX_PAGE_LIMIT]
            names, targets = await self.position_targets(ordered_before, before)
            fetched = await self._store.read_positions(targets)
            staying, unread = await self._stays_now(
                viewer, before, names, targets, fetched, observed_at)
            after = await self.snapshot_access(viewer)
            if set(after) - set(before):
                raise _Unsettled
            kept_ids = sorted(after)
            complete = len(kept_ids) <= MAX_PAGE_LIMIT
            page_ids = kept_ids[:MAX_PAGE_LIMIT]
            # A stay is told only through the very access that it was read with.
            changed = {one for one in page_ids if after[one] != before.get(one)}
            staying = {one: stay for one, stay in staying.items() if one not in changed}
            unread = (unread | changed) & set(page_ids)
            fetched_ids = {target.person_id for target in targets}
            for person_id in page_ids:
                if person_id not in fetched_ids:
                    raise _Unsettled
                if after[person_id].circles - before[person_id].circles:
                    raise _Unsettled
                if after[person_id].units != before[person_id].units:
                    raise _Unsettled
            # Asked through the access of the release, so no place is named that was just lost.
            places = await self._places(viewer, after)
            items = tuple(
                replace(
                    found := resolve_person_position(
                        person_id,
                        names[person_id],
                        circles=after[person_id].circles,
                        data=fetched.get(person_id),
                        observed_at=observed_at,
                        stale_after_ms=STALE_AFTER_MS,
                    ),
                    staying=staying.get(person_id),
                    place=place_of(found.position, staying.get(person_id), places or ()),
                )
                for person_id in page_ids
            )
            failed = tuple(source for source, missing in (
                (_STAYS_SOURCE, bool(unread)), (_PLACES_SOURCE, places is None)) if missing)
            return Read(
                outcome=ReadOutcome.OK,
                payload=Page(
                    items=items,
                    order="person_id",
                    next_cursor=None,
                    complete=complete,
                ),
                observed_at=observed_at,
                source=_POSITIONS_SOURCE,
                scope=_SELF_SCOPE,
                failed_sources=failed,
                complete=not failed,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed; never log coordinates or ids
            log.error("%s read failed: error=%s", _POSITIONS_SOURCE, type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE,
                payload=None,
                observed_at=observed_at,
                source=_POSITIONS_SOURCE,
                scope=_SELF_SCOPE,
                failed_sources=(_POSITIONS_SOURCE,),
                complete=False,
            )
