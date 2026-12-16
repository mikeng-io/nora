"""Every exclusion bearing on selected rows at the read's instant, whoever reads them."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

from nora.infra.sql.cognitive_graph_schema import EDGE, REGISTRY
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory.adapters.query_engine_rows import (
    live_route_statement,
    live_route_values,
    read_routes,
    read_versions,
    route_params,
)
from nora.memory.adapters.retrieval_scope import exclusions
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import GraphEdge, GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead

# A lineage entry names the people it excludes in its fifth element.
_EXCLUDING_ENTRY = 'strict $.** ? (@.type() == "array" && @.size() == 5)'
_EXCLUDED = "$.excluded_identities[0]"


@dataclass(frozen=True, slots=True)
class HeldExclusions:
    """Edges of the selected rows that carry exclusions, and each row's referenced rows'."""

    edges: tuple[GraphEdge, ...]
    references: Mapping[str, tuple[str, ...]]


def _path(target: Any, path: str) -> sa.ColumnElement[bool]:
    return sa.func.jsonb_path_exists(
        target, sa.cast(sa.literal(path), JSONPATH), sa.cast(sa.literal("{}"), JSONB), sa.true(),
    )


def _carried(time_bound: bool) -> sa.ColumnElement[bool]:
    c = EDGE.c
    now = sa.or_(sa.func.cardinality(c.excluded_identities) > 0, _path(c.lineage, _EXCLUDING_ENTRY))
    if not time_bound:
        return now
    # Exchange edges are rewritten in place, so an earlier version may exclude someone.
    h = ROW_HISTORY.c
    image = h.image
    graph_id = sa.func.coalesce(
        image.op("->>")(sa.literal_column("'graph_id'")),
        image.op("->>")(sa.literal_column("'id'")),
    )
    earlier = sa.exists().where(
        h.table_name == "edge",
        image.op("->>")(sa.literal_column("'unit'")) == c.unit,
        graph_id == c.id,
        sa.or_(_path(image, _EXCLUDED), _path(image["lineage"], _EXCLUDING_ENTRY)),
    )
    return sa.or_(now, earlier)


def candidate_edges(read: "SqlGraphRead", keys: tuple[str, ...], cap: int) -> sa.Select[Any]:
    c, time = EDGE.c, read._time
    filters = [c.unit == read.unit, c.src_id.in_(keys)]
    if time.system_at is None:
        filters.append(c.state == "live")
    if time.event_ceiling is not None:
        filters.append(sa.func.coalesce(c.occurred_at, c.asserted_at) <= time.event_ceiling)
    bound = time.system_at is not None or time.event_ceiling is not None
    references = c.type.in_(("rests_on", "draws_on"))
    return sa.select(c.id).where(*filters, sa.or_(references, _carried(bound))).order_by(
        c.id,
    ).limit(cap + 1)


async def held_images(
    read: "SqlGraphRead", ids: tuple[str, ...] | sa.Select[Any],
) -> tuple[dict[str, Mapping[str, Any]], int]:
    """Each row's version at the read's instant with no audience applied, and the routes read."""
    conn, unit, time = read._conn, read.unit, read._time
    if time.system_at is None:
        statement = live_route_statement().where(REGISTRY.c.id.in_(ids))
        routes, versions = live_route_values(
            await conn.execute(statement, route_params(unit, time)),
        )
    else:
        keys = ids if isinstance(ids, tuple) else tuple(await conn.scalars(ids))
        routes = await read_routes(conn, unit, keys, time)
        versions = await read_versions(
            conn, unit, (route for route in routes.values() if not route.tombstoned), time,
            content=False,
        )
    held = {}
    for key, route in routes.items():
        version = versions.get(key)
        if route.tombstoned or route.revoked or version is None or version[1]:
            continue
        held[key] = version[0]
    return held, len(routes)


async def held_exclusions(
    read: "SqlGraphRead", selected: Mapping[str, GraphRow],
) -> HeldExclusions:
    """Read what excludes someone from a selected row, past any edge bound or audience."""
    cap = read._budget.edges
    keys = tuple(selected)
    images, routed = await held_images(read, candidate_edges(read, keys, cap))
    if routed > cap:
        raise RetrievalUnavailableError("edge_exclusions_unavailable")
    edges = tuple(
        GraphEdge(image["src_id"], image["dst_id"], cast(EdgeType, image["type"]),
                  exclusions(image))
        for image in images.values() if image.get("state") == "live"
    )
    wanted: dict[str, list[str]] = {key: [] for key in keys}
    for key, row in selected.items():
        image = row.image or {}
        if row.source == "intention_verdict":
            wanted[key].extend(ref for ref in (image.get("intention_id"), image.get("witness_id"))
                               if isinstance(ref, str))
    for edge in edges:
        if (source := selected.get(edge.source)) is None:
            continue
        ended = source.kind == "intention" and source.state == "ended"
        guess = (source.kind == "claim" and source.state == "retired"
                 and (source.image or {}).get("part") == "guess")
        if (edge.type == "rests_on" and ended) or (edge.type == "draws_on" and guess):
            wanted[edge.source].append(edge.target)
    targets = tuple(dict.fromkeys(ref for refs in wanted.values() for ref in refs))
    if len(targets) > cap:
        raise RetrievalUnavailableError("reference_exclusions_unavailable")
    held = {}
    if targets:
        referenced, _ = await held_images(read, targets)
        held = {key: exclusions(image) for key, image in referenced.items()}
    return HeldExclusions(
        tuple(edge for edge in edges if edge.excluded_identities),
        {key: tuple(dict.fromkeys(person for ref in refs for person in held.get(ref, ())))
         for key, refs in wanted.items()},
    )
