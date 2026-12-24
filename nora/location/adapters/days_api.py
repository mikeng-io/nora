"""Route declarations of the map read: `presence` `positions`, and its past days in `stays`,
`trips` and `times-together`, for a signed-in person."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date as calendar_date
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from nora.domain.api import (
    MAX_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidQueryError,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.presence import PresencePositionsStore
from nora.location.adapters.api import (
    Coordinate,
    PlaceRef,
    _now_utc,
    _viewer_id,
    place_ref,
    positions_route,
)
from nora.location.app.days import DaySources, PastDayReads
from nora.location.app.positions import (
    CurrentCircles,
    Grounds,
    LocationUnit,
    NamedRooms,
    PositionReads,
)
from nora.location.domain.days import (
    MAX_WINDOW,
    PastPerson,
    ShownStay,
    ShownTogether,
    ShownTrip,
    day_bounds,
)
from nora.location.domain.rides import Guess
from nora.location.domain.statistics import Spent
from nora.web.v1 import CollectionRoute, PersonRef

MAX_DAYS_PAGE = 200
#: Years in which a day, its margins and any timezone can be counted.
_COUNTED = range(1971, 9999)
_WINDOW = (
    " Ask for one calendar day with `date`, or for a window of at most 31 days with `since` and "
    "`until`; with none of them it is today. A day is one in the installation's timezone, whose "
    "offset every time in the answer carries. `person` keeps one person. Only somebody the "
    "signed-in person may see now and could see then, by the audience recorded for that time, is "
    "in it; somebody else, somebody who does not share now and nobody at all answer the same. A "
    "window that cannot be read is `unavailable`, never an empty list: one before the audience "
    "was recorded, from which positions are no longer kept, or that is not computed yet. A list "
    "with something in it whose `complete` is false lacks a part that could not be read; ask "
    "with `person` to learn whose."
)


class DayParams(BaseModel):
    """`date`, one day in the installation's timezone, or `since` and `until`, at most 31 days
    apart; today with neither. `person` keeps one person by id."""

    date: calendar_date | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    person: str | None = Field(None, min_length=1, max_length=128)

    def window(self, now: datetime, timezone: str) -> tuple[datetime, datetime]:
        if any(at is not None and at.year not in _COUNTED
               for at in (self.date, self.since, self.until)):
            raise InvalidQueryError("a time that no record can reach")
        if self.since is None and self.until is None:
            return day_bounds(self.date or now.astimezone(ZoneInfo(timezone)).date(), timezone)
        if self.date is not None or self.since is None or self.until is None or not (
            self.since < self.until and self.until - self.since <= MAX_WINDOW
        ):
            raise InvalidQueryError("a date, or a window that ends after it starts in 31 days")
        return self.since, self.until


_PREVIOUSLY_SEEN_AT = (
    "When the stay or trip before {what} ended, where half an hour or more lies between them. "
    "It follows from the two alone, whatever the reason was, and nothing says which. Null after a "
    "shorter time, for a stay that had begun before the window, and where the day before the "
    "window has none.")


class Stay(BaseModel):
    """A time somebody stayed at one place, cut to the window asked for."""

    model_config = ConfigDict(extra="forbid")

    id: str
    person: PersonRef
    place: PlaceRef | None = Field(None, description=(
        "Null where no name is known, and where the place belongs to a circle that the "
        "signed-in person does not share: the two are not told apart."))
    point: Coordinate = Field(description=(
        "The middle of the stay, for the map to draw it at, with or without a place; "
        "`accuracy_m` is how far the stay reached around it."))
    since: datetime
    until: datetime = Field(description=(
        "When they left, or the last position there: a stay that goes on is not marked."))
    previously_seen_at: datetime | None = Field(
        None, description=_PREVIOUSLY_SEEN_AT.format(what="this stay"))


class TripPoint(Coordinate):
    """One position received on the way."""

    taken_at: datetime


class GuessedPoint(BaseModel):
    """A point that nobody was heard at: a part of a guess, and never a position."""

    model_config = ConfigDict(extra="forbid")

    latitude: float
    longitude: float


class GuessedStop(GuessedPoint):
    """A station of a guessed ride."""

    name: dict[str, str] = Field(description=(
        "By language, `en`, `zh-Hant` and `zh-Hans`, as far as it is known in each."))


class RideGuessed(BaseModel):
    """The part of a guess on one railway line."""

    model_config = ConfigDict(extra="forbid")

    line: dict[str, str] = Field(description="The line's name, by language as a station's.")
    colour: str = Field(description="The line's own colour, as `#rrggbb`.")
    stops: list[GuessedStop] = Field(description=(
        "Every station from where this part began to where it ended, without a time: none of "
        "them was seen."))
    path: list[GuessedPoint] = Field(description="Along the track, from the first to the last.")


class TripGuess(BaseModel):
    """What a time without a position on the way probably was. All of it is a guess."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["rail"]
    since: datetime = Field(description="When the last position before it was received.")
    until: datetime = Field(description="When the next one was: both are in the trip's `line`.")
    rides: list[RideGuessed] = Field(description=(
        "One after another: each begins at the station where the one before it ended."))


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
    line: list[TripPoint] | None = Field(None, description=(
        "The positions received, in order, and none between: of a trip read by id, and of every "
        "trip where one `date` is asked for. Null in a list of any other window."))
    guesses: list[TripGuess] | None = Field(None, description=(
        "For each time without a position on this trip that one railway ride fits and no other, "
        "that ride: probably, never seen. A time without a position that has none stays a gap. "
        "Null where `line` is."))
    previously_seen_at: datetime | None = Field(
        None, description=_PREVIOUSLY_SEEN_AT.format(what="this trip"))


