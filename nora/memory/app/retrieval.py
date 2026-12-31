"""Seed, walk and load one room-scoped Cognitive Graph read."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Literal

from nora.domain.memory_index import QueryEmbedder
from nora.memory.domain.retrieval import (
    Candidates,
    ReaderAuthority,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalReader,
    RetrievalResult,
    RetrievalUnavailableError,
    ScopedGraph,
    edge_causes,
)
from nora.obs.metrics import Metrics
from nora.obs.tracing import annotate, span

_EMBED_SECONDS = 3
#: The usual offset of reciprocal rank fusion: the first few ranks of one search weigh alike.
_RANK_OFFSET = 60


@dataclass(slots=True)
class _Walk:
    bounds: RetrievalBounds
    distances: dict[str, int] = field(default_factory=dict)
    #: Why there may be more than it has, each once.
    reasons: dict[str, None] = field(default_factory=dict)
    #: What is found shares its places with what links lead to.
    shares: bool = False
    waiting: list[tuple[Candidates, int]] = field(default_factory=list)

    def collect(
        self, candidates: Candidates, distance: int, *, share: bool = False,
    ) -> tuple[str, ...]:
        """Give these the free places, or a `share`: half, and what is left when all had theirs."""
        places = self.bounds.rows
        if share := share and self.shares:
            self.waiting.append((candidates, distance))
            places = (places + len(self.distances) + 1) // 2
        self.reasons.update(dict.fromkeys(candidates.reasons))
        added = []
        for graph_id in candidates.ids:
            if graph_id in self.distances:
                continue
            if len(self.distances) == places:
                if not share:
                    self.reasons["rows"] = None
                break
            self.distances[graph_id] = distance
            added.append(graph_id)
        return tuple(added)

    async def expand(self, graph: ScopedGraph, seeds: tuple[str, ...]) -> None:
        frontier = seeds
        for depth in range(self.bounds.depth + 1):
            following: list[str] = []
            links: list[Candidates] = []
            neighbours_by_anchor = await graph.walk_frontier(frontier, frozenset(self.distances))
            for graph_id in frontier:
                neighbours = neighbours_by_anchor.get(graph_id, Candidates())
                self.reasons.update(dict.fromkeys(neighbours.reasons))
                if depth == self.bounds.depth:
                    if neighbours.ids:
                        self.reasons["depth"] = None
                    continue
                if len(neighbours.ids) > self.bounds.fan_out:
                    self.reasons["fan_out"] = None
                links.append(Candidates(neighbours.ids[:self.bounds.fan_out]))
                if not self.shares:
                    following.extend(self.collect(links[-1], depth + 1))
            if self.shares:  # One row's many links come after the first of each other row.
                following.extend(self.collect(
                    fused(*links), depth + 1, share=depth + 1 < self.bounds.depth))
            if not following:
                break
            frontier = tuple(following)
        for candidates, distance in reversed(self.waiting):
            self.collect(candidates, distance)


@dataclass(frozen=True, slots=True)
class AskedQuery:
    """A query's vector on its way, and when it must be there. No vector without an embedder."""

    vector: asyncio.Task[list[float]] | None = None
    deadline: float | None = None


