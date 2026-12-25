"""Route declaration of `presence` `statistics`: how somebody spent a time, for a signed-in
person."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date as calendar_date
from datetime import datetime
from typing import Annotated, Any, cast
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import CallerKind, ContractName, Page, Read, ReadRequest
from nora.location.adapters.api import PlaceRef, _viewer_id, place_ref
from nora.location.adapters.day_window import WINDOW, DayParams, person_ref
from nora.location.app.days import PastDayReads
from nora.location.domain.statistics import Spent
from nora.web.v1 import CollectionRoute, PersonRef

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


def statistics_route(
    reads: PastDayReads, *, clock: Callable[[], datetime], timezone: str,
) -> CollectionRoute[Statistics]:
    """Declare `GET /v1/presence/statistics`, for a signed-in person."""

    def at(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, tz=ZoneInfo(timezone))

    def spending(shown: Spent) -> Statistics:
        longest = shown.longest
        return Statistics(
            person=person_ref(shown.person), since=at(shown.from_ms), until=at(shown.to_ms),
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
            company=[TimeWith(person=person_ref(one), seconds=ms // 1000)
                     for one, ms in shown.company])

    async def _statistics(request: ReadRequest) -> Read[Page[Statistics]]:
        params = request.params
        if not isinstance(params, DayParams):
            raise TypeError("statistics are read with DayParams")
        since, until = params.window(clock(), timezone)
        result = await reads.statistics(
            _viewer_id(request), since=since, until=until, person=params.person)
        page = result.payload and replace(
            cast("Any", result.payload), items=tuple(map(spending, result.payload.items)))
        return cast("Read[Page[Statistics]]", replace(cast("Any", result), payload=page))

    return CollectionRoute(
        contract=ContractName.PRESENCE, collection="statistics", stable_name="statistics",
        summary="Sum up how people spent a day, or a window of days.",
        item_type=Statistics, callers=frozenset({CallerKind.PERSON}), query_type=DayParams,
        list_handler=_statistics, paged=False,
        description="How each person spent the window, summed over their stays and trips. "
                    "Somebody of whom nothing was observed is not in it." + WINDOW)