class TimeTogether(BaseModel):
    """A time the people named stayed at one place together. It names only people the signed-in
    person may see, and does not say that somebody else was there. Moving together is not in it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    people: list[PersonRef]
    place: PlaceRef | None = None
    since: datetime
    until: datetime


Hour = Annotated[str, Field(pattern=r"^[0-2][0-9]:[0-5][0-9]$")]


class TimeAtPlace(BaseModel):
    """How long somebody was at a place."""

    model_config = ConfigDict(extra="forbid")

    place: PlaceRef
    seconds: int
    arrival: Hour | None = Field(None, description=(
        "When they usually come there, by the installation's clock: back for the day at a home, "
        "for the first time that day anywhere else. Null until it was seen on three days."))
    departure: Hour | None = Field(None, description="As `arrival`, when they usually leave.")


class DaySeconds(BaseModel):
    """What was observed of one day. The rest of it was not."""

    model_config = ConfigDict(extra="forbid")

    date: calendar_date
    home_seconds: int | None
    away_seconds: int
    travel_seconds: int


class LongestStay(BaseModel):
    """The longest time at one place without a break, cut to the window."""

    model_config = ConfigDict(extra="forbid")

    place: PlaceRef | None
    since: datetime
    until: datetime


class TimeWith(BaseModel):
    """How long somebody was at one place with another."""

    model_config = ConfigDict(extra="forbid")

    person: PersonRef
    seconds: int


class Statistics(BaseModel):
    """How one person spent the window, over what was observed of it."""

    model_config = ConfigDict(extra="forbid")

    person: PersonRef
    since: datetime
    until: datetime
    places: list[TimeAtPlace] = Field(description="At most five, the longest first.")
    home_seconds: int | None = Field(description="Null where no home of theirs is known.")
    away_seconds: int = Field(description=(
        "At places that are not their home; at every place where no home is known."))
    trips: int
    travel_seconds: int
    days: list[DaySeconds]
    longest: LongestStay | None
    company: list[TimeWith] = Field(description=(
        "At most three people the signed-in person may see, the longest first."))


def _hour(minute: int | None) -> str | None:
    return None if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"


def _person(person: PastPerson) -> PersonRef:
    return PersonRef(id=person.person_id, name=person.name)


def map_routes(
    *,
    past_days: DaySources | None,
    store: PresencePositionsStore,
    bindings: BindingStore,
    named_rooms: NamedRooms,
    current_circles: CurrentCircles,
    location_unit: LocationUnit,
    grounds: Grounds | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> tuple[CollectionRoute[Any], ...]:
    """Declare the map read for a signed-in person: where people are now, at which of the places
    in `grounds`, and past days too, with the stay each position is in, where `past_days` can be
    read."""
    shared: dict[str, Any] = {
        "store": store, "bindings": bindings, "named_rooms": named_rooms,
        "current_circles": current_circles, "location_unit": location_unit, "clock": clock,
    }
    if past_days is None:
        return (positions_route(**shared, grounds=grounds),)
    sources = past_days
    reads = PastDayReads(
        sources=sources, store=store, bindings=bindings, location_unit=location_unit, clock=clock,
        positions=PositionReads(**shared))

    def at(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, tz=ZoneInfo(sources.timezone))

    def previously_seen_at(shown: ShownStay | ShownTrip) -> datetime | None:
        return None if shown.unseen_from is None else at(shown.unseen_from)

    def stay(shown: ShownStay) -> Stay:
        return Stay(id=shown.id, person=_person(shown.person), place=place_ref(shown.place),
                    point=Coordinate(latitude=shown.row.lat, longitude=shown.row.lng,
                                     accuracy_m=shown.row.radius_m),
                    since=at(shown.from_ms), until=at(shown.to_ms),
                    previously_seen_at=previously_seen_at(shown))

    def guess(shown: Guess) -> TripGuess:
        return TripGuess(
            kind="rail", since=at(shown.from_ms), until=at(shown.to_ms), rides=[
                RideGuessed(
                    line=dict(ride.line.name), colour=ride.line.colour,
                    stops=[GuessedStop(name=dict(stop.name), latitude=stop.at[0],
                                       longitude=stop.at[1]) for stop in ride.stops],
                    path=[GuessedPoint(latitude=lat, longitude=lng) for lat, lng in ride.path])
                for ride in shown.rides])

    def trip(shown: ShownTrip) -> Trip:
        return Trip(
            id=shown.id, person=_person(shown.person), from_place=place_ref(shown.from_place),
            to_place=place_ref(shown.to_place), since=at(shown.from_ms), until=at(shown.to_ms),
            kind="unknown", previously_seen_at=previously_seen_at(shown),
            line=None if shown.line is None else [
                TripPoint(latitude=fix.lat, longitude=fix.lng, accuracy_m=fix.accuracy_m,
                          taken_at=at(fix.ts))
                for fix in shown.line],
            guesses=None if shown.line is None else [guess(one) for one in shown.guesses])

    def met(shown: ShownTogether) -> TimeTogether:
        return TimeTogether(
            id=shown.id, people=[_person(p) for p in shown.people], place=place_ref(shown.place),
            since=at(shown.from_ms), until=at(shown.to_ms))

    def spending(shown: Spent) -> Statistics:
        longest = shown.longest
        return Statistics(
            person=_person(shown.person), since=at(shown.from_ms), until=at(shown.to_ms),
            places=[TimeAtPlace(
                place=PlaceRef(id=one.place.id, name=one.place.name, kind=one.place.kind),
                seconds=one.ms // 1000, arrival=_hour(one.arrival), departure=_hour(one.departure),
            ) for one in shown.places],
            home_seconds=None if shown.home is None else shown.home // 1000,
            away_seconds=shown.away // 1000, trips=shown.trips,
            travel_seconds=shown.travel // 1000,
            days=[DaySeconds(
                date=day.date, home_seconds=None if day.home is None else day.home // 1000,
                away_seconds=day.away // 1000, travel_seconds=day.travel // 1000,
            ) for day in shown.days],
            longest=None if longest is None else LongestStay(
                place=place_ref(longest.place), since=at(longest.from_ms),
                until=at(longest.to_ms)),
            company=[TimeWith(person=_person(one), seconds=ms // 1000)
                     for one, ms in shown.company])

    async def _statistics(request: ReadRequest) -> Read[Page[Statistics]]:
        params = request.params
        if not isinstance(params, DayParams):
            raise TypeError("statistics are read with DayParams")
        since, until = params.window(clock(), sources.timezone)
        result = await reads.statistics(
            _viewer_id(request), since=since, until=until, person=params.person)
        page = result.payload and replace(
            cast("Any", result.payload), items=tuple(map(spending, result.payload.items)))
        return cast("Read[Page[Statistics]]", replace(cast("Any", result), payload=page))

    def listed(read: Callable[..., Any], shape: Callable[[Any], BaseModel]) -> Any:
        async def _list(request: ReadRequest) -> Read[Page[Any]]:
            params = request.params
            if not isinstance(params, DayParams) or request.limit is None:
                raise TypeError("a past day is read with DayParams and a page limit")
            since, until = params.window(clock(), sources.timezone)
            # A whole day is drawn at once; a longer window is read for its words.
            drawn = {"lines": True} if shape is trip and params.date is not None else {}
            result = await read(_viewer_id(request), since=since, until=until, **drawn,
                                person=params.person, cursor=request.cursor, limit=request.limit)
            if result.payload is None:
                return cast("Read[Page[Any]]", result)
            page = replace(result.payload, items=tuple(shape(i) for i in result.payload.items))
            return cast("Read[Page[Any]]", replace(result, payload=page))

        return _list

    async def _trip(request: ReadRequest) -> Read[Trip]:
        if request.item_id is None:
            raise TypeError("get_trip requires an item id")
        result = await reads.trip(_viewer_id(request), trip_id=request.item_id)
        payload = None if result.payload is None else trip(result.payload)
        return cast("Read[Trip]", replace(cast("Any", result), payload=payload))

    common: dict[str, Any] = {
        "contract": ContractName.PRESENCE, "callers": frozenset({CallerKind.PERSON}),
        "query_type": DayParams, "paged": True, "max_limit": MAX_DAYS_PAGE,
    }
    return (
        positions_route(**shared, staying=reads.staying, grounds=grounds),
        CollectionRoute(
            collection="stays", stable_name="stays", item_type=Stay,
            list_handler=listed(reads.stays, stay),
            description="Where people stayed, newest first. Time between two stays that no trip "
                        "covers was not observed." + _WINDOW, **common),
        CollectionRoute(
            collection="trips", stable_name="trips", item_type=Trip,
            list_handler=listed(reads.trips, trip), item_handler=_trip,
            description="How people moved between stays, newest first." + _WINDOW, **common),
        CollectionRoute(
            collection="times-together", stable_name="times-together", item_type=TimeTogether,
            list_handler=listed(reads.times_together, met),
            description="When two or more of the people one may see were at one place, newest "
                        "first. `person` keeps the times they were part of." + _WINDOW, **common),
        CollectionRoute(
            collection="statistics", stable_name="statistics", item_type=Statistics,
            list_handler=_statistics,
            description="How each person spent the window, summed over their stays and trips. "
                        "Somebody of whom nothing was observed is not in it." + _WINDOW,
            **(common | {"paged": False, "max_limit": MAX_PAGE_LIMIT})),
    )
