"""Read use case for `presence` `positions`: map current positions under managed authority."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime

from nora.agent.whereis import STALE_AFTER_MS
from nora.domain.api import (
    MAX_PAGE_LIMIT,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.managed import CheckResult, PersonLifecycle, room_scope_id
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope as ManagedScope
from nora.domain.management import ScopeKind as ManagedScopeKind
from nora.domain.presence import PositionTarget, PresencePositionsStore
from nora.location.domain.positions import (
    AdmittedPerson,
    PersonPosition,
    RoomKey,
    admitted_people,
    resolve_person_position,
)

log = logging.getLogger("nora.location.positions")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_POSITIONS_SOURCE = "presence.positions"

NamedRooms = Callable[[str], Awaitable[frozenset[RoomKey] | CheckResult]]
CurrentCircles = Callable[[], Awaitable[Mapping[str, frozenset[str]]]]
LocationUnit = Callable[[str, str], str | None]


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
    ) -> None:
        self._store = store
        self._bindings = bindings
        self._named_rooms = named_rooms
        self._current_circles = current_circles
        self._location_unit = location_unit
        self._clock = clock

    async def _snapshot_access(self, viewer: str) -> dict[str, AdmittedPerson]:
        rooms = await self._named_rooms(viewer)
        if isinstance(rooms, CheckResult):
            raise _Unsettled
        circles = await self._current_circles()
        room_rosters: dict[RoomKey, tuple[str, frozenset[str]]] = {}
        for platform, conv_id in sorted(rooms):
            unit = self._location_unit(platform, conv_id)
            if not unit:
                continue
            scope = ManagedScope(ManagedScopeKind.ROOM, room_scope_id(platform, conv_id))
            members = await self._bindings.members_of(scope)
            roster: set[str] = set()
            for member in members:
                canonical = await self._bindings.canonical_person(member.person_id)
                if canonical is None:
                    raise _Unsettled
                roster.add(canonical)
            room_rosters[(platform, conv_id)] = (unit, frozenset(roster))
        return admitted_people(viewer, circles=circles, room_rosters=room_rosters)

    async def shared_circles(self, viewer: str) -> frozenset[tuple[str, str]]:
        """The circles `viewer` shares now, each with the units whose rooms admit it; raises
        when that cannot be read."""
        admitted = await self._snapshot_access(viewer)
        return frozenset((circle, unit) for person in admitted.values()
                         for circle in person.circles for unit in person.units)

    async def _resolve_targets(
        self,
        ordered_ids: list[str],
        admitted: Mapping[str, AdmittedPerson],
    ) -> tuple[dict[str, str], list[PositionTarget]]:
        names: dict[str, str] = {}
        targets: list[PositionTarget] = []
        for person_id in ordered_ids:
            person = await self._bindings.person(person_id)
            if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
                continue
            if await self._bindings.identity_held(person_id) is not False:
                continue
            family = await self._bindings.identity_ids(person_id)
            if not family:
                continue
            names[person_id] = person.display_name or person_id
            entry = admitted[person_id]
            targets.append(
                PositionTarget(
                    person_id=person_id,
                    identity_ids=family,
                    circles=entry.circles,
                    units=entry.units,
                )
            )
        return names, targets

    async def list_positions(self, viewer: str) -> Read[Page[PersonPosition]]:
        """List current positions for every person `viewer` may see now, capped at
        `MAX_PAGE_LIMIT` and revalidated against rooms, circles and rosters before release."""
        observed_at = self._clock()
        try:
            before = await self._snapshot_access(viewer)
            ordered_before = sorted(before)[:MAX_PAGE_LIMIT]
            names, targets = await self._resolve_targets(ordered_before, before)
            fetched = await self._store.read_positions(targets)
            after = await self._snapshot_access(viewer)
            if set(after) - set(before):
                raise _Unsettled
            kept_ids = sorted(after)
            complete = len(kept_ids) <= MAX_PAGE_LIMIT
            page_ids = kept_ids[:MAX_PAGE_LIMIT]
            fetched_ids = {target.person_id for target in targets}
            for person_id in page_ids:
                if person_id not in fetched_ids:
                    raise _Unsettled
                if after[person_id].circles - before[person_id].circles:
                    raise _Unsettled
                if after[person_id].units != before[person_id].units:
                    raise _Unsettled
            items = tuple(
                resolve_person_position(
                    person_id,
                    names[person_id],
                    circles=after[person_id].circles,
                    data=fetched.get(person_id),
                    observed_at=observed_at,
                    stale_after_ms=STALE_AFTER_MS,
                )
                for person_id in page_ids
            )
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
