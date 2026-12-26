"""Reuse work already admitted for this read and its held snapshot, and the text of a question
that every read asks."""

from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from functools import lru_cache
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.memory.adapters.query_engine_rows import (
    ROUTE_UNIT,
    GraphReadError,
    RowRoute,
    _live_rows,
    read_versions,
)
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import GraphReadResult, GraphReadTime, GraphRow

Admitted = dict[str, tuple[RowRoute, Mapping[str, Any], bool]]
Versions = dict[str, tuple[Mapping[str, Any], bool]]


@lru_cache(maxsize=64)
def _live_contents(sources: tuple[str, ...]) -> sa.CompoundSelect[Any]:
    return sa.union_all(*(_live_rows(
        source, ROUTE_UNIT, sa.any_(sa.bindparam(f"ids_{source}", type_=ARRAY(sa.Text))),
        content=True) for source in sources))


async def read_contents(
    conn: AsyncConnection, unit: str, routes: Iterable[RowRoute], *, time: GraphReadTime,
) -> Versions:
    """The content of each row; one now is asked for by a text that is written once."""
    if time.system_at is not None or time.event_ceiling is not None:
        return await read_versions(conn, unit, routes, time, content=True)
    ids: dict[str, list[str]] = defaultdict(list)
    for route in routes:
        ids[route.source].append(route.graph_id)
    if not ids:
        return {}
    found = (await conn.execute(_live_contents(tuple(sorted(ids))), {
        ROUTE_UNIT.key: unit, **{f"ids_{source}": keys for source, keys in ids.items()}})).all()
    contents = {row.graph_id: (row.image, bool(row.revoked)) for row in found}
    if len(contents) != len(found):
        raise GraphReadError("row_version_ambiguous")
    return contents


class RetrievalReadReuse:
    def __init__(self, rows: int, edge_cap: int) -> None:
        self.structure: Admitted = {}
        #: The table of a row not yet opened, where an earlier step told it.
        self.tables: dict[str, str] = {}
        self._contents: Versions = {}
        self._row_cap = rows
        self._edge_cap = edge_cap
        self._covered: set[str] = set()
        self._candidate_count = 0
        self._edges: dict[str, GraphRow] = {}
        self._endpoints: dict[str, GraphRow] = {}

    def remember_structure(self, rows: Admitted) -> None:
        # Edges need both endpoints admitted. Only remember them through remember_edges.
        rows = {key: value for key, value in rows.items() if value[0].kind != "edge"}
        if len(self.structure.keys() | rows.keys()) <= self._row_cap:
            self.structure.update(rows)
            # A revision replaces one of its own table.
            self.tables.update((str(image["replaces"]), route.source)
                               for route, image, _ in rows.values() if image.get("replaces"))

    async def contents(
        self, routes: Iterable[RowRoute], load: Callable[[list[RowRoute]], Awaitable[Versions]],
    ) -> Versions:
        """The content of each row, loading only what this read has not loaded before."""
        wanted = list(routes)
        found = await load([one for one in wanted if one.graph_id not in self._contents])
        known = {one.graph_id: self._contents[one.graph_id] for one in wanted
                 if one.graph_id in self._contents}
        if len(self._contents) + len(found) <= self._row_cap:
            self._contents.update(found)
        return known | found

    def remember_edges(
        self, keys: tuple[str, ...], candidates: int, rows: tuple[GraphRow, ...],
        endpoints: dict[str, GraphRow],
    ) -> None:
        # The sum bounds the unfiltered union, including denied candidates.
        if self._candidate_count + candidates > self._edge_cap:
            return
        if len(self._covered.union(keys)) > self._row_cap:
            return
        self._candidate_count += candidates
        self._covered.update(keys)
        self._edges.update((row.graph_id, row) for row in rows)
        self._endpoints.update(endpoints)

    def edges(
        self, keys: tuple[str, ...], types: tuple[EdgeType, ...], rows: int,
    ) -> tuple[GraphReadResult[GraphRow], dict[str, GraphRow]] | None:
        requested = frozenset(keys)
        if not requested <= self._covered:
            return None
        visible = tuple(row for _, row in sorted(self._edges.items()) if (
            (edge := row.edge) is not None
            and (edge.source in requested or edge.target in requested)
            and (not types or edge.type in types)
        ))
        if len(visible) > rows:
            return None
        endpoints = {
            key for row in visible if row.edge for key in (row.edge.source, row.edge.target)
        }
        return GraphReadResult("ok", visible), {key: self._endpoints[key] for key in endpoints}
