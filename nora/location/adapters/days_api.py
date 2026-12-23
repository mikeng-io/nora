"""Route declarations for `presence` `stays`, `trips` and `times-together`: past days on the
map, for a signed-in person."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    InvalidQueryError,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.presence import PresencePositionsStore
from nora.location.adapters.api import Coordinate, _now_utc, _viewer_id
from nora.location.app.days import DaySources, PastDayReads, TripLine
from nora.location.app.positions import CurrentCircles, LocationUnit, NamedRooms, PositionReads
from nora.location.domain.days import (
    MAX_WINDOW,
    PastPerson,
    PlaceName,
    ShownStay,
    ShownTogether,
    ShownTrip,
    day_start,
)
from nora.web.v1 import CollectionRoute, PersonRef

MAX_DAYS_PAGE = 200
_WINDOW = (
    " Without a window it is today so far; `since` and `until` ask for another, at most 31 days "
    "long. A day is one in the installation's timezone, whose offset every time in the answer "
    "carries. `person` keeps one person. Only somebody the signed-in person may see now and "
    "could see then, by the audience recorded for that time, is in it; somebody else, somebody "
    "who does not share now and nobody at all answer the same. A window that cannot be read is "
    "`unavailable`, never an empty list: one before the audience was recorded, from which "
    "positions are no longer kept, or that is not computed yet. A list with something in it "
    "whose `complete` is false lacks a part that could not be read; ask with `person` to learn "
    "whose."
)


class DayParams(BaseModel):
    """A window of at most 31 days, by default from the start of the day of `until` in the
    installation's timezone until now; `person` keeps one person by id."""

    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    person: str | None = Field(None, min_length=1, max_length=128)

    def window(self, now: datetime, timezone: str) -> tuple[datetime, datetime]:
        until = self.until or now
        since = self.since or day_start(until, timezone)
        if not since < until or until - since > MAX_WINDOW:
            raise InvalidQueryError("a window ends after it starts and spans at most 31 days")
        return since, until


