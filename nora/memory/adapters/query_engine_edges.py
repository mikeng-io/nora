"""Indexed edge candidates, and the way from one version of a row to another."""

import asyncio
from collections.abc import Mapping
from time import monotonic
from typing import TYPE_CHECKING, Any, get_args

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, INTENTION, REGISTRY
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_rows import (
    GraphReadError,
    RowRoute,
    read_live_structure,
)
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import (
    REVISIONS_FOLLOWED,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStop,
    versions_after,
)

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead


def adjacent_ids(
    unit: str,
    keys: tuple[str, ...],
    types: tuple[EdgeType, ...],
    time: GraphReadTime,
    cap: int,
    *,
    selected: bool = False,
    walk: bool = False,
) -> sa.Select[Any] | sa.CompoundSelect[Any]:
    c = EDGE.c
    # A sighting is read beside its item. Its person may have hundreds, which would spend the
    # edge budget of every read that starts from them.
    filters = [not_about_sighting(c)]
    if types:
        filters.append(c.type.in_(types))
    if time.system_at is None:
        filters.append(c.state == "live")
    if time.event_ceiling is not None:
        filters.append(sa.func.coalesce(c.occurred_at, c.asserted_at) <= time.event_ceiling)
    if time.seed_window is not None:
        # Apply the retrieval window before a high-degree pointer spends the
        # edge budget on its dated item index. Other graph relations may span it.
        item_index = sa.and_(c.type == "about", c.writer == "SqlCognitiveGraph")
        at = sa.func.coalesce(c.occurred_at, c.asserted_at)
        in_window = at.between(time.seed_window.since, time.seed_window.until)
        filters.append(sa.or_(~item_index, in_window))
    if walk:
        return _newest_links(unit, keys, cap, filters)
    # Keep the endpoints with the bounded edge keys. Reading them in a second
    # join lets the planner hash the entire edge table for a small frontier.
    adjacent = sa.select(c.id, c.src_id, c.dst_id).where(c.unit == unit, *filters)
    by_source = adjacent.where(c.src_id.in_(keys)).limit(cap + 1)
    by_target = adjacent.where(c.dst_id.in_(keys))
    if selected:
        # Only grades affect a selected target without a selected source.
        # Other incoming relations between selected rows are already in by_source.
        by_target = by_target.where(c.type == "grades")
    by_target = by_target.limit(cap + 1)
    return sa.union(by_source, by_target).order_by("id").limit(cap + 1)


def _newest_links(
    unit: str, keys: tuple[str, ...], cap: int, filters: list[Any],
) -> sa.Select[Any]:
    """The newest link of each of `keys` before the second of any: no hub spends all places."""
    c, said = EDGE.c, EDGE.alias("said")
    at, about, dated = c.occurred_at, c.type == "about", c.occurred_at.is_not(None)
    start = sa.func.unnest(sa.bindparam(None, [*keys], ARRAY(sa.Text))).table_valued(
        sa.column("key", sa.Text)).render_derived(name="adjacent_keys")
    to, own, member = c.dst_id == start.c.key, *(
        sa.and_(e.type == "cites", e.writer == "SqlExchanges") for e in (c, said.c))
    parts = []
    # A hub has very many dated links: read by themselves, the index by time ends their read.
    for source, by, *which in (
        (EDGE, sa.func.coalesce(at, c.asserted_at), c.src_id == start.c.key, ~own),
        (EDGE, at, to, about, dated), (EDGE, c.asserted_at, to, about, ~dated),
        (EDGE, c.asserted_at, to, c.type.in_(sorted({*get_args(EdgeType)} - {"about"}))),
        # What cites a message may be a link of its talk; whose message it is, is asked later.
        (sa.join(EDGE, said, (said.c.unit == unit) & (said.c.dst_id == c.dst_id)),
         c.asserted_at, said.c.src_id == start.c.key, member, c.type == "cites", ~own),
    ):
        newest = by.desc(), c.id.desc()
        turn = sa.func.row_number().over(order_by=newest).label("turn")
        links = sa.select(c.id, c.src_id, c.dst_id, turn).select_from(source).where(
            c.unit == unit, *filters, *which).order_by(*newest).limit(cap + 1).lateral()
        parts.append(sa.select(links).select_from(sa.join(start, links, sa.true())))
    found = sa.union_all(*parts).subquery("adjacent").c
    return sa.select(found.id, found.src_id, found.dst_id).group_by(
        found.id, found.src_id, found.dst_id,
    ).order_by(sa.func.min(found.turn), found.id).limit(cap + 1)


