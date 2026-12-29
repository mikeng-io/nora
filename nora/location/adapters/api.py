"""Route declaration for the `presence` `positions` map read on Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.presence import PresencePositionsStore
from nora.domain.values import now_utc
from nora.location.app.positions import (
    CurrentCircles,
    Grounds,
    LocationUnit,
    NamedRooms,
    PositionReads,
    Staying,
)
from nora.location.domain.positions import PersonPosition, PlaceName, SharingState
from nora.web.v1 import CollectionRoute, PersonRef


class Coordinate(BaseModel):
    """Geographic coordinate, returned only by the map read."""

    model_config = ConfigDict(extra="forbid")

    latitude: float
    longitude: float
    #: Null where it is not known.
    accuracy_m: float | None


class PositionReading(BaseModel):
    """Newest admitted position for a sharing person, with its own age and staleness."""

    model_config = ConfigDict(extra="forbid")

    coordinate: Coordinate
    taken_at: datetime
    age_seconds: int
    stale: bool
    driving: bool | None = None


class PlaceRef(BaseModel):
    """A place in words. `id` is a place of `presence` `places`; it is null where Nora knows only
    the street. `kind` is told of the place of a stay alone."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    name: str
    kind: Literal["home", "saved"] | None = None


def place_ref(place: PlaceName | None) -> PlaceRef | None:
    return None if place is None else PlaceRef(id=place.id, name=place.name, kind=place.kind)


class PositionItem(BaseModel):
    """One visible person's current presence state (no address, battery, speed or room)."""

    model_config = ConfigDict(extra="forbid")

    person: PersonRef
    sharing: SharingState
    position: PositionReading | None = None
    place: PlaceRef | None = Field(None, description=(
        "The place they are at: the nearest saved one whose radius holds `position`, or else the "
        "one of the stay that it is in, by the rule of `presence` `stays`. Null while they drive, "
        "and where no name is known or may be told."))
    since: datetime | None = Field(None, description=(
        "Since when they stay there without a break, as far back as the signed-in person may see "
        "it, seven days at most. A gap of up to two hours in Nora's own records is no break, and "
        "where the provider says that they came earlier it is that. Null says that they are in no "
        "stay now, as does a position more than a day old: wherever that could not be known, "
        "`from` names `presence.stays` as failed."))
    since_at_least: bool = Field(False, description=(
        "Whether the time right before `since` cannot be told, so that they may have been there "
        "already."))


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
        place=place_ref(entry.place),
        since=entry.staying.since if entry.staying else None,
        since_at_least=bool(entry.staying and entry.staying.longer),
    )


def positions_route(
    *,
    store: PresencePositionsStore,
    bindings: BindingStore,
    named_rooms: NamedRooms,
    current_circles: CurrentCircles,
    location_unit: LocationUnit,
    clock: Callable[[], datetime] = now_utc,
    staying: Staying | None = None,
    grounds: Grounds | None = None,
) -> CollectionRoute[PositionItem]:
    """Declare the unpaged `presence` `positions` list route for a signed-in person."""
    reads = PositionReads(
        store=store,
        bindings=bindings,
        named_rooms=named_rooms,
        current_circles=current_circles,
        location_unit=location_unit,
        clock=clock,
        staying=staying,
        grounds=grounds,
    )

    async def _list_positions(request: ReadRequest) -> Read[Page[PositionItem]]:
        result = await reads.list_positions(request.caller.require_person_id("positions route"))
        return result.map(lambda page: page.map(_to_item))

    return CollectionRoute(
        contract=ContractName.PRESENCE,
        collection="positions",
        stable_name="positions",
        summary="List where the people the caller may see are now.",
        item_type=PositionItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_positions,
        paged=False,
    )