class RetrievalService:
    def __init__(
        self, reader: RetrievalReader, embedder: QueryEmbedder | None,
        *, metrics: Metrics | None = None,
    ) -> None:
        self._reader = reader
        self._embedder = embedder
        self._metrics = metrics

    @asynccontextmanager
    async def asking(
        self, query: str, deadline: float | None = None,
    ) -> AsyncIterator[AskedQuery]:
        """Ask for the query's vector while the graph is read; leaving ends an unused request."""
        text = query.strip()
        if self._embedder is None or not text:
            yield AskedQuery(deadline=deadline)
            return
        vector = asyncio.create_task(_embed(self._embedder, text, deadline))
        try:
            yield AskedQuery(vector, deadline)
        finally:
            vector.cancel()
            # Also takes the failure of a request that nobody awaited.
            await asyncio.gather(vector, return_exceptions=True)

    async def retrieve(
        self, room: ReadingRoom, anchors: RetrievalAnchors, bounds: RetrievalBounds,
        *, concerns: frozenset[str] = frozenset(), as_of: datetime | None = None,
        already_shown: frozenset[str] = frozenset(), now: datetime | None = None,
        asked: AskedQuery | None = None,
        claim_subjects: tuple[str, ...] = (), held: ReaderAuthority | None = None,
        follows_links: bool = False,
    ) -> RetrievalResult:
        """Return the bounded subgraph that the reading room may see. `asked` is the anchors'
        query, when the caller knew it before the anchors."""
        started = monotonic()
        with span("cognition.query"):
            result = await self._retrieve(
                room, anchors, bounds, concerns=concerns, as_of=as_of,
                already_shown=already_shown, now=now,
                asked=asked, claim_subjects=claim_subjects, held=held, follows_links=follows_links,
            )
            annotate(**{
                "nora.outcome": result.status,
                "nora.cognition.rows": len(result.rows),
            })
            if self._metrics is not None:
                self._metrics.inc("nora_cognition_query_total", status=result.status)
                self._metrics.observe("nora_cognition_query_seconds", monotonic() - started)
            return result

    async def _retrieve(
        self, room: ReadingRoom, anchors: RetrievalAnchors, bounds: RetrievalBounds,
        *, concerns: frozenset[str] = frozenset(), as_of: datetime | None = None,
        already_shown: frozenset[str] = frozenset(), now: datetime | None = None,
        asked: AskedQuery | None = None,
        claim_subjects: tuple[str, ...] = (), held: ReaderAuthority | None = None,
        follows_links: bool = False,
    ) -> RetrievalResult:
        # Which talk a message was in is known as of today alone.
        follows_links = follows_links and as_of is None
        walk = _Walk(bounds, shares=follows_links)
        claims = None
        try:
            async with (
                self.asking(anchors.query) if asked is None else nullcontext(asked) as query,
                self._reader.open_retrieval(
                    room, concerns, as_of, bounds, now if now is not None else datetime.now(UTC),
                    held=held, follows_links=follows_links,
                ) as graph,
            ):
                if claim_subjects:
                    claims = await _load_claims(graph, claim_subjects, bounds)
                await self._seed(graph, anchors, walk, query)
                settled = await graph.recent_settled() if anchors.include_settled else Candidates()
                deeds = await graph.recent_deeds() if anchors.include_settled else Candidates()
                walk.reasons.update(dict.fromkeys((*settled.reasons, *deeds.reasons)))
                if not walk.distances and not settled.ids and not deeds.ids:
                    return RetrievalResult("nothing_found", bounds, claims=claims).ended_by(
                        *walk.reasons, graph.left_out)
                await walk.expand(graph, tuple(walk.distances))
                fresh = await graph.fresh_items(walk.distances)
                for graph_id, claim_id in fresh.links:
                    distance = walk.distances[claim_id] + 1
                    if distance > bounds.depth:
                        walk.reasons["depth"] = None
                    else:
                        walk.collect(Candidates((graph_id,)), distance)
                walk.reasons.update(dict.fromkeys(fresh.reasons))
                for graph_id in (*settled.ids, *deeds.ids):
                    walk.distances.setdefault(graph_id, 0)
                rows = await graph.load(walk.distances, already_shown)
                left_out = graph.left_out
        except RetrievalUnavailableError as exc:
            return RetrievalResult("unavailable", bounds, cause=str(exc), claims=claims)
        if any(row.unavailable for row in rows):
            return RetrievalResult(
                "unavailable", bounds, rows=rows, cause="tombstoned_since",
                new_count=sum(not row.already_shown for row in rows), claims=claims,
            )
        if any(row.items_since_cause == "items_since_unavailable" for row in rows):
            walk.reasons["items_since_unavailable"] = None
        if any(row.close_when.get("published_occurrences", 0) is None for row in rows):
            walk.reasons["occurrences_unavailable"] = None
        return RetrievalResult(
            "ok", bounds, rows, new_count=sum(not row.already_shown for row in rows), claims=claims,
        ).ended_by(*walk.reasons, left_out, *edge_causes(rows))

    async def search(
        self, room: ReadingRoom, request: RetrievalAnchors, bounds: RetrievalBounds,
        *, concerns: frozenset[str], as_of: datetime | None, already_shown: frozenset[str],
        now: datetime, held: ReaderAuthority | None = None,
    ) -> RetrievalResult:
        if not request.asks:
            return await self.retrieve(
                room, request, bounds, concerns=concerns, as_of=as_of,
                already_shown=already_shown, now=now, held=held,
            )
        try:
            deadline = asyncio.get_running_loop().time() + _EMBED_SECONDS
            # Messages are found by their words alone.
            by_words = request.kind == "message" or request.sender_ids
            async with self.asking(
                "" if by_words else request.query, deadline,
            ) as asked, self._reader.open_retrieval(
                room, concerns, as_of, bounds, now, held=held,
            ) as graph:
                matches = await graph.search_matches(request, asked.vector)
                walk = _Walk(bounds)
                walk.collect(Candidates(matches.ids), 0)
                fresh = (
                    await graph.fresh_items(walk.distances)
                    if walk.distances and request.kind in (None, "claim") and not request.sender_ids
                    else None
                )
                if fresh is not None:
                    walk.collect(Candidates(tuple(key for key, _ in fresh.links)), 1)
                near = dict.fromkeys((k for k in matches.near if k not in walk.distances), 0)
                rows = await graph.load(walk.distances | near, already_shown)
                left_out = graph.left_out
        except RetrievalUnavailableError as exc:
            return RetrievalResult("unavailable", bounds, cause=str(exc))
        if matches.unavailable_inputs and not rows:
            return RetrievalResult("unavailable", bounds, cause="aggregate_input_revoked")
        coverage: Literal["complete", "partial"] | None = None
        if matches.exact_count is not None:
            coverage = "complete" if matches.exact_complete else "partial"
        return RetrievalResult(
            "ok", bounds, rows,
            new_count=sum(not row.already_shown for row in rows),
            match_count=matches.exact_count if matches.count_complete else None,
            match_count_at_least=matches.exact_count if not matches.count_complete else None,
            coverage=coverage,
            raw_fallback=matches.raw_fallback, near=frozenset(near),
        ).ended_by(
            "aggregate_input_revoked" if matches.unavailable_inputs else None,
            *edge_causes(rows), *walk.reasons, *(fresh.reasons if fresh else ()), left_out,
            matches.cause,
            # What was counted to its end is only more than fits; otherwise the count may be wrong.
            None if coverage != "partial" else "rows" if matches.count_complete
            else None if left_out else "exact_scan_unfinished",
            "rows" if matches.filtered_overflow else None,
        )

    async def read_claims(
        self, room: ReadingRoom, subjects: tuple[str, ...], bounds: RetrievalBounds,
        *, concerns: frozenset[str], as_of: datetime | None, now: datetime,
    ) -> RetrievalResult:
        try:
            async with self._reader.open_retrieval(room, concerns, as_of, bounds, now) as graph:
                return await _load_claims(graph, subjects, bounds)
        except RetrievalUnavailableError as exc:
            return RetrievalResult("unavailable", bounds, cause=str(exc))

    async def _seed(
        self, graph: ScopedGraph, anchors: RetrievalAnchors, walk: _Walk,
        asked: AskedQuery,
    ) -> None:
        ids = (*anchors.graph_ids, *(h.removeprefix("graph:") for h in anchors.handles
                                     if h.startswith("graph:")))
        if ids:
            walk.collect(await graph.resolve_exact_seeds(ids), 0)
        query = anchors.query.strip()
        if not query:
            return
        try:
            by_words = await graph.lexical(query)
        except RetrievalUnavailableError as exc:
            if not walk.distances:
                raise
            walk.reasons[str(exc)] = None
            return
        try:
            if asked.vector is None:
                raise RetrievalUnavailableError("query_embedder_unavailable")
            # The time after the deadline is the walk's, even when the vector is there.
            if (asked.deadline is not None
                    and asyncio.get_running_loop().time() >= asked.deadline):
                raise TimeoutError
            vector = await asked.vector
        except Exception as exc:
            walk.collect(by_words, 0, share=True)
            if not walk.distances:
                raise RetrievalUnavailableError("query_embedding_failed") from exc
            walk.reasons["query_embedding_failed"] = None
            return
        walk.collect(fused(by_words, await graph.vector(vector)), 0, share=True)


