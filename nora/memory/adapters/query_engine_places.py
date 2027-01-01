"""Mark whose home or workplace a selected presence row stands at, inside the read's scope."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import sqlalchemy as sa

from nora.domain.presence import haversine_distance_m
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES
from nora.memory.adapters.query_engine_find import find, whole
from nora.memory.adapters.query_engine_held import place_at
from nora.memory.adapters.query_engine_readable import readable
from nora.memory.adapters.query_engine_rows import MARKED_PLACE_KINDS
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_scope import scoped_names
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError

#: How far past a place's own radius a stay still stands at it.
NEAR_PLACE_M = 150.0
#: Home places, and workplaces, a wake prefetches for each of its people.
PREFETCH_PER_KIND = 2


@dataclass(frozen=True, slots=True)
class PlaceMark:
    """Content a row adds."""

    content: Mapping[str, object]


async def place_marks(read: SqlGraphRead, rows: Mapping[str, GraphRow]) -> dict[str, PlaceMark]:
    """A co-location's `at_home_of` and a stay at another member's home or workplace, as the
    IDs of members whose names this read is authorised to show."""
    homes = {
        key: tuple(cast(list[str], image.get("at_home_of") or ()))
        for key, image in _shown(rows, "rollup_colocation").items()
    }
    stays = _shown(rows, "presence_stays")
    owned = await _member_places(read, stays) if stays else {}
    people = {person for ids in homes.values() for person in ids} | {
        str(place["subject_id"]) for places in owned.values() for place in places
    }
    if not people:
        return {}
    if (audience := read._audience) is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    names = await scoped_names(audience.access, audience.scope, people)
    marks = {
        key: PlaceMark({"at_home_of": shown})
        for key, ids in homes.items()
        if (shown := [person for person in ids if person in names])
    }
    for key, places in owned.items():
        named = [place for place in places if place["subject_id"] in names]
        content: dict[str, object] = {}
        for kind in MARKED_PLACE_KINDS:
            owners = dict.fromkeys(
                place["subject_id"] for place in named if place["source_kind"] == kind
            )
            if owners:
                content[f"{kind}_of"] = list(owners)
        if content:
            marks[key] = PlaceMark(content)
    return marks


def _shown(rows: Mapping[str, GraphRow], source: str) -> dict[str, Mapping[str, Any]]:
    return {
        key: row.image for key, row in rows.items()
        if row.source == source and row.image is not None and not row.deleted_source
    }


async def _member_places(
    read: SqlGraphRead, stays: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[Mapping[str, Any]]]:
    """The home and workplaces of other members each stay stands at, as this read admits them."""
    # ponytail: at most the read's rows; a unit has a few members with a few each.
    found = whole(await find(read, home_work_places(read), read._budget.rows))
    opened = await read.open_rows(tuple(row.graph_id for row in found[:read._budget.rows]))
    places = [
        row.image for row in opened.values
        if row.image is not None and row.state == "live"
        and row.image.get("source_kind") in MARKED_PLACE_KINDS
    ]
    owned: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for key, stay in stays.items():
        for place in places:
            if place["subject_id"] != stay.get("subject_id") and _near(stay, place):
                owned[key].append(place)
    return owned


def _near(stay: Mapping[str, Any], place: Mapping[str, Any]) -> bool:
    if stay.get("lat") is None or stay.get("lng") is None:
        return False
    distance = haversine_distance_m(stay["lat"], stay["lng"], place["lat"], place["lng"])
    return distance <= place["radius_m"] + NEAR_PLACE_M


def home_work_places(
    read: SqlGraphRead, people: tuple[str, ...] | None = None, since: datetime | None = None,
    until: datetime | None = None,
) -> sa.Select[Any]:
    """The home places and workplaces of `people` that were current from `since` to `until`, or all
    of the unit, as held at the clock, the surest first and by person and kind."""
    place = PRESENCE_DERIVED_PLACES.c
    joined, held = place_at(PRESENCE_DERIVED_PLACES, read._time.event_ceiling)
    kind = held["source_kind"]
    statement = sa.select(
        place.graph_id, *(() if people is None else (
            sa.func.concat(place.subject_id, " ", kind).label("group"),)),
    ).select_from(joined).where(
        *readable(PRESENCE_DERIVED_PLACES, read.unit, read._clearance), place.state == "live",
        place.graph_id.is_not(None), kind.in_(MARKED_PLACE_KINDS),
    ).order_by(held["place_confidence"].desc(), place.graph_id)
    return statement if people is None else statement.where(
        place.subject_id.in_(people), held["valid_from"] <= until, held["valid_to"] >= since)
