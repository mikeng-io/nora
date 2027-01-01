"""Audience retrieval operations composed on one graph-engine snapshot."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from time import monotonic

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_evidence import later_evidence
from nora.memory.adapters.query_engine_find import whole
from nora.memory.adapters.query_engine_load import load_selected
from nora.memory.adapters.query_engine_matches import (
    claim_seeds,
    exact_matches,
    exchange_rows,
    ranked_matches,
    time_matches,
)
from nora.memory.adapters.query_engine_ranges import deed_candidates, settled_candidates
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.presentations import DEED_LIMIT, SETTLED_LIMIT
from nora.memory.domain.query_engine import (
    LINKS_UNREAD,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    SeedWindow,
)
from nora.memory.domain.retrieval import (
    DEEDS_UNREAD,
    NEAR_ROWS,
    RETRIEVAL_TIMEOUT_SECONDS,
    SETTLED_UNREAD,
    Candidates,
    FreshCandidates,
    ReaderAuthority,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalUnavailableError,
    RetrievedRow,
    ScopedGraph,
    SearchMatches,
)
from nora.memory.domain.sightings import SIGHTING_PART
from nora.memory.domain.skill_admission import SKILL_PART

_INACTIVE = frozenset({"retired", "ended", "superseded", "merged", "tombstoned"})


class SqlRetrieval:
    def __init__(
        self,
        engine: AsyncEngine,
        access: IdentityAccess,
        lineage: LineagePolicy,
        embedding_model: str | None,
        *, search_titles: bool = False,
    ) -> None:
        self._titles = search_titles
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
        *,
        held: ReaderAuthority | None = None,
        follows_links: bool = False,
    ) -> AsyncIterator[ScopedGraph]:
        time = GraphReadTime(
            bounds.ceiling or now, bounds.ceiling, as_of if bounds.ceiling is None else None,
            SeedWindow(bounds.since, bounds.until),
        )
        frontier = max(2 * bounds.rows, 32)
        budget = GraphReadBudget(
            anchors=frontier,
            candidates=max(128, frontier),
            edges=2 * frontier * (bounds.fan_out + 1),
            rows=frontier,
            seconds=RETRIEVAL_TIMEOUT_SECONDS,
        )
        async with self._engine.open_audience(
            room, concerns, time, budget, consume_request_snapshot=True, held=held,
        ) as read:
            read.follows_links = follows_links
            yield _EngineRetrieval(read, bounds, self._model, self._titles)


class _EngineRetrieval:
    def __init__(
        self, read: SqlGraphRead, bounds: RetrievalBounds, model: str | None, titles: bool,
    ) -> None:
        self._titles = titles
        self._read = read
        read.reuse_retrieval_work()
        self._bounds = bounds
        self._model = model
        self._claim_keys: set[str] = set()
        self._identity_seeds: set[str] = set()
        self._talk_of: dict[str, GraphRow | None] = {}

    @property
    def left_out(self) -> str | None:
        return self._read.left_out

    async def search_matches(
        self, request: RetrievalAnchors, vector: Awaitable[list[float]] | None,
    ) -> SearchMatches:
        limit, nothing = self._bounds.rows, GraphReadResult[GraphRow]("ok")
        listed, words, near, cause = nothing, nothing, tuple[GraphRow, ...](), None
        filtered = not request.query and request.asks
        started = monotonic()
        try:
            if request.only_time:
                listed = await time_matches(self._read, request, limit)
            elif request.exact_terms or filtered:
                listed = await exact_matches(self._read, request)
            exact, complete = whole(listed), listed.stop is None
            if request.query and complete:
                words = await ranked_matches(self._read, request, limit, titles=self._titles)
                near, cause = await self._near(request, vector, (*exact, *whole(words)[:limit]))
        except GraphReadError as exc:
            raise RetrievalUnavailableError("search_scan_unavailable") from exc
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            cause = statement_failure("search_scan", exc, started)
            raise RetrievalUnavailableError(cause) from exc
        count = len(exact) if request.only_time or request.exact_terms or filtered else None
        exact, ranked = exact[:limit if request.only_time else limit + 1], words.values[:limit]
        primary = {row.graph_id: row for row in (*exact, *ranked)}
        # Each search gives its best rows first; only the records it rests on come after them.
        derived = [row for row in primary.values() if row.kind != "item"]
        raw = [row for row in exact if row.kind == "item"]
        if not derived:
            raw = [row for row in primary.values() if row.kind == "item"]
        exact_ids = {row.graph_id for row in exact}
        # Reserve the exact rows before ranking optional suggestions into remaining slots.
        optional = max(0, limit - len(exact))
        prioritized = tuple(row for row in (*derived, *raw) if row.graph_id in exact_ids)
        extra = tuple(row for row in (*derived, *raw) if row.graph_id not in exact_ids)[:optional]
        picked = tuple(sorted((*prioritized, *extra), key=lambda row: row.kind == "item"))[:limit]
        self._claim_keys.update(row.graph_id for row in picked if row.kind == "claim")
        returned_exact = len({row.graph_id for row in exact} & {row.graph_id for row in picked})
        return SearchMatches(
            tuple(row.graph_id for row in picked),
            count if request.exact_terms else None,
            complete and not self.left_out and (count is None or returned_exact == count),
            complete and not self.left_out,
            bool(raw) and not derived,
            unavailable_inputs=bool({listed.cause, words.cause} - {None, LINKS_UNREAD}),
            near=tuple(row.graph_id for row in near), reasons=tuple(filter(None, (
                cause, words.stop and words.stop.cause,
                # By time the newest come first, so past the end of that scan are only older ones.
                None if complete else "rows" if request.only_time else "exact_scan_unfinished",
                "rows" if count is not None and count > returned_exact else None))),
        )

    async def _near(
        self, request: RetrievalAnchors, vector: Awaitable[list[float]] | None,
        found: tuple[GraphRow, ...],
    ) -> tuple[tuple[GraphRow, ...], str | None]:
        """What no word of the query found and lies near its meaning, the nearest first."""
        if vector is None or self._model is None:
            return (), None
        # What the words found stands without the meaning, and the read says what it lacks.
        try:
            embedding = await vector
        except Exception as exc:
            if not found:
                raise RetrievalUnavailableError("query_embedding_failed") from exc
            return (), "query_embedding_failed"
        try:
            async with self._read._conn.begin_nested():
                near = whole(await ranked_matches(
                    self._read, request, NEAR_ROWS, model=self._model, embedding=embedding,
                    besides=tuple(row.graph_id for row in found)))
            return near[:NEAR_ROWS], None
        except RetrievalUnavailableError as exc:
            if not found:
                raise
            return (), str(exc)

    async def recent_settled(self) -> Candidates:
        read = self._read
        audience = read._audience
        if audience is None:
            return Candidates(reasons=("reading_room_unavailable",))
        scope = audience.scope
        rooms = scope.search_rooms if scope.whole_unit else audience.aliases
        origins = tuple(sorted(rooms or ()))
        cap = read._budget.candidates
        at = read._time.event_ceiling or read._time.system_at or read._time.clock
        after = None
        settled: list[str] = []
        try:
            async with asyncio.timeout_at(read._deadline):
                while len(settled) < SETTLED_LIMIT:
                    page = await settled_candidates(
                        read._conn, read.unit, origins, at, cap, after=after,
                    )
                    keys = tuple(key for key, _ in page)
                    admitted = read._structural_rows(await read._read_structure(keys))
                    settled.extend(key for key in keys
                                   if key in admitted and admitted[key].state == "ended")
                    if len(page) < cap:
                        break
                    after = page[-1]
        except (GraphReadError, sa.exc.SQLAlchemyError, TimeoutError):
            return Candidates(reasons=(SETTLED_UNREAD,))
        return Candidates(tuple(settled[:SETTLED_LIMIT]))

    async def recent_deeds(self) -> Candidates:
        read = self._read
        audience = read._audience
        if audience is None:
            return Candidates(reasons=("reading_room_unavailable",))
        scope = audience.scope
        rooms = scope.search_rooms if scope.whole_unit else audience.aliases
        origins = tuple(sorted(rooms or ()))
        cap = read._budget.candidates
        at = read._time.event_ceiling or read._time.system_at or read._time.clock
        after = None
        deeds: list[str] = []
        try:
            async with asyncio.timeout_at(read._deadline):
                while len(deeds) < DEED_LIMIT:
                    page = await deed_candidates(
                        read._conn, read.unit, origins, scope.whole_unit, at, cap, after=after,
                    )
                    keys = tuple(key for key, _ in page)
                    admitted = read._structural_rows(await read._read_structure(keys))
                    deeds.extend(key for key in keys
                                 if key in admitted and admitted[key].state == "live")
                    if len(page) < cap:
                        break
                    after = page[-1]
        except (GraphReadError, sa.exc.SQLAlchemyError, TimeoutError):
            return Candidates(reasons=(DEEDS_UNREAD,))
        return Candidates(tuple(deeds[:DEED_LIMIT]))

    async def claim_seeds(self, subjects: tuple[str, ...]) -> Candidates:
        try:
            self._read.context = True
            return await claim_seeds(self._read, subjects, self._bounds.rows)
        except (GraphReadError, sa.exc.SQLAlchemyError, TimeoutError) as exc:
            raise RetrievalUnavailableError("claims_read_unavailable") from exc

    def _inside(self, at: datetime | None) -> bool:
        return at is not None and self._bounds.since <= at <= self._bounds.until

    def _current(self, row: GraphRow) -> bool:
        """A span overlaps the window: begun by its end, and lasting to its start."""
        return (row.event_time is not None and row.event_time <= self._bounds.until
                and row.valid_to is not None and row.valid_to >= self._bounds.since)

    def _candidates(
        self,
        rows: tuple[GraphRow, ...],
        limit: int,
        reasons: tuple[str, ...] = (), *, exact: bool = False,
    ) -> Candidates:
        accepted = tuple(row.graph_id for row in rows if self._inside(row.event_time) or (
            exact and row.pointer is not None and row.state == "admitted"
            and row.event_time is not None and row.event_time <= self._bounds.until
        ) or (exact and row.source == "presence_derived_places" and self._current(row)))
        self._claim_keys.update(row.graph_id for row in rows if row.kind == "claim")
        outside = ("time_window",) if len(accepted) != len(rows) else ()
        return Candidates(accepted[:limit], (*outside, *reasons))

    async def resolve_exact_seeds(self, graph_ids: tuple[str, ...]) -> Candidates:
        result = await self._read.resolve_rows(graph_ids)
        self._identity_seeds.update(
            row.graph_id for row in result.values
            if row.pointer is not None and row.pointer[0] == "identity"
        )
        return self._candidates(result.values, self._bounds.rows + 1, _reasons(result), exact=True)

    async def lexical(self, query: str) -> Candidates:
        return await self._ranked(await self._read.lexical(query, titles=self._titles))

    async def vector(self, vector: list[float]) -> Candidates:
        if self._model is None:
            return Candidates()
        return await self._ranked(await self._read.vector(vector, self._model))

    async def _talks(self, rows: Iterable[GraphRow]) -> dict[str, GraphRow]:
        """By message, the talk that stands for it."""
        asked = {row.graph_id for row in rows if row.source == "messages"}
        try:
            if new := sorted(asked - self._talk_of.keys()):
                self._talk_of |= dict.fromkeys(new) | await exchange_rows(self._read, tuple(new))
        except (sa.exc.SQLAlchemyError, GraphReadError, TimeoutError) as exc:
            raise RetrievalUnavailableError("exchange_lookup_unavailable") from exc
        return {key: talk for key in asked if (talk := self._talk_of[key])}

    async def _ranked(self, result: GraphReadResult[GraphRow]) -> Candidates:
        reasons = _reasons(result)
        rows = result.values
        if self._read.context:
            exchanges = await self._talks(rows)
            rows = tuple({
                chosen.graph_id: chosen for row in rows
                if (chosen := exchanges.get(row.graph_id, row))
            }.values())
        # Whether something lies outside the time is the search's to say, not that of its talks.
        outside = ("time_window",) if result.outside_seed_window != "none" else ()
        return replace(self._candidates(rows, self._bounds.rows + 1),
                       reasons=(*outside, *reasons))

    async def walk_frontier(
        self,
        frontier: tuple[str, ...],
        seen: frozenset[str],
    ) -> Mapping[str, Candidates]:
        if not frontier:
            return {}
        links, rows = await self._read.edge_batch(frontier)
        reasons = _reasons(links)
        if not links.values:
            return {anchor: Candidates(reasons=reasons) for anchor in frontier}
        answer = self._read.follows_links
        talks = await self._talks(rows.values()) if answer else {}
        rows = rows | {talk.graph_id: talk for talk in talks.values()}
        # An answer follows talks too, and takes the newest whatever its kind.
        leads = ("claim", "intention", "aggregate") if answer else ("claim", "intention")
        by_anchor: dict[str, set[str]] = {anchor: set() for anchor in frontier}
        # A conversation meets a learned skill only through its skill catalogue.
        whole_unit = self._read._audience is not None and self._read._audience.scope.whole_unit
        for candidate in links.values:
            edge = candidate.edge
            if edge is None:
                continue
            for start, other in ((edge.source, edge.target), (edge.target, edge.source)):
                if start not in by_anchor and start in talks:
                    start = talks[start].graph_id
                other = talks[other].graph_id if other in talks else other
                if (
                    start not in by_anchor
                    or start not in rows
                    or other in seen
                    or other not in rows
                    or (answer and rows[start].unavailable)
                    or rows[other].state in _INACTIVE
                    or (rows[other].part == SKILL_PART and not whole_unit)
                    or rows[other].part == SIGHTING_PART  # Read beside its item.
                ):
                    continue
                # Item index edges connect the subject lookup to evidence.
                # Walking them backwards from every item multiplies the frontier.
                if edge.type == "about" and rows[start].kind == "item" and rows[other].pointer:
                    continue
                if rows[start].pointer is None or (
                    edge.target == start and edge.type == "about"
                    and (rows[other].kind in leads
                         or (start in self._identity_seeds and rows[other].kind == "item"))
                ):
                    by_anchor[start].add(other)
        return {
            anchor: self._candidates(
                tuple(
                    sorted(
                        (rows[key] for key in neighbours),
                        key=lambda row: (
                            not answer and row.kind not in ("claim", "entity", "aggregate"),
                            -row.event_time.timestamp() if row.event_time else 0,
                            row.graph_id,
                        ),
                    )
                ),
                self._bounds.fan_out + 1,
                reasons,
            )
            for anchor, neighbours in by_anchor.items()
        }

    async def fresh_items(self, distances: Mapping[str, int]) -> FreshCandidates:
        reached = tuple(key for key in distances if key in self._claim_keys)
        if not reached:
            return FreshCandidates()
        links: dict[str, tuple[str, datetime]] = {}
        outside: tuple[str, ...] = ()
        until = self._read._time.event_ceiling or self._read._time.clock
        later = await later_evidence(self._read, reached, until)
        reasons = _reasons(later)
        talks = {} if not self._read.follows_links else await self._talks(
            item for _, item in later.values)
        for root, item in ((root, talks.get(row.graph_id, row)) for root, row in later.values):
            if item.graph_id in distances:
                continue
            if not self._inside(item.event_time):
                outside = ("time_window",)
                continue
            old = links.get(item.graph_id)
            if old is None or (distances[root], root) < (distances[old[0]], old[0]):
                links[item.graph_id] = root, item.asserted_at or until
        ordered = sorted(links, key=lambda key: (-links[key][1].timestamp(), key))
        return FreshCandidates(tuple((key, links[key][0]) for key in ordered), (*outside, *reasons))

    async def load(
        self,
        distances: Mapping[str, int],
        already_shown: frozenset[str],
    ) -> tuple[RetrievedRow, ...]:
        return await load_selected(
            self._read, distances, already_shown, fan_out=self._bounds.fan_out,
            call_bytes=self._bounds.call_bytes,
        )


def _reasons(result: GraphReadResult) -> tuple[str, ...]:
    if result.status == "unavailable":
        raise RetrievalUnavailableError(result.cause or "graph_read_unavailable")
    return result.reasons