class PlaceRef(BaseModel):
    """A place in words. `id` is a place of `presence` `places`; id and kind are null where Nora
    knows only the street."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    name: str
    kind: Literal["home", "saved"] | None = None


class Stay(BaseModel):
    """A time somebody stayed at one place, cut to the window asked for."""

    model_config = ConfigDict(extra="forbid")

    id: str
    person: PersonRef
    place: PlaceRef | None = Field(None, description=(
        "Null where no name is known, and where the place belongs to a circle that the "
        "signed-in person does not share: the two are not told apart."))
    since: datetime
    until: datetime = Field(description=(
        "When they left, or the last position there: a stay that goes on is not marked."))


class Trip(BaseModel):
    """One trip between two stays, whole even where it passes the end of the window."""

    model_config = ConfigDict(extra="forbid")

    id: str
    person: PersonRef
    from_place: PlaceRef | None = None
    to_place: PlaceRef | None = None
    since: datetime
    until: datetime
    kind: Literal["driving", "train", "unknown"] = Field(description=(
        "How they travelled. Always `unknown` until Nora works it out."))


class TripDetail(Trip):
    """One chosen trip with its line: the positions received, in order, and none between."""

    line: list[Coordinate]


class TimeTogether(BaseModel):
    """A time the people named stayed at one place together. It names only people the signed-in
    person may see, and does not say that somebody else was there."""

    model_config = ConfigDict(extra="forbid")

    id: str
    people: list[PersonRef]
    place: PlaceRef | None = None
    since: datetime
    until: datetime


def _person(person: PastPerson) -> PersonRef:
    return PersonRef(id=person.person_id, name=person.name)


def _place(place: PlaceName | None) -> PlaceRef | None:
    return None if place is None else PlaceRef(id=place.id, name=place.name, kind=place.kind)


def day_routes(
    *,
    sources: DaySources,
    store: PresencePositionsStore,
    bindings: BindingStore,
    named_rooms: NamedRooms,
    current_circles: CurrentCircles,
    location_unit: LocationUnit,
    clock: Callable[[], datetime] = _now_utc,
) -> tuple[CollectionRoute[Any], ...]:
    """Declare the three past-day lists, and one trip, for a signed-in person."""
    reads = PastDayReads(
        sources=sources, store=store, bindings=bindings, location_unit=location_unit, clock=clock,
        positions=PositionReads(
            store=store, bindings=bindings, named_rooms=named_rooms,
            current_circles=current_circles, location_unit=location_unit, clock=clock),
    )

    def at(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, tz=ZoneInfo(sources.timezone))

    def stay(shown: ShownStay) -> Stay:
        return Stay(id=shown.id, person=_person(shown.person), place=_place(shown.place),
                    since=at(shown.from_ms), until=at(shown.to_ms))

    def trip_fields(shown: ShownTrip) -> dict[str, Any]:
        return {
            "id": shown.id, "person": _person(shown.person),
            "from_place": _place(shown.from_place), "to_place": _place(shown.to_place),
            "since": at(shown.from_ms), "until": at(shown.to_ms), "kind": "unknown",
        }

    def met(shown: ShownTogether) -> TimeTogether:
        return TimeTogether(
            id=shown.id, people=[_person(p) for p in shown.people], place=_place(shown.place),
            since=at(shown.from_ms), until=at(shown.to_ms))

    def detail(found: TripLine) -> TripDetail:
        return TripDetail(**trip_fields(found.trip), line=[
            Coordinate(latitude=fix.lat, longitude=fix.lng, accuracy_m=fix.accuracy_m or 0.0)
            for fix in found.line])

    def listed(read: Callable[..., Any], shape: Callable[[Any], BaseModel]) -> Any:
        async def _list(request: ReadRequest) -> Read[Page[Any]]:
            params = request.params
            if not isinstance(params, DayParams) or request.limit is None:
                raise TypeError("a past day is read with DayParams and a page limit")
            since, until = params.window(clock(), sources.timezone)
            result = await read(_viewer_id(request), since=since, until=until,
                                person=params.person, cursor=request.cursor, limit=request.limit)
            if result.payload is None:
                return cast("Read[Page[Any]]", result)
            page = replace(result.payload, items=tuple(shape(i) for i in result.payload.items))
            return cast("Read[Page[Any]]", replace(result, payload=page))

        return _list

    async def _trip(request: ReadRequest) -> Read[TripDetail]:
        if request.item_id is None:
            raise TypeError("get_trip requires an item id")
        result = await reads.trip(_viewer_id(request), trip_id=request.item_id)
        payload = None if result.payload is None else detail(result.payload)
        return cast("Read[TripDetail]", replace(cast("Any", result), payload=payload))

    common: dict[str, Any] = {
        "contract": ContractName.PRESENCE, "callers": frozenset({CallerKind.PERSON}),
        "query_type": DayParams, "paged": True, "max_limit": MAX_DAYS_PAGE,
    }
    return (
        CollectionRoute(
            collection="stays", stable_name="stays", item_type=Stay,
            list_handler=listed(reads.stays, stay),
            description="Where people stayed, newest first. Time between two stays that no trip "
                        "covers was not observed." + _WINDOW, **common),
        CollectionRoute(
            collection="trips", stable_name="trips", item_type=Trip,
            list_handler=listed(reads.trips, lambda shown: Trip(**trip_fields(shown))),
            item_handler=_trip, detail_type=TripDetail,
            description="How people moved between stays, newest first, without a line: one trip "
                        "read by id has it." + _WINDOW, **common),
        CollectionRoute(
            collection="times-together", stable_name="times-together", item_type=TimeTogether,
            list_handler=listed(reads.times_together, met),
            description="When two or more of the people one may see were at one place, newest "
                        "first. `person` keeps the times they were part of." + _WINDOW, **common),
    )
