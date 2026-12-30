"""The names of the people sighted in a post or a room's picture, joined beside its reading."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.memory.adapters.query_engine_refusals import link_carries
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.sightings import NOT_TOLD, SIGHTING_PART


async def sighted_people(
    read: SqlGraphRead, selected: Mapping[str, GraphRow],
) -> dict[str, dict[str, Any]]:
    """Whom the selected posts and rooms' pictures show, by the sightings this audience may open,
    and which of those pictures were not, or not all, looked at, or may not be told of here."""
    items = [key for key, row in selected.items()
             if row.source in ("social_item", "media_item") and not row.deleted_source]
    if not items:
        return {}
    c, e = CLAIM.c, EDGE.c
    ceiling, past = read._time.event_ceiling, read._time.system_at is not None
    standing = c.state == "live"
    if ceiling is not None:
        # Ended after this moment, so it still stood then.
        later = CLAIM.alias("sighting_ending").c
        standing |= (c.state == "superseded") & sa.exists().where(
            later.unit == c.unit, later.replaces == c.id, later.asserted_at > ceiling)
    cited = defaultdict(list)
    for claim, item, *link in (await read._conn.execute(sa.select(
        c.id, e.dst_id, e.id, e.origin_room, e.lineage,
    ).join_from(
        CLAIM, EDGE, sa.and_(e.unit == c.unit, e.src_id == c.id, e.type == "cites"),
    ).where(
        c.unit == read.unit, c.part == SIGHTING_PART, e.dst_id.in_(items),
        *(() if past else (standing,)),
    ).order_by(c.id).limit(read._budget.candidates))).all():
        if link_carries(read, *link):
            cited[claim].append(item)
    people: dict[str, set[str]] = defaultdict(set)
    opened = await read.open_rows(tuple(cited))
    if opened.status == "unavailable" and opened.cause != "tombstoned_since":
        raise RetrievalUnavailableError(opened.cause or "sightings_unavailable")
    for row in opened.values:
        if row.image is None or row.deleted_source or (past and row.state != "live"):
            continue
        for item in cited[row.graph_id]:
            people[item].update(filter(None, row.image.get("identities") or ()))
    found: dict[str, dict[str, Any]] = {
        item: {"sighted": tuple(sorted(names))} for item, names in people.items()}
    sent = [item for item in items if selected[item].source == "media_item"]
    rooms = read.room_sightings
    if sent and not past and ceiling is None:
        for item, look in (await rooms.looks(sent)).items():
            found.setdefault(item, {})["faces"] = look
    for item in {item for claim in rooms.unread & cited.keys() for item in cited[claim]}:
        found.setdefault(item, {})["faces"] = "unavailable"
    kept_back = {item for claim in rooms.not_told & cited.keys() for item in cited[claim]}
    # Said of every post that was looked at, so that it gives away nothing of this one.
    looked = {item for item in items if selected[item].source == "social_item"
              and (selected[item].image or {}).get("faces")}
    if looked and not await rooms.told_here():
        kept_back |= looked
    for item in kept_back:
        found.setdefault(item, {})["faces"] = NOT_TOLD
    return found