def fused(*searches: Candidates) -> Candidates:
    """What the searches found, by reciprocal rank, so that none takes every place."""
    scores: dict[str, float] = {}
    for found in searches:
        for rank, graph_id in enumerate(found.ids, 1):
            scores[graph_id] = scores.get(graph_id, 0.0) + 1 / (_RANK_OFFSET + rank)
    return Candidates(
        tuple(sorted(scores, key=lambda graph_id: -scores[graph_id])),
        tuple(dict.fromkeys(reason for found in searches for reason in found.reasons)),
    )


async def _embed(
    embedder: QueryEmbedder, query: str, deadline: float | None,
) -> list[float]:
    async with asyncio.timeout_at(deadline):
        return await embedder.embed_query(query)


async def _load_claims(
    graph: ScopedGraph, subjects: tuple[str, ...], bounds: RetrievalBounds,
) -> RetrievalResult:
    try:
        claims = await graph.claim_seeds(subjects)
        rows = await graph.load(dict.fromkeys(claims.ids, 1), frozenset())
    except RetrievalUnavailableError as exc:
        return RetrievalResult("unavailable", bounds, cause=str(exc))
    evidence_ids = tuple(dict.fromkeys(
        cite.graph_id for row in rows if row.reasoning == "told" and row.identities
        for cite in row.evidence if not cite.deleted_source
    ))
    keys = dict.fromkeys(evidence_ids[:bounds.rows], 2)
    try:
        evidence = await graph.load(keys, frozenset()) if keys else ()
    except RetrievalUnavailableError as exc:
        return RetrievalResult("ok", bounds, rows, new_count=len(rows), cut=claims.cut).ended_by(
            str(exc))
    return RetrievalResult(
        "ok", bounds, (*rows, *(row for row in evidence if row.kind == "item")),
        new_count=len(rows), cut=claims.cut,
    ).ended_by(
        *claims.reasons, "profile_evidence_limit" if len(evidence_ids) > bounds.rows else None,
        *edge_causes((*rows, *evidence)))
