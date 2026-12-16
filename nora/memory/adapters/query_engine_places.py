"""Mark whose home or workplace a selected presence row stands at, inside the read's scope."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.presence import haversine_distance_m
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES
from nora.memory.adapters.query_engine_held import place_at
from nora.memory.adapters.query_engine_rows import MARKED_PLACE_KINDS
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_scope import exclusions, scoped_names
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError

#: How far past a place's own radius a stay still stands at it.
NEAR_PLACE_M = 150.0
#: Home places, and workplaces, a wake prefetches for each of its people.
PREFETCH_PER_KIND = 2
# Per-row outcomes that omit only that row's payload; any other failure stops the read.
_ROW_UNAVAILABLE = ("aggregate_after_clock", "aggregate_input_revoked")


@dataclass(frozen=True, slots=True)
class PlaceMark:
    """Content a row adds, and the identities its added content must not reach."""

    content: Mapping[str, object]
    excluded: tuple[str, ...] = ()


async def place_marks(read: SqlGraphRead, rows: Mapping[str, GraphRow]) -> dict[str, PlaceMark]:
    """A co-location's `at_home_of` and a stay at another member's home or workplace, as the
    names this read may show; an owner it cannot name is left out."""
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
        if (shown := [names[person] for person in ids if person in names])
    }
    for key, places in owned.items():
        named = [place for place in places if place["subject_id"] in names]
        content: dict[str, object] = {}
        for kind in MARKED_PLACE_KINDS:
            owners = dict.fromkeys(
                names[place["subject_id"]] for place in named if place["source_kind"] == kind
            )
            if owners:
                content[f"{kind}_of"] = list(owners)
        if content:
            excluded = tuple(dict.fromkeys(
                person for place in named for person in exclusions(place)
            ))
            marks[key] = PlaceMark(content, excluded)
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
    async with asyncio.timeout_at(read._deadline):
        keys = await member_place_ids(
            read._conn, read.unit, read._time.event_ceiling, read._budget.rows,
        )
    opened = await read.open_rows(keys)
    if opened.status == "unavailable" and opened.cause not in _ROW_UNAVAILABLE:
        raise RetrievalUnavailableError(opened.cause or "place_read_unavailable")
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


async def home_work_place_ids(
    conn: AsyncConnection, unit: str, people: tuple[str, ...], since: datetime, until: datetime,
    at: datetime | None,
) -> tuple[str, ...]:
    """Each person's most confident home places and workplaces current in the window, as held
    at the clock `at`, or live."""
    place = PRESENCE_DERIVED_PLACES.c
    joined, held = place_at(PRESENCE_DERIVED_PLACES, at)
    rank = sa.func.row_number().over(
        partition_by=(place.subject_id, held["source_kind"]),
        order_by=(held["place_confidence"].desc(), place.graph_id),
    )
    ranked = sa.select(
        place.graph_id, place.subject_id, held["source_kind"].label("kind"), rank.label("rank"),
    ).select_from(joined).where(
        *_visible_places(unit), place.subject_id.in_(people),
        held["source_kind"].in_(MARKED_PLACE_KINDS),
        held["valid_from"] <= until, held["valid_to"] >= since,
    ).subquery("ranked_places")
    statement = sa.select(ranked.c.graph_id).where(ranked.c.rank <= PREFETCH_PER_KIND).order_by(
        ranked.c.subject_id, ranked.c.kind, ranked.c.rank,
    )
    return tuple(await conn.scalars(statement))


async def member_place_ids(
    conn: AsyncConnection, unit: str, at: datetime | None, cap: int,
) -> tuple[str, ...]:
    """The unit's home and workplaces, as held at the clock `at` or live, most confident first."""
    # ponytail: at most `cap`, the read's row bound; a unit has a few members with a few each.
    place = PRESENCE_DERIVED_PLACES.c
    joined, held = place_at(PRESENCE_DERIVED_PLACES, at)
    statement = sa.select(place.graph_id).select_from(joined).where(
        *_visible_places(unit), held["source_kind"].in_(MARKED_PLACE_KINDS),
    ).order_by(held["place_confidence"].desc(), place.graph_id).limit(cap)
    return tuple(await conn.scalars(statement))


def _visible_places(unit: str) -> tuple[sa.ColumnElement[bool], ...]:
    place = PRESENCE_DERIVED_PLACES.c
    return (
        place.unit == unit, place.build_id == current_build_id(), place.state == "live",
        place.graph_id.is_not(None), visible_to_reads(PRESENCE_DERIVED_PLACES),
        graph_visible(PRESENCE_DERIVED_PLACES), ~aggregate_unavailable(PRESENCE_DERIVED_PLACES),
    )