async def adjacent_structure(
    conn: AsyncConnection, unit: str, keys: sa.Select[Any] | sa.CompoundSelect[Any], cap: int,
    time: GraphReadTime | None = None,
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
    r = REGISTRY.c
    records = (await conn.execute(sa.select(
        wanted.c.key, wanted.c.edge_candidate, r.table_name,
    ).join(REGISTRY, (r.unit == unit) & (r.id == wanted.c.key)))).all()
    routes, versions = await read_live_structure(
        conn, unit, (), time, sources={row.key: row.table_name for row in records})
    edges = {row.key for row in records if row.edge_candidate}
    return tuple(sorted(key for key in edges if key in routes)), routes, versions


async def version_links(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...], *, back: bool = False,
) -> list[tuple[str, str, str | None, str, int]]:
    """Each step of the whole way from `ids` to what they are now, or `back` to all they were, the
    nearest first: a version, the next, the merge between them if it was one, the next one's table
    and how far it is. One statement, however long the way."""
    way = sa.select(
        sa.func.unnest(sa.cast(list(ids), ARRAY(sa.Text))).label("key"),
        *(sa.cast(sa.null(), sa.Text).label(name) for name in ("prior", "merge", "source")),
        sa.literal(0).label("hop"),
    ).cte("versions", recursive=True)
    merged, here = EDGE.c, way.c.key
    src, dst = (merged.dst_id, merged.src_id) if back else (merged.src_id, merged.dst_id)
    steps = sa.union_all(*(
        sa.select((c.replaces if back else c.id).label("key"), sa.null().label("merge"),
                  sa.literal(table.name).label("source")).where(
            c.unit == unit, (c.id if back else c.replaces) == here, c.replaces.is_not(None))
        for table in (CLAIM, ENTITY, INTENTION, EDGE) for c in (table.c,)
    ), sa.select(dst, merged.id, sa.literal("entity")).where(
        merged.unit == unit, src == here, merged.type == "merged_into",
        *((merged.state == "live",) if back else ()),
    )).lateral("step")
    way = way.union(sa.select(
        steps.c.key, here, steps.c.merge, steps.c.source, way.c.hop + 1,
    ).join_from(way, steps, sa.true()).where(way.c.hop <= REVISIONS_FOLLOWED))
    c = way.c
    return [tuple(step) for step in await conn.execute(sa.select(
        c.prior, c.key, c.merge, c.source, c.hop).where(c.hop > 0).order_by(c.hop))]


def _moves_on(row: GraphRow) -> bool:
    return row.state == "superseded" or (
        row.kind == "entity" and row.possible_successor is not False)


async def advance_revisions(
    read: "SqlGraphRead", roots: Mapping[str, GraphRow],
) -> tuple[dict[str, GraphRow], bool]:
    """Follow superseded revisions and entity successors to each root's current row, as far as the
    readers may know of each version on the way; True when the way of a root was too long, and only
    such roots are left out."""
    following = await read._successors(tuple(dict.fromkeys(
        row.graph_id for row in roots.values() if _moves_on(row))))
    rows = {row.graph_id: row for row, _ in await read._open(
        tuple(dict.fromkeys(following.values())), "structure")}
    current = {}
    for root, row in roots.items():
        if (after := versions_after(following, row.graph_id)) is None:
            continue
        for key in after:
            if not _moves_on(row) or key not in rows:
                break
            row = rows[key]
        current[root] = row
    return current, len(current) < len(roots)


async def read_edges(
    read: "SqlGraphRead", endpoints: tuple[str, ...], types: tuple[EdgeType, ...],
    *, load_fan_out: int | None = None,
) -> tuple[GraphReadResult[GraphRow], dict[str, GraphRow]]:
    if read._closed:
        return GraphReadResult("unavailable", cause="snapshot_closed"), {}
    if not endpoints:
        return GraphReadResult("ok"), {}
    started = monotonic()
    if asyncio.get_running_loop().time() >= read._deadline:
        cause = statement_failure("read_edges", TimeoutError(), started)
        return GraphReadResult("unavailable", cause=cause), {}
    anchors = min(read._budget.anchors, read._budget.edges)
    keys = tuple(dict.fromkeys(endpoints[:anchors]))
    cap, row_limit = anchors, read._budget.rows
    if load_fan_out is not None:
        # The selected set is fixed. Reserve two endpoint slots per edge.
        cap = min(read._budget.edges // 2, max(anchors, len(keys) * load_fan_out))
        row_limit = cap
    walk = read.follows_links and not types and load_fan_out is None
    reuse = read._reuse
    if (
        reuse is not None and not walk and len(endpoints) <= anchors
        and (cached := reuse.edges(keys, types, row_limit)) is not None
    ):
        return cached
    deadline = asyncio.timeout_at(read._deadline)
    try:
        async with deadline:
            statement = adjacent_ids(
                read._unit, keys, types, read._time, cap - walk, selected=load_fan_out is not None,
                walk=walk,
            )
            if read._time.system_at is None:
                ids, routes, versions = await adjacent_structure(
                    read._conn, read._unit, statement, cap, read._time,
                )
                if any(routes[key].kind != "edge" for key in ids[:cap]):
                    raise GraphReadError("registry_route_unavailable")
                admitted_rows = await read._admit(routes, versions)
                if reuse is not None:
                    reuse.remember_structure(admitted_rows)
                admitted, connected = await read._admit_endpoints(
                    {key: admitted_rows[key] for key in ids[:cap] if key in admitted_rows},
                    known=admitted_rows,
                )
            else:
                ids = tuple(await read._conn.scalars(statement))
                admitted, connected = await read._admit_with_endpoints(ids[:cap])
            picked = read._structural_rows(admitted)
            visible = tuple(picked[key] for key in ids[:cap]
                            if key in picked and picked[key].state == "live")
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc)), {}
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        cause = statement_failure("read_edges", exc, started, expired=deadline.expired())
        return GraphReadResult("unavailable", cause=cause), {}
    rows = visible[:row_limit]
    used = {key for row in rows if row.edge for key in (row.edge.source, row.edge.target)}
    endpoint_rows = read._structural_rows({key: connected[key] for key in used})
    if len(ids) > cap - walk or len(endpoints) > anchors:
        return GraphReadResult("ok", rows, GraphStop("edges", "edges")), endpoint_rows
    if len(visible) > row_limit:
        return GraphReadResult("ok", rows, GraphStop("edges", "rows")), endpoint_rows
    if reuse is not None and not types and load_fan_out is None:
        # The walk leaves out what a talk is made of, so a talk's links are not all here.
        keys = tuple(key for key in keys if not walk or (
            key in endpoint_rows and endpoint_rows[key].source != "graph_exchange"))
        reuse.remember_edges(keys, len(ids), rows, endpoint_rows)
    return GraphReadResult("ok", rows), endpoint_rows
