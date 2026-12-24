"""Reuse work already admitted for this read and its held snapshot."""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from nora.memory.adapters.query_engine_rows import RowRoute
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import GraphReadResult, GraphRow

Admitted = dict[str, tuple[RowRoute, Mapping[str, Any], bool]]
Versions = dict[str, tuple[Mapping[str, Any], bool]]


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
