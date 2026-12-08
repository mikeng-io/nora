"""Audience retrieval operations composed on one graph-engine snapshot."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_evidence import later_evidence
from nora.memory.adapters.query_engine_load import load_selected
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import (
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    SeedWindow,
)
from nora.memory.domain.retrieval import (
    RETRIEVAL_TIMEOUT_SECONDS,
    Candidates,
    FreshCandidates,
    ReadingRoom,
    RetrievalBounds,
    RetrievalUnavailableError,
    RetrievedRow,
    ScopedGraph,
)

_INACTIVE = frozenset({"retired", "ended", "superseded", "merged", "tombstoned"})


class SqlRetrieval:
    def __init__(
        self,
        engine: AsyncEngine,
        access: IdentityAccess,
        lineage: LineagePolicy,
        embedding_model: str | None,
    ) -> None:
        self._engine = SqlGraphQueryEngine(engine, access, lineage)
        self._model = embedding_model

    @asynccontextmanager
    async def open_retrieval(
        self,
        room: ReadingRoom,
        concerns: frozenset[str],
        as_of: datetime | None,
        bounds: RetrievalBounds,
        now: datetime,
    ) -> AsyncIterator[ScopedGraph]:
        time = GraphReadTime(
            bounds.ceiling or now, bounds.ceiling, as_of if bounds.ceiling is None else None,
            SeedWindow(bounds.since, bounds.until),
        )
        frontier = max(2 * bounds.rows, 32)
        budget = GraphReadBudget(
            anchors=frontier,
            candidates=max(128, frontier),
            revision_hops=8,
            edges=2 * frontier * (bounds.fan_out + 1),
            rows=frontier,
            seconds=RETRIEVAL_TIMEOUT_SECONDS,
        )
        async with self._engine.open_audience(
            room, concerns, time, budget, consume_request_snapshot=True,
        ) as read:
            yield _EngineRetrieval(read, bounds, self._model)


class _EngineRetrieval:
    def __init__(self, read: SqlGraphRead, bounds: RetrievalBounds, model: str | None) -> None:
        self._read = read
        read.reuse_retrieval_work()
        self._bounds = bounds
        self._model = model
        self._claim_keys: set[str] = set()
        self._identity_seeds: set[str] = set()

    def _inside(self, at: datetime | None) -> bool:
        return at is not None and self._bounds.since <= at <= self._bounds.until

    def _candidates(
        self,
        rows: tuple[GraphRow, ...],
        limit: int,
        cause: str | None = None, *, exact: bool = False,
    ) -> Candidates:
        accepted = tuple(row.graph_id for row in rows if self._inside(row.event_time) or (
            exact and row.pointer is not None and row.state == "admitted"
            and row.event_time is not None and row.event_time <= self._bounds.until
        ))
        self._claim_keys.update(row.graph_id for row in rows if row.kind == "claim")
        return Candidates(accepted[:limit], len(accepted) != len(rows), cause)

    async def resolve_exact_seeds(self, graph_ids: tuple[str, ...]) -> Candidates:
        result = await self._read.resolve_rows(graph_ids)
        self._identity_seeds.update(
            row.graph_id for row in result.values
            if row.pointer is not None and row.pointer[0] == "identity"
        )
        return self._candidates(result.values, self._bounds.rows + 1, _cause(result), exact=True)

    async def lexical(self, query: str) -> Candidates:
        return self._ranked(await self._read.lexical(query))

    async def vector(self, vector: list[float]) -> Candidates:
        if self._model is None:
            return Candidates()
        return self._ranked(await self._read.vector(vector, self._model))

    def _ranked(self, result: GraphReadResult[GraphRow]) -> Candidates:
        candidates = self._candidates(result.values, self._bounds.rows + 1, _cause(result))
        return replace(candidates, outside_window=result.outside_seed_window != "none")

    async def walk_frontier(
        self,
        frontier: tuple[str, ...],
        seen: frozenset[str],
    ) -> Mapping[str, Candidates]:
        if not frontier:
            return {}
        links, rows = await self._read.edge_batch(frontier)
        cause = _cause(links)
        if not links.values:
            return {anchor: Candidates(cause=cause) for anchor in frontier}
        by_anchor: dict[str, set[str]] = {anchor: set() for anchor in frontier}
        for candidate in links.values:
            edge = candidate.edge
            if edge is None:
                continue
            for start, other in ((edge.source, edge.target), (edge.target, edge.source)):
                if (
                    start not in by_anchor
                    or start not in rows
                    or other in seen
                    or other not in rows
                    or rows[other].state in _INACTIVE
                ):
                    continue
                # Item index edges connect the subject lookup to evidence.
                # Walking them backwards from every item multiplies the frontier.
                if edge.type == "about" and rows[start].kind == "item" and rows[other].pointer:
                    continue
                if rows[start].pointer is None or (
                    edge.target == start and edge.type == "about"
                    and (rows[other].kind in ("claim", "intention")
                         or (start in self._identity_seeds and rows[other].kind == "item"))
                ):
                    by_anchor[start].add(other)
        return {
            anchor: self._candidates(
                tuple(
                    sorted(
                        (rows[key] for key in neighbours),
                        key=lambda row: (
                            -row.event_time.timestamp() if row.event_time else 0,
                            row.graph_id,
                        ),
                    )
                ),
                self._bounds.fan_out + 1,
                cause,
            )
            for anchor, neighbours in by_anchor.items()
        }

    async def fresh_items(self, distances: Mapping[str, int]) -> FreshCandidates:
        reached = tuple(key for key in distances if key in self._claim_keys)
        if not reached:
            return FreshCandidates()
        links: dict[str, tuple[str, datetime]] = {}
        outside = False
        until = self._read._time.event_ceiling or self._read._time.clock
        later = await later_evidence(self._read, reached, until)
        cause = _cause(later)
        for root, item in later.values:
            if item.graph_id in distances:
                continue
            if not self._inside(item.event_time):
                outside = True
                continue
            old = links.get(item.graph_id)
            if old is None or (distances[root], root) < (distances[old[0]], old[0]):
                links[item.graph_id] = root, item.asserted_at or until
        ordered = sorted(links, key=lambda key: (-links[key][1].timestamp(), key))
        return FreshCandidates(tuple((key, links[key][0]) for key in ordered), outside, cause)

    async def load(
        self,
        distances: Mapping[str, int],
        already_shown: frozenset[str],
    ) -> tuple[RetrievedRow, ...]:
        return await load_selected(self._read, distances, already_shown)


def _cause(result: GraphReadResult) -> str | None:
    if result.status == "unavailable":
        raise RetrievalUnavailableError(result.cause or "graph_read_unavailable")
    if result.stop is not None:
        return f"{result.stop.operation}_{result.stop.bound}"
    return None
