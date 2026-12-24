"""The names of the people sighted in a post or a room's picture, joined beside its reading."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.room_pictures import UNSEEN
from nora.infra.sql.schema import FACE_WEIGHED
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.sightings import SIGHTING_PART


async def sighted_people(
    read: SqlGraphRead, selected: Mapping[str, GraphRow],
) -> dict[str, dict[str, Any]]:
    """Whom the selected posts and rooms' pictures show, by the sightings this audience may open,
    and which of those pictures could not be looked at."""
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
    for claim, item in (await read._conn.execute(sa.select(c.id, e.dst_id).join_from(
        CLAIM, EDGE, sa.and_(e.unit == c.unit, e.src_id == c.id, e.type == "cites"),
    ).where(
        c.unit == read.unit, c.part == SIGHTING_PART, e.dst_id.in_(items),
        *(() if past else (standing,)),
    ).order_by(c.id).limit(read._budget.candidates))).all():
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
    if sent and not past and ceiling is None:
        w = FACE_WEIGHED.c
        for item in await read._conn.scalars(sa.select(w.graph_id).where(
                w.unit == read.unit, w.graph_id.in_(sent), w.known.in_(UNSEEN))):
            found.setdefault(item, {})["faces"] = "unavailable"
    return found
