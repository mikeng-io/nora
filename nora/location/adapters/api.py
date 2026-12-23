"""Route declaration for the `presence` `positions` map read on Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from pydantic import BaseModel, ConfigDict

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.presence import PresencePositionsStore
from nora.location.app.place_ids import PlaceIds, told_place_ids
from nora.location.app.positions import (
    CurrentCircles,
    LocationUnit,
    NamedRooms,
    PositionReads,
)
from nora.location.domain.positions import PersonPosition, SharingState
from nora.web.v1 import CollectionRoute, PersonRef


def _now_utc() -> datetime:
    return datetime.now(UTC)


class Coordinate(BaseModel):
    """Geographic coordinate, returned only by the map read (`presence` `positions`)."""

    model_config = ConfigDict(extra="forbid")

    latitude: float
    longitude: float
    accuracy_m: float


class PositionReading(BaseModel):
    """Newest admitted position for a sharing person, with its own age and staleness."""

    model_config = ConfigDict(extra="forbid")

    coordinate: Coordinate
    taken_at: datetime
    age_seconds: int
    stale: bool
    driving: bool | None = None


class PositionItem(BaseModel):
    """One visible person's current presence state (no address, battery, speed or room)."""

    model_config = ConfigDict(extra="forbid")

    person: PersonRef
    sharing: SharingState
    position: PositionReading | None = None


def _to_item(entry: PersonPosition) -> PositionItem:
    pos = entry.position
    reading = (
        PositionReading(
            coordinate=Coordinate(
                latitude=pos.latitude,
                longitude=pos.longitude,
                accuracy_m=pos.accuracy_m,
            ),
            taken_at=pos.taken_at,
            age_seconds=pos.age_seconds,
            stale=pos.stale,
            driving=pos.driving,
        )
        if pos is not None
        else None
    )
    return PositionItem(
        person=PersonRef(id=entry.person_id, name=entry.name),
        sharing=entry.sharing,
        position=reading,
    )


def _viewer_id(request: ReadRequest) -> str:
    person_id = request.caller.person_id
    if person_id is None:
        raise ValueError("positions route requires a person caller")
    return person_id


def saved_place_ids(
    *, store: PresencePositionsStore, bindings: BindingStore, named_rooms: NamedRooms,
    current_circles: CurrentCircles, location_unit: LocationUnit,
) -> PlaceIds:
    """What tells another area's read which saved places its viewer may be told of, by id."""
    return told_place_ids(PositionReads(
        store=store, bindings=bindings, named_rooms=named_rooms,
        current_circles=current_circles, location_unit=location_unit,
    ))


def positions_route(
    *,
    store: PresencePositionsStore,
    bindings: BindingStore,
    named_rooms: NamedRooms,
    current_circles: CurrentCircles,
    location_unit: LocationUnit,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[PositionItem]:
    """Declare the unpaged `presence` `positions` list route for a signed-in person."""
    reads = PositionReads(
        store=store,
        bindings=bindings,
        named_rooms=named_rooms,
        current_circles=current_circles,
        location_unit=location_unit,
        clock=clock,
    )

    async def _list_positions(request: ReadRequest) -> Read[Page[PositionItem]]:
        result = await reads.list_positions(_viewer_id(request))
        if result.payload is None:
            return cast("Read[Page[PositionItem]]", result)
        items = tuple(_to_item(entry) for entry in result.payload.items)
        page: Page[PositionItem] = replace(cast("Any", result.payload), items=items)
        mapped: Read[Page[PositionItem]] = replace(cast("Any", result), payload=page)
        return mapped

    return CollectionRoute(
        contract=ContractName.PRESENCE,
        collection="positions",
        stable_name="positions",
        item_type=PositionItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_positions,
        paged=False,
    )
