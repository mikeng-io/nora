"""Indexed edge candidates and their direct revision keys."""

from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, INTENTION, REGISTRY
from nora.memory.adapters.query_engine_rows import (
    RowRoute,
    live_route_statement,
    live_route_values,
)
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import GraphReadTime


def adjacent_ids(
    unit: str,
    keys: tuple[str, ...],
    types: tuple[EdgeType, ...],
    time: GraphReadTime,
    cap: int,
) -> sa.CompoundSelect[Any]:
    c = EDGE.c
    filters = [c.unit == unit]
    if types:
        filters.append(c.type.in_(types))
    if time.system_at is None:
        filters.append(c.state == "live")
    if time.event_ceiling is not None:
        filters.append(sa.func.coalesce(c.occurred_at, c.asserted_at) <= time.event_ceiling)
    # Keep the endpoints with the bounded edge keys. Reading them in a second
    # join lets the planner hash the entire edge table for a small frontier.
    adjacent = sa.select(c.id, c.src_id, c.dst_id).where(*filters)
    by_source = adjacent.where(c.src_id.in_(keys)).limit(cap + 1)
    by_target = adjacent.where(c.dst_id.in_(keys)).limit(cap + 1)
    return sa.union(by_source, by_target).order_by("id").limit(cap + 1)


async def adjacent_structure(
    conn: AsyncConnection, unit: str, keys: sa.CompoundSelect[Any], cap: int,
) -> tuple[tuple[str, ...], dict[str, RowRoute], dict[str, tuple[Mapping[str, Any], bool]]]:
    candidates = keys.cte("adjacent_graph_edges").prefix_with("MATERIALIZED", dialect="postgresql")
    endpoints = sa.select(candidates.c.src_id, candidates.c.dst_id).order_by(
        candidates.c.id,
    ).limit(cap).cte("adjacent_graph_endpoints")
    wanted = sa.union(
        sa.select(candidates.c.id.label("key"), sa.true().label("edge_candidate")),
        sa.select(endpoints.c.src_id, sa.false()),
        sa.select(endpoints.c.dst_id, sa.false()),
    ).subquery()
    # Each endpoint has at most one route in this unit. Keep the unique-key
    # probe correlated so a plan cannot substitute a full registry hash join.
    route = live_route_statement(unit).where(REGISTRY.c.id == wanted.c.key).limit(1).lateral()
    statement = sa.select(*route.c, wanted.c.edge_candidate, wanted.c.key).select_from(
        wanted.join(route, sa.true()),
    )
    records = (await conn.execute(statement)).all()
    edge_ids = tuple(sorted(row.key for row in records if row.edge_candidate))
    routes, versions = live_route_values(records)
    return edge_ids, routes, versions


async def successor_keys(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...], cap: int,
) -> tuple[dict[str, str], tuple[str, ...]]:
    sources = (CLAIM.c, ENTITY.c, INTENTION.c, EDGE.c)
    merged = sa.select(sa.null().label("prior"), EDGE.c.id.label("successor")).where(
        EDGE.c.unit == unit, EDGE.c.src_id.in_(ids), EDGE.c.type == "merged_into",
    ).limit(cap + 1)
    links = sa.union_all(
        *(
            sa.select(c.replaces.label("prior"), c.id.label("successor")).where(
                c.unit == unit, c.replaces.in_(ids),
            ) for c in sources
        ),
        merged,
    )
    by_prior: dict[str, str] = {}
    merges = []
    for prior, successor in await conn.execute(links):
        if prior is None:
            merges.append(successor)
        else:
            by_prior[prior] = successor
    return by_prior, tuple(merges)
