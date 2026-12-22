"""The names of the people sighted in an item, joined beside its reading."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.sightings import SIGHTING_PART


async def sighted_people(
    read: SqlGraphRead, selected: Mapping[str, GraphRow],
) -> dict[str, tuple[str, ...]]:
    """Whom the selected social items show, by the sightings this audience may open."""
    items = [key for key, row in selected.items()
             if row.source == "social_item" and not row.deleted_source]
    if not items:
        return {}
    c, e = CLAIM.c, EDGE.c
    cited = defaultdict(list)
    for claim, item in (await read._conn.execute(sa.select(c.id, e.dst_id).join_from(
        CLAIM, EDGE, sa.and_(e.unit == c.unit, e.src_id == c.id, e.type == "cites"),
    ).where(
        c.unit == read.unit, c.part == SIGHTING_PART, e.dst_id.in_(items),
    ).order_by(c.id).limit(read._budget.candidates))).all():
        cited[claim].append(item)
    people: dict[str, set[str]] = defaultdict(set)
    opened = await read.open_rows(tuple(cited))
    if opened.status == "unavailable" and opened.cause != "tombstoned_since":
        raise RetrievalUnavailableError(opened.cause or "sightings_unavailable")
    for row in opened.values:
        if row.image is None or row.deleted_source or row.state != "live":
            continue
        for item in cited[row.graph_id]:
            people[item].update(filter(None, row.image.get("identities") or ()))
    return {item: tuple(sorted(names)) for item, names in people.items()}
