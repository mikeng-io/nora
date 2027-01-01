"""Admit routed graph rows under one authority and its work budget."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from itertools import islice
from time import monotonic
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.access import IdentityAccess
from nora.domain.lineage import RenderRoom
from nora.infra.sql.activity_schema import EVENT, SESSION
from nora.infra.sql.cognitive_graph_schema import ENTITY
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_clock import (
    _instant,
    at_clock,
    shown_assertion,
    withheld_content,
)
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_edges import advance_revisions, read_edges, successor_keys
from nora.memory.adapters.query_engine_evidence import later_evidence, newer_items
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_ranges import standing_candidates
from nora.memory.adapters.query_engine_readable import perhaps_readable
from nora.memory.adapters.query_engine_refusals import only_links_unread
from nora.memory.adapters.query_engine_replay import ready_page, unavailable_inputs
from nora.memory.adapters.query_engine_reuse import Admitted as _Admitted
from nora.memory.adapters.query_engine_reuse import RetrievalReadReuse, read_contents
from nora.memory.adapters.query_engine_review import review_pages
from nora.memory.adapters.query_engine_rows import (
    GraphReadError,
    RowRoute,
    read_known_live_rows,
    read_live_structure,
    read_routes,
    read_versions,
)
from nora.memory.adapters.query_engine_search import (
    ROOM_KEY_READY,
    lexical_ids,
    rerank_vector_ids,
    vector_ids,
)
from nora.memory.adapters.retrieval_scope import opted_out_rows, read_cause
from nora.memory.adapters.room_sightings import RoomSightings
from nora.memory.domain.graph import EdgeType, PointerKind
from nora.memory.domain.pass_inputs import ReviewTarget
from nora.memory.domain.query_engine import (
    LINKS_UNREAD,
    REVISIONS_UNREAD,
    ROW_UNAVAILABLE,
    EntityGraphKey,
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStop,
    MessageGraphKey,
    OutsideSeedWindow,
    ReadAuthority,
    ReadBound,
    ReadOperation,
    ReadProjection,
    ReplayReadyPage,
    UnknownReplayInputs,
)
from nora.memory.domain.retrieval import ReadingRoom, RetrievalScope, RetrievalUnavailableError

_STRUCTURAL = frozenset({"cites", "closed_by", "merged_into"})
_INACTIVE = frozenset({"retired", "ended", "superseded", "merged", "tombstoned"})


@dataclass(frozen=True, slots=True)
class _Audience:
    access: IdentityAccess
    target: RenderRoom
    scope: RetrievalScope
    dm_rooms: frozenset[str]
    aliases: frozenset[str]
    reading: ReadingRoom


class SqlGraphRead:
    def __init__(
        self,
        conn: AsyncConnection,
        unit: str,
        authority: ReadAuthority,
        time: GraphReadTime,
        budget: GraphReadBudget,
        deadline: float,
        audience: _Audience | None = None,
        subject: str | None = None,
    ) -> None:
        self._conn = conn
        self._unit = unit
        self._authority = authority
        self._time = time
        self._budget = budget
        self._deadline = deadline
        self._audience = audience
        self._subject = subject
        self._closed = False
        self._room_key_ready: bool | None = None
        self._social: dict[str, bool] = {}
        self._clearance = audience.scope.clearance if audience is not None else None
        self.room_sightings = RoomSightings.heard_by(conn, unit, audience)
        self._reuse: RetrievalReadReuse | None = None
        self._unsure: set[str] = set()  # Left out while nobody could look who is whom.
        self._begin_by: float | None = None
        self.context = self.follows_links = False  # For what a pass is shown; for an answer.

    def reuse_retrieval_work(self) -> None:
        if self._time.system_at is None:
            cap = min(self._budget.anchors, self._budget.edges)
            self._reuse = RetrievalReadReuse(self._budget.rows + self._budget.edges, cap)

    def know_tables(self, tables: Mapping[str, str]) -> None:
        """The table of each id a statement of this read named, so that it is not looked up."""
        if self._reuse is not None:
            self._reuse.tables.update(tables)

    @property
    def unit(self) -> str:
        return self._unit

    @property
    def left_out(self) -> str | None:
        return LINKS_UNREAD if self._unsure else None

    @contextmanager
    def unsure(self) -> Iterator[set[str]]:
        """The ids of what is asked about in here and is closed only because nobody could look.
        One that is closed whatever they would have seen is not among them."""
        before, self._unsure = self._unsure, set()
        here = self._unsure
        try:
            yield here
        finally:
            self._unsure = before | here

    @property
    def ends_at(self) -> float | None:
        """When a search is given up; where it is `apart`, Postgres says so itself."""
        return self._deadline if self._begin_by is None else None

    @contextmanager
    def beginning_by(self, time: float) -> Iterator[None]:
        self._begin_by = time
        try:
            yield
        finally:
            self._begin_by = None

    def may_begin(self) -> None:
        """Raises where this read is over, or it is too late to begin another statement."""
        if self._closed:
            raise GraphReadError("snapshot_closed")
        if asyncio.get_running_loop().time() >= (self._begin_by or self._deadline):
            raise TimeoutError

    def shows_origin(self, origin: str | None) -> bool:
        """A row grounded in a private chat shows only in its holder's own ones."""
        if self._audience is None:
            return False
        return self._clearance is None or self._clearance.names(origin)

    def close(self) -> None:
        self._closed = True
        self._reuse = None

    def _asks_about(self, people: frozenset[str]) -> bool:
        return self._audience is not None and people <= self._audience.scope.audience

    async def activity_rows(
        self, people: frozenset[str], start: datetime, end: datetime,
    ) -> AsyncIterator[GraphRow]:
        """Seek keys by interval, then use normal audience and revocation admission."""
        if self._closed or not self._asks_about(people):
            raise GraphReadError("activity_scope_unavailable")
        s, e = SESSION.c, EVENT.c
        found = await find(self, sa.union_all(
            sa.select(s.graph_id, s.valid_from.label("at")).where(
                *perhaps_readable(SESSION, self.unit, self._clearance), s.person_id.in_(people),
                s.valid_from <= end, sa.or_(s.valid_to.is_(None), s.valid_to > start)),
            sa.select(e.graph_id, e.occurred_at).where(
                *perhaps_readable(EVENT, self.unit, self._clearance), e.person_id.in_(people),
                e.event == "milestone", e.occurred_at.between(start, end)),
        ).order_by("at", "graph_id"), None, keep=lambda row: row.state == "live",
            projection="content")
        if not (page := found.answer()).whole:
            raise GraphReadError("activity_page_unavailable")
        for row in page.values:
            yield row

    async def review_targets(self) -> AsyncIterator[tuple[ReviewTarget, ...]]:
        if self._closed or self._authority != "mechanical":
            raise RetrievalUnavailableError("review_authority_unavailable")
        async with asyncio.timeout_at(self._deadline):
            async for page in review_pages(
                self._conn,
                self._unit,
                self._time.clock,
                self._budget.rows,
            ):
                yield page

    async def replay_readiness(
        self, since: datetime | None = None,
    ) -> tuple[UnknownReplayInputs, ...]:
        if self._closed or self._authority != "operator":
            raise RetrievalUnavailableError("replay_authority_unavailable")
        until = self._time.event_ceiling or self._time.clock
        try:
            async with asyncio.timeout_at(self._deadline):
                return await unavailable_inputs(self._conn, self._unit, until, since)
        except GraphReadError as exc:
            raise RetrievalUnavailableError(str(exc)) from exc

    async def replay_page(
        self, after: tuple[datetime, str] | None = None, since: datetime | None = None,
    ) -> ReplayReadyPage:
        if self._closed or self._authority != "operator":
            raise RetrievalUnavailableError("replay_authority_unavailable")
        until = self._time.event_ceiling or self._time.clock
        limit = min(self._budget.rows, self._budget.candidates)
        async with asyncio.timeout_at(self._deadline):
            return await ready_page(self._conn, self._unit, until, after, limit, since)

    async def later_items(
        self, claim: str, until: datetime, *, require_subject: bool = False,
    ) -> GraphReadResult[GraphRow]:
        result = await later_evidence(self, (claim,), until, require_subject=require_subject)
        return result.carrying(tuple(row for _, row in result.values))

    async def newer_items(
        self, room: str, since: tuple[datetime, ...], until: datetime,
    ) -> GraphReadResult[int | None]:
        return await newer_items(self, room, since, until)

    async def open_rows(
        self,
        graph_ids: tuple[str, ...],
        *,
        projection: ReadProjection = "content",
    ) -> GraphReadResult[GraphRow]:
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        cap = min(self._budget.anchors, self._budget.candidates)
        requested = tuple(dict.fromkeys(islice(graph_ids, cap)))
        if not requested:
            return GraphReadResult("ok")
        started = monotonic()
        deadline = asyncio.timeout_at(self._deadline)
        try:
            async with deadline:
                with self.unsure() as unsure:
                    rows = await self._open(requested, projection)
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
            cause = statement_failure("open_rows", exc, started, expired=deadline.expired())
            return GraphReadResult("unavailable", cause=cause)
        withheld = next((cause for _, cause in rows if cause is not None), None)
        selected = tuple(row for row, _ in (rows if withheld else rows[: self._budget.rows]))
        if unsure.intersection(requested) and withheld in (None, *ROW_UNAVAILABLE):
            withheld = LINKS_UNREAD  # What else withholds a row, the row itself says.
        return GraphReadResult(
            "unavailable" if withheld else "ok", selected,
            self._stop("open", len(graph_ids) > cap, len(rows)), withheld)

    def _stop(self, operation: ReadOperation, more: bool, rows: int) -> GraphStop | None:
        """The bound an operation reached: with `rows`, or as it was asked for `more` than fits."""
        if rows > self._budget.rows:
            return GraphStop(operation, "rows")
        first: ReadBound = (
            "anchors" if self._budget.anchors <= self._budget.candidates else "candidates")
        return GraphStop(operation, first) if more else None

    async def resolve_rows(
        self,
        graph_ids: tuple[str, ...],
        *,
        retain_inactive_anchor: bool = True,
    ) -> GraphReadResult[GraphRow]:
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        cap = min(self._budget.anchors, self._budget.candidates)
        keys = tuple(dict.fromkeys(graph_ids[:cap]))
        try:
            async with asyncio.timeout_at(self._deadline):
                rows, incomplete = await self._resolve(keys, retain_inactive_anchor)
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return GraphReadResult(
            "partial" if incomplete else "ok", rows[: self._budget.rows],
            self._stop("revisions", len(graph_ids) > cap, len(rows)),
            REVISIONS_UNREAD if incomplete else None)

    async def _resolve(
        self,
        keys: tuple[str, ...],
        retain_inactive_anchor: bool,
    ) -> tuple[tuple[GraphRow, ...], bool]:
        roots = {row.graph_id: row for row, _ in await self._open(keys, "structure")}
        return await self._resolve_from(roots, retain_inactive_anchor)

    async def _resolve_from(
        self, roots: dict[str, GraphRow], retain_inactive_anchor: bool,
    ) -> tuple[tuple[GraphRow, ...], bool]:
        current, incomplete = await advance_revisions(self, roots)
        picked = {
            row.graph_id: row
            for root, row in current.items()
            if row.state not in _INACTIVE
            or (
                retain_inactive_anchor
                and row.graph_id == root
                and (
                    row.state in ("ended", "retired")
                    or (row.deleted_source and self._time.system_at is not None)
                )
            )
        }
        return tuple(picked.values()), incomplete

    async def _successors(self, ids: tuple[str, ...]) -> dict[str, str]:
        by_prior, merges = await successor_keys(
            self._conn, self._unit, ids, self._budget.edges,
        )
        if len(merges) > self._budget.edges:
            raise GraphReadError("merge_evidence_unavailable")
        for row, _ in await self._open(merges, "structure"):
            if row.edge is not None and row.state == "live":
                by_prior[row.edge.source] = row.edge.target
        return by_prior

    async def edges(
        self,
        endpoints: tuple[str, ...],
        types: tuple[EdgeType, ...] = (),
    ) -> GraphReadResult[GraphRow]:
        result, _ = await self.edge_batch(endpoints, types)
        return result

    async def edge_batch(
        self,
        endpoints: tuple[str, ...],
        types: tuple[EdgeType, ...] = (),
    ) -> tuple[GraphReadResult[GraphRow], dict[str, GraphRow]]:
        return await read_edges(self, endpoints, types)

    async def lexical(self, query: str, *, titles: bool = False) -> GraphReadResult[GraphRow]:
        return await self._search("lexical", query, None, None, titles=titles)

    async def vector(self, embedding: list[float], model: str) -> GraphReadResult[GraphRow]:
        return await self._search("vector", None, embedding, model)

    async def _search(
        self,
        operation: ReadOperation,
        query: str | None,
        embedding: list[float] | None,
        model: str | None,
        *,
        titles: bool = False,
    ) -> GraphReadResult[GraphRow]:
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        if self._time.system_at is not None:
            return GraphReadResult("unavailable", cause="history_search_index_unavailable")
        window = self._time.seed_window
        end = self._time.seed_end
        if window is not None and end is not None and window.since > end:
            return GraphReadResult("ok")
        scope = self._audience.scope if self._audience is not None else None
        try:
            async with asyncio.timeout_at(self._deadline):
                if self._room_key_ready is None:
                    self._room_key_ready = bool(await self._conn.scalar(ROOM_KEY_READY))
                if not self._room_key_ready:
                    raise GraphReadError("search_room_key_unavailable")
                if query is not None:
                    places = self._budget.rows
                    found = await lexical_ids(
                        self._conn, self._unit, self._time, scope, query, titles=titles)
                elif embedding is not None and model is not None:
                    places = self._budget.candidates
                    found = await vector_ids(
                        self._conn, self._unit, self._time, scope, model, embedding, places)
                    places = self._budget.rows if found.exceeded else places
                else:
                    raise GraphReadError("search_input_unavailable")
                result, outside = await self._current(found.ids, places)
                rows = result.values[:places]
                if found.remaining and len(rows) < places:
                    # By the vector's first part alone so far; those found are put in order by all.
                    more, beyond = await self._current(found.remaining, places)
                    by_id = {row.graph_id: row for row in (*rows, *more.values)}
                    rows = tuple(by_id[key] for key in await rerank_vector_ids(
                        self._conn, self._unit, cast(str, model), cast("list[float]", embedding),
                        tuple(by_id)[:places]))
                    # What nobody could look for outweighs single rows that were not read.
                    result = result if result.cause and more.status != "unavailable" else more
                    outside = outside or beyond
                seen: OutsideSeedWindow = "witness" if outside else "none"
                if not outside and found.outside.ids:
                    # Whether one that the time leaves out would have been found as well.
                    beside, outside = await self._current(found.outside.ids, 1)
                    seen = "witness" if outside else "unproved" if beside.cause else "none"
                if seen == "none" and found.outside.overflow:
                    seen = "unproved"
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        if result.status == "unavailable":
            return result
        stop = (None if not found.exceeded else GraphStop("lexical", "breadth")
                if operation == "lexical" else GraphStop("vector", "candidates")
                if len(rows) < self._budget.rows else None)
        return GraphReadResult(
            result.status, rows[:self._budget.rows], stop, result.cause, outside_seed_window=seen)

    async def _current(
        self, ids: tuple[str, ...], places: int,
    ) -> tuple[GraphReadResult[GraphRow], bool]:
        """The current versions of `ids` in the time that is searched; whether one is outside."""
        outside = []

        def inside(row: GraphRow) -> bool:
            if not (admitted := self._time.admits_seed(row.event_time)) and row.event_time:
                outside.append(row)
            return admitted and row.unavailable is None  # A search does not tell of what it lacks.

        found = await find(self, ids, places, keep=inside, current=True, phase="search")
        return found.answer(), bool(outside)

    async def message_keys(self, ids: tuple[int, ...]) -> GraphReadResult[MessageGraphKey]:
        if self._closed or self._audience is None:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        if not ids:
            return GraphReadResult("ok")
        room = self._audience.reading
        cap = min(self._budget.anchors, self._budget.candidates)
        m = MESSAGES.c
        keys = sa.select(m.graph_id).where(
            m.id.in_(ids[:cap]), m.unit == self._unit, m.graph_id.is_not(None),
            m.origin_room.in_(sorted(self._audience.aliases)) if room.whole_unit else sa.and_(
                m.platform == room.platform, m.conversation_id == room.conversation_id,
            ),
        )
        try:
            async with asyncio.timeout_at(self._deadline):
                if self._time.system_at is None:
                    _, routes, versions = await read_known_live_rows(
                        self._conn, self._unit, "messages", keys,
                    )
                    admitted = await self._admit(routes, versions)
                else:
                    admitted = await self._read_structure(tuple(await self._conn.scalars(keys)))
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        by_native = {
            image["id"]: key for key, (_, image, _) in admitted.items()
            if image.get("state") == "live" and "id" in image
        }
        picked = tuple(MessageGraphKey(native, by_native[native]) for native in ids
                       if native in by_native)
        return GraphReadResult(
            "ok", picked[: self._budget.rows], self._stop("range", len(ids) > cap, len(picked)))

    async def entity_keys(
        self,
        pointers: tuple[tuple[PointerKind, str], ...],
    ) -> GraphReadResult[EntityGraphKey]:
        result, _ = await self.anchor_keys(pointers)
        return result

    async def anchor_keys(
        self,
        pointers: tuple[tuple[PointerKind, str], ...],
        *,
        standing_rooms: tuple[str, ...] | None = None,
    ) -> tuple[GraphReadResult[EntityGraphKey], tuple[str, ...]]:
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed"), ()
        if not pointers and standing_rooms is None:
            return GraphReadResult("ok"), ()
        e = ENTITY.c
        cap = self._budget.candidates
        selected = sa.select(e.id).where(
            e.unit == self._unit,
            sa.tuple_(e.pointer_kind, e.pointer_ref).in_(pointers[:self._budget.anchors]),
        ).order_by(e.id.desc()).limit(cap + 1)
        try:
            async with asyncio.timeout_at(self._deadline):
                if self._time.system_at is None:
                    ids, routes, versions = await read_known_live_rows(
                        self._conn, self._unit, "entity", selected)
                    ids = tuple(reversed(ids))
                    admitted = await self._admit({key: routes[key] for key in ids[:cap]}, versions)
                else:
                    ids = tuple(await self._conn.scalars(selected))
                    admitted = await self._read_structure(ids[:cap])
                by_pointer = {
                    row.pointer: row for row in self._structural_rows(admitted).values()
                    if row.pointer is not None
                }
                current, incomplete = await self._resolve_from(
                    {row.graph_id: row for row in by_pointer.values()}, False,
                )
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc)), ()
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed"), ()
        standing = GraphReadResult[GraphRow]("ok") if standing_rooms is None else (await find(
            self, standing_candidates(self, standing_rooms), None, within=cap,
            keep=lambda row: row.state == "open")).answer()
        if standing.status == "unavailable" or standing.stop:
            return GraphReadResult(
                "unavailable", cause=standing.cause or "standing_candidate_bound"), ()
        keys = tuple(
            EntityGraphKey(*row.pointer, row.graph_id)
            for row in current
            if row.state == "admitted" and row.pointer is not None
        )
        stop = (GraphStop("range", "candidates") if len(ids) > cap else
                self._stop("range", len(pointers) > self._budget.anchors, len(keys)))
        result = GraphReadResult(
            "partial" if incomplete else "ok", keys[: self._budget.rows], stop,
            REVISIONS_UNREAD if incomplete else None)
        return result, tuple(row.graph_id for row in standing.values) if result.whole else ()

    async def _open(
        self,
        ids: tuple[str, ...],
        projection: ReadProjection,
    ) -> list[tuple[GraphRow, str | None]]:
        admitted, _ = await self._admit_with_endpoints(ids)
        chosen = tuple(key for key in ids if key in admitted)
        return await self._finish(chosen, admitted, projection)

    async def _open_by(
        self, links: tuple[str, ...], ids: tuple[str, ...], projection: ReadProjection,
    ) -> tuple[set[str], list[tuple[GraphRow, str | None]]]:
        """Those of `links` that may be known here, and the rows of `ids`, in one look at both."""
        admitted = await self._read_structure(tuple(dict.fromkeys((*links, *ids))))
        own, _ = await self._admit_endpoints({key: admitted[key] for key in ids if key in admitted})
        return self._there({key: admitted[key] for key in links if key in admitted}), (
            await self._finish(tuple(key for key in ids if key in own), own, projection))

    def _there(self, admitted: _Admitted) -> set[str]:
        """What was not taken back. What was revised since was said, and what rests on it stands."""
        return {key for key, row in self._structural_rows(admitted).items()
                if not (row.revoked or row.deleted_source)}

    async def _read_structure(self, ids: tuple[str, ...]) -> _Admitted:
        if ids:
            self.may_begin()
        if self._time.system_at is None:
            reuse = self._reuse
            known = {} if reuse is None else reuse.structure
            unread = tuple(key for key in ids if key not in known)
            admitted = await self._read_live(unread, {} if reuse is None else reuse.tables)
            if reuse is not None:
                reuse.remember_structure(admitted)
                return {**{key: known[key] for key in ids if key in known}, **admitted}
            return admitted
        routes = await read_routes(self._conn, self._unit, ids, self._time)
        versions = await read_versions(
            self._conn,
            self._unit,
            (route for route in routes.values() if not route.tombstoned),
            self._time,
            content=False,
        )
        return await self._admit(routes, versions)

    async def _read_live(self, ids: tuple[str, ...], tables: Mapping[str, str]) -> _Admitted:
        routes, versions = await read_live_structure(
            self._conn, self._unit, ids, self._time,
            sources={key: tables[key] for key in ids if key in tables})
        return await self._admit(routes, versions)

    async def _admit_with_endpoints(self, ids: tuple[str, ...]) -> tuple[_Admitted, _Admitted]:
        admitted = await self._read_structure(ids)
        return await self._admit_endpoints(admitted)

    async def _admit_endpoints(
        self, admitted: _Admitted, *, known: _Admitted | None = None,
    ) -> tuple[_Admitted, _Admitted]:
        endpoints = tuple(
            dict.fromkeys(
                endpoint
                for route, image, _ in admitted.values()
                if route.kind == "edge"
                for endpoint in (image.get("src_id"), image.get("dst_id"))
                if endpoint is not None
            )
        )
        if not endpoints:
            return admitted, {}
        if len(endpoints) > self._budget.edges:
            raise GraphReadError("edge_endpoint_bound")
        visible = await self._read_structure(endpoints) if known is None else known
        lost = {key: ends for key, (route, image, _) in admitted.items() if route.kind == "edge"
                and (ends := {image.get("src_id"), image.get("dst_id")} - visible.keys())}
        # Of a line nobody can say more than of its ends.
        self._unsure |= {key for key, ends in lost.items() if ends <= self._unsure}
        return {key: one for key, one in admitted.items() if key not in lost}, visible

    def _structural_rows(self, admitted: _Admitted) -> dict[str, GraphRow]:
        return {
            key: self._project(route, image, None, removed=removed)
            for key, (route, image, removed) in admitted.items()
        }

    async def _admit(
        self,
        routes: Mapping[str, RowRoute],
        versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    ) -> _Admitted:
        blocked_social = await self._load_social_preferences(versions)
        blocked_social |= await self.room_sightings.untold(versions)
        admitted: _Admitted = {}
        for key, route in routes.items():
            version = versions.get(key)
            if version is None and not (route.tombstoned or route.revoked):
                raise GraphReadError("row_version_unavailable")
            image, revoked = version or ({}, False)
            removed = revoked or route.revoked or image.get("state") == "hidden"
            event = image.get("occurred_at") or image.get("asserted_at")
            time = _instant(event) or route.occurred_at
            if route.source == "graph_exchange":
                time = _instant(image.get("asserted_at")) or time
            if not self._permits(route, image, removed, social_blocked=key in blocked_social):
                continue
            if (shown := at_clock(key, route, image, time, self._time.event_ceiling)) is None:
                continue
            admitted[key] = (route, shown, removed)
        return admitted

    async def _finish(
        self,
        chosen: tuple[str, ...],
        admitted: Mapping[str, tuple[RowRoute, Mapping[str, Any], bool]],
        projection: ReadProjection,
    ) -> list[tuple[GraphRow, str | None]]:
        content_ids = chosen[: self._budget.rows] if projection == "content" else ()
        wanted = [
            admitted[key][0] for key in content_ids
            if not admitted[key][0].tombstoned and not admitted[key][2]
            and not admitted[key][1].get("aggregate_unavailable")]
        load = partial(read_contents, self._conn, self._unit, time=self._time)
        payloads = await (load(wanted) if self._reuse is None
                          else self._reuse.contents(wanted, load))
        rows: list[tuple[GraphRow, str | None]] = []
        for key in chosen:
            route, image, removed = admitted[key]
            payload = payloads.get(key)
            if payload is not None and payload[1]:
                raise GraphReadError("revocation_snapshot_changed")
            if projection == "content" and (withheld := withheld_content(image)):
                rows.append((self._project(route, image, None, removed=removed), withheld))
                continue
            if key in content_ids and payload is None and not (route.tombstoned or removed):
                raise GraphReadError("row_version_unavailable")
            row = self._project(route, image, payload[0] if payload else None, removed=removed)
            if projection == "content" and removed:
                rows.append((row, "revoked_content"))
            elif projection == "content" and route.tombstoned and self._time.system_at is not None:
                rows.append((row, "tombstoned_since"))
            elif projection == "structure" or not route.tombstoned:
                rows.append((row, None))
        return rows

    async def _load_social_preferences(
        self, versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    ) -> set[str]:
        if self._audience is None:
            return set()
        try:
            return await opted_out_rows(self._audience.access, versions, self._social)
        except Exception as exc:
            raise GraphReadError(read_cause(exc)) from exc

    def _permits(
        self, route: RowRoute, image: Mapping[str, Any], removed: bool, *, social_blocked: bool,
    ) -> bool:
        if removed and self._authority in ("audience", "subject"):
            return False
        if route.tombstoned:
            return True
        if image.get("exposure") == "operator" and self._authority != "operator":
            return False
        if self._authority == "subject":
            if route.source == "nora_pass_output" and image.get("output_kind") == "handoff_note":
                return False
            return self._subject in (image.get("identities") or ())
        if self._audience is None:
            return self._authority in ("mechanical", "operator")
        audience = self._audience
        scope = audience.scope
        # The address of a private chat may be nobody's any more: what it was then still holds.
        if social_blocked or (image.get("conversation_type") == "dm" and not scope.is_dm):
            return False
        if scope.clearance is None:
            return False
        if scope.clearance.permits(
            image.get("lineage"), origin=image.get("origin_room"), source=route.source,
            pointer=image.get("pointer_kind") is not None, record=route.graph_id,
        ):
            return True
        if only_links_unread(scope.clearance, route.source, image, route.graph_id):
            self._unsure.add(route.graph_id)
        return False

    def _project(
        self,
        route: RowRoute,
        image: Mapping[str, Any],
        payload: Mapping[str, Any] | None,
        *,
        removed: bool,
    ) -> GraphRow:
        if route.tombstoned and not removed:
            return GraphRow(
                self._unit, route.graph_id, route.kind, "", "tombstoned", route.occurred_at,
                deleted_source=True, content_hash=route.content_hash,
            )
        edge = None
        if route.kind == "edge" and (not removed or image.get("type") in _STRUCTURAL):
            edge = GraphEdge(
                image["src_id"], image["dst_id"], cast(EdgeType, image["type"]),
            )
        occurred = (
            _instant(image.get("occurred_at") or image.get("asserted_at")) or route.occurred_at
        )
        state = "tombstoned" if route.tombstoned else image.get("state", "hidden")
        if removed:
            return GraphRow(
                self._unit, route.graph_id, route.kind, route.source, state, None,
                replaces=image.get("replaces"), edge=edge, revoked=True,
            )
        valid_to = _instant(image.get("valid_to"))
        at = self._time.event_ceiling or self._time.system_at or self._time.clock
        if (
            route.kind == "claim"
            and state in ("live", "awaiting_weighing")
            and valid_to is not None
            and valid_to <= at
        ):
            state = "ended"
        asserted = shown_assertion(_instant(image.get("asserted_at")), self._time.event_ceiling)
        pointer = None
        kind, ref = image.get("pointer_kind"), image.get("pointer_ref")
        if route.kind == "entity" and kind is not None and isinstance(ref, str):
            pointer = (cast(PointerKind, kind), ref)
        return GraphRow(
            self._unit,
            route.graph_id,
            route.kind,
            route.source,
            state,
            occurred,
            image.get("replaces"),
            route.tombstoned,
            edge,
            payload,
            pointer,
            asserted,
            image.get("origin_room"),
            image.get("exposure"),
            image.get("possible_successor"), valid_to=valid_to, part=image.get("part"),
            ended_at=_instant(image.get("ended_at")), unavailable=withheld_content(image),
        )
