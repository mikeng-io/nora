"""Admit routed graph rows under one authority and its work budget."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import batched, islice
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.access import IdentityAccess
from nora.domain.lineage import RenderRoom
from nora.infra.sql.cognitive_graph_schema import ENTITY, REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_edges import adjacent_ids, adjacent_structure, successor_keys
from nora.memory.adapters.query_engine_evidence import later_evidence
from nora.memory.adapters.query_engine_ranges import room_item_ids, standing_candidates
from nora.memory.adapters.query_engine_replay import ready_page, unavailable_inputs
from nora.memory.adapters.query_engine_review import review_pages
from nora.memory.adapters.query_engine_rows import (
    GraphReadError,
    RowRoute,
    live_route_statement,
    live_route_values,
    read_known_live_rows,
    read_live_structure,
    read_routes,
    read_versions,
)
from nora.memory.adapters.query_engine_search import lexical_ids, rerank_vector_ids, vector_ids
from nora.memory.adapters.retrieval_scope import _permits
from nora.memory.domain.graph import EdgeType, PointerKind
from nora.memory.domain.pass_inputs import ReviewTarget
from nora.memory.domain.query_engine import (
    EntityGraphKey,
    GraphEdge,
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStop,
    MessageGraphKey,
    ReadAuthority,
    ReadBound,
    ReadOperation,
    ReadProjection,
    ReplayReadyPage,
)
from nora.memory.domain.retrieval import ReadingRoom, RetrievalScope, RetrievalUnavailableError

_STRUCTURAL = frozenset({"cites", "closed_by", "merged_into"})
_INACTIVE = frozenset({"retired", "ended", "superseded", "merged", "tombstoned"})
_Admitted = dict[str, tuple[RowRoute, Mapping[str, Any], bool]]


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
        self._social: dict[str, bool] = {}

    @property
    def unit(self) -> str:
        return self._unit

    def close(self) -> None:
        self._closed = True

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

    async def replay_readiness(self) -> dict[str, int]:
        if self._closed or self._authority != "operator":
            raise RetrievalUnavailableError("replay_authority_unavailable")
        try:
            async with asyncio.timeout_at(self._deadline):
                return await unavailable_inputs(self._conn, self._unit)
        except GraphReadError as exc:
            raise RetrievalUnavailableError(str(exc)) from exc

    async def replay_page(self, after: tuple[datetime, str] | None = None) -> ReplayReadyPage:
        if self._closed or self._authority != "operator":
            raise RetrievalUnavailableError("replay_authority_unavailable")
        async with asyncio.timeout_at(self._deadline):
            return await ready_page(
                self._conn,
                self._unit,
                self._time.event_ceiling or self._time.clock,
                after,
                min(self._budget.rows, self._budget.candidates),
            )

    async def later_items(
        self, claim: str, until: datetime, *, require_subject: bool = False,
    ) -> GraphReadResult[GraphRow]:
        result = await later_evidence(self, (claim,), until, require_subject=require_subject)
        return GraphReadResult(
            result.status, tuple(row for _, row in result.values), result.stop, result.cause,
        )

    async def room_item_count(
        self,
        room: str,
        since: datetime,
        until: datetime,
    ) -> GraphReadResult[int]:
        if self._closed or self._audience is None:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        scope = self._audience.scope
        canonical = scope.room_keys.get(room, room)
        aliases = tuple(alias for alias, key in scope.room_keys.items() if key == canonical)
        if not aliases or (room in self._audience.dm_rooms and canonical != scope.room):
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        cap = self._budget.candidates
        try:
            async with asyncio.timeout_at(self._deadline), self._conn.begin_nested():
                ids = await room_item_ids(
                    self._conn,
                    self._unit,
                    aliases,
                    since,
                    min(until, self._time.event_ceiling or until),
                    cap,
                )
                admitted = await self._open(ids[:cap], "structure")
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        total = (sum(not row.deleted_source for row, _ in admitted),)
        if len(ids) > cap:
            return GraphReadResult("partial", total, GraphStop("range", "candidates"))
        return GraphReadResult("ok", total)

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
        try:
            async with asyncio.timeout_at(self._deadline):
                rows = await self._open(requested, projection)
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        if any(cause is not None for _, cause in rows):
            cause = next(cause for _, cause in rows if cause is not None)
            return GraphReadResult("unavailable", tuple(row for row, _ in rows), cause=cause)
        selected = tuple(row for row, _ in rows[: self._budget.rows])
        if len(rows) > self._budget.rows:
            return GraphReadResult("partial", selected, GraphStop("open", "rows"))
        if len(graph_ids) > cap:
            bound: ReadBound = "anchors" if cap == self._budget.anchors else "candidates"
            return GraphReadResult("partial", selected, GraphStop("open", bound))
        return GraphReadResult("ok", selected)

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
        selected = rows[: self._budget.rows]
        if incomplete:
            return GraphReadResult("partial", selected, GraphStop("revisions", "revision_hops"))
        if len(rows) > self._budget.rows:
            return GraphReadResult("partial", selected, GraphStop("revisions", "rows"))
        if len(graph_ids) > cap:
            bound: ReadBound = "anchors" if cap == self._budget.anchors else "candidates"
            return GraphReadResult("partial", selected, GraphStop("revisions", bound))
        return GraphReadResult("ok", selected)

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
        current = roots.copy()
        for hop in range(self._budget.revision_hops + 1):
            ids = tuple(
                dict.fromkeys(
                    row.graph_id
                    for row in current.values()
                    if (row.kind == "entity" and row.possible_successor is not False)
                    or row.state == "superseded"
                )
            )
            if not ids:
                break
            following = await self._successors(ids)
            if not following:
                break
            rows = {
                row.graph_id: row
                for row, _ in await self._open(
                    tuple(dict.fromkeys(following.values())),
                    "structure",
                )
            }
            latest = {
                root: rows[following[row.graph_id]]
                for root, row in current.items()
                if row.graph_id in following and following[row.graph_id] in rows
            }
            if not latest:
                break
            if hop == self._budget.revision_hops:
                return (), True
            if any(latest[k].graph_id == current[k].graph_id for k in latest):
                raise GraphReadError("revision_cycle")
            current.update(latest)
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
        return tuple(picked.values()), False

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
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed"), {}
        if not endpoints:
            return GraphReadResult("ok"), {}
        cap = min(self._budget.anchors, self._budget.edges)
        keys = tuple(dict.fromkeys(endpoints[:cap]))
        try:
            async with asyncio.timeout_at(self._deadline):
                statement = adjacent_ids(self._unit, keys, types, self._time, cap)
                if self._time.system_at is None:
                    ids, routes, versions = await adjacent_structure(
                        self._conn, self._unit, statement, cap,
                    )
                    if any(routes[key].kind != "edge" for key in ids[:cap]):
                        raise GraphReadError("registry_route_unavailable")
                    admitted_rows = await self._admit(routes, versions)
                    admitted, connected = await self._admit_endpoints(
                        {key: admitted_rows[key] for key in ids[:cap] if key in admitted_rows},
                        known=admitted_rows,
                    )
                else:
                    ids = tuple(await self._conn.scalars(statement))
                    admitted, connected = await self._admit_with_endpoints(ids[:cap])
                picked = self._structural_rows(admitted)
                visible = tuple(picked[key] for key in ids[:cap]
                                if key in picked and picked[key].state == "live")
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc)), {}
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed"), {}
        rows = visible[:self._budget.rows]
        used = {key for row in rows if row.edge for key in (row.edge.source, row.edge.target)}
        endpoint_rows = self._structural_rows({key: connected[key] for key in used})
        if len(ids) > cap or len(endpoints) > cap:
            return GraphReadResult("partial", rows, GraphStop("edges", "edges")), endpoint_rows
        if len(visible) > self._budget.rows:
            return GraphReadResult("partial", rows, GraphStop("edges", "rows")), endpoint_rows
        return GraphReadResult("ok", rows), endpoint_rows

    async def lexical(self, query: str) -> GraphReadResult[GraphRow]:
        return await self._search("lexical", query, None, None)

    async def vector(self, embedding: list[float], model: str) -> GraphReadResult[GraphRow]:
        return await self._search("vector", None, embedding, model)

    async def _search(
        self,
        operation: ReadOperation,
        query: str | None,
        embedding: list[float] | None,
        model: str | None,
    ) -> GraphReadResult[GraphRow]:
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        if self._time.system_at is not None:
            return GraphReadResult("unavailable", cause="history_search_index_unavailable")
        scope = self._audience.scope if self._audience is not None else None
        try:
            async with asyncio.timeout_at(self._deadline):
                if query is not None:
                    ids, exhausted = await lexical_ids(
                        self._conn,
                        self._unit,
                        self._time,
                        scope,
                        query,
                        self._budget.candidates,
                    )
                    visible, incomplete = await self._confirm_search(ids)
                elif embedding is not None and model is not None:
                    cap = self._budget.candidates
                    ids, exhausted, remaining = await vector_ids(
                        self._conn, self._unit, self._time, scope, model, embedding, cap,
                    )
                    visible, incomplete = await self._confirm_search(
                        ids, limit=None if exhausted else cap,
                    )
                    if remaining and not incomplete and len(visible) < cap:
                        later, incomplete = await self._confirm_search(remaining, limit=cap)
                        by_id = {row.graph_id: row for row in (*visible, *later)}
                        ranked = await rerank_vector_ids(
                            self._conn, self._unit, model, embedding, tuple(by_id)[:cap],
                        )
                        visible = tuple(by_id[key] for key in ranked)
                else:
                    raise GraphReadError("search_input_unavailable")
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        if incomplete:
            return GraphReadResult("partial", visible, GraphStop("revisions", "revision_hops"))
        if operation == "vector" and (not exhausted or len(visible) >= self._budget.rows):
            return GraphReadResult("ok", visible[: self._budget.rows])
        if exhausted:
            return GraphReadResult(
                "partial",
                visible[: self._budget.rows],
                GraphStop(operation, "candidates"),
            )
        if len(visible) > self._budget.rows:
            return GraphReadResult(
                "partial", visible[: self._budget.rows], GraphStop(operation, "rows")
            )
        return GraphReadResult("ok", visible)

    async def _confirm_search(
        self, ids: tuple[str, ...], *, limit: int | None = None,
    ) -> tuple[tuple[GraphRow, ...], bool]:
        target = self._budget.rows if limit is None else limit
        confirmed: dict[str, GraphRow] = {}
        for batch in batched(ids, self._budget.candidates):
            rows = await self._open(batch, "structure")
            roots = {row.graph_id: row for row, _ in rows if not row.deleted_source}
            visible, incomplete = await self._resolve_from(roots, False)
            confirmed.update((row.graph_id, row) for row in visible)
            if incomplete or len(confirmed) >= target:
                return tuple(confirmed.values())[:limit], incomplete
        return tuple(confirmed.values()), False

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
            m.platform == room.platform, m.conversation_id == room.conversation_id,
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
        if len(ids) > cap:
            bound: ReadBound = "anchors" if cap == self._budget.anchors else "candidates"
            return GraphReadResult(
                "partial", picked[: self._budget.rows], GraphStop("range", bound)
            )
        if len(picked) > self._budget.rows:
            return GraphReadResult(
                "partial", picked[: self._budget.rows], GraphStop("range", "rows")
            )
        return GraphReadResult("ok", picked)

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
                ids, admitted, standing = await self._anchor_rows(selected, cap, standing_rooms)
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
        keys = tuple(
            EntityGraphKey(*row.pointer, row.graph_id)
            for row in current
            if row.state == "admitted" and row.pointer is not None
        )
        if incomplete:
            return GraphReadResult("partial", keys, GraphStop("range", "revision_hops")), ()
        if len(ids) > cap:
            return GraphReadResult("partial", keys, GraphStop("range", "candidates")), ()
        if len(pointers) > self._budget.anchors:
            return GraphReadResult("partial", keys, GraphStop("range", "anchors")), ()
        if len(keys) > self._budget.rows:
            stop = GraphStop("range", "rows")
            return GraphReadResult("partial", keys[: self._budget.rows], stop), ()
        return GraphReadResult("ok", keys), standing

    async def _anchor_rows(
        self, selected: sa.Select[Any], cap: int, rooms: tuple[str, ...] | None,
    ) -> tuple[tuple[str, ...], _Admitted, tuple[str, ...]]:
        if rooms is None and self._time.system_at is None:
            ids, routes, versions = await read_known_live_rows(
                self._conn, self._unit, "entity", selected,
            )
            ids = tuple(reversed(ids))
            return ids, await self._admit({key: routes[key] for key in ids[:cap]}, versions), ()
        standing = standing_candidates(self._unit, rooms, cap + 1) if rooms is not None else None
        if standing is not None and self._time.system_at is None:
            targets = selected.union_all(standing)
            query = live_route_statement(self._unit).where(REGISTRY.c.id.in_(targets))
            routes, versions = live_route_values(await self._conn.execute(query))
            ids = tuple(sorted((key for key, route in routes.items() if route.kind == "entity"),
                               reverse=True))
            opened = tuple(sorted(
                key for key, route in routes.items() if route.kind == "intention"
            ))
            filtered = {key: routes[key] for key in (*ids[:cap], *opened[:cap])}
            admitted = await self._admit(filtered, versions)
        else:
            ids = tuple(await self._conn.scalars(selected))
            opened = () if standing is None else tuple(await self._conn.scalars(standing))
            admitted = await self._read_structure((*ids[:cap], *opened[:cap]))
        if len(opened) > cap:
            raise GraphReadError("standing_candidate_bound")
        visible = self._structural_rows(admitted)
        return ids, admitted, tuple(key for key in opened
                                    if key in visible and visible[key].state == "open")

    async def _open(
        self,
        ids: tuple[str, ...],
        projection: ReadProjection,
    ) -> list[tuple[GraphRow, str | None]]:
        admitted, _ = await self._admit_with_endpoints(ids)
        chosen = tuple(key for key in ids if key in admitted)
        return await self._finish(chosen, admitted, projection)

    async def _read_structure(self, ids: tuple[str, ...]) -> _Admitted:
        if self._time.system_at is None:
            routes, versions = await read_live_structure(self._conn, self._unit, ids)
            return await self._admit(routes, versions)
        routes = await read_routes(self._conn, self._unit, ids, self._time)
        versions = await read_versions(
            self._conn,
            self._unit,
            (route for route in routes.values() if not route.tombstoned),
            self._time,
            content=False,
        )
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
        admitted = {
            key: (route, image, removed)
            for key, (route, image, removed) in admitted.items()
            if route.kind != "edge"
            or (image.get("src_id") in visible and image.get("dst_id") in visible)
        }
        return admitted, visible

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
        await self._load_social_preferences(versions)
        admitted: _Admitted = {}
        for key, route in routes.items():
            version = versions.get(key)
            if version is None and not (route.tombstoned or route.revoked):
                raise GraphReadError("row_version_unavailable")
            image, revoked = version or ({}, False)
            removed = revoked or route.revoked or image.get("state") == "hidden"
            time = (
                _datetime(image.get("occurred_at") or image.get("asserted_at")) or route.occurred_at
            )
            if (
                self._time.event_ceiling is not None
                and time is not None
                and time > self._time.event_ceiling
            ):
                continue
            if self._permits(route, image, removed):
                admitted[key] = (route, image, removed)
        return admitted

    async def _finish(
        self,
        chosen: tuple[str, ...],
        admitted: Mapping[str, tuple[RowRoute, Mapping[str, Any], bool]],
        projection: ReadProjection,
    ) -> list[tuple[GraphRow, str | None]]:
        content_ids = chosen[: self._budget.rows] if projection == "content" else ()
        payloads = await read_versions(
            self._conn,
            self._unit,
            (
                admitted[key][0]
                for key in content_ids
                if not admitted[key][0].tombstoned and not admitted[key][2]
                and not admitted[key][1].get("aggregate_unavailable")
            ),
            self._time,
            content=True,
        )
        rows: list[tuple[GraphRow, str | None]] = []
        for key in chosen:
            route, image, removed = admitted[key]
            payload = payloads.get(key)
            if payload is not None and payload[1]:
                raise GraphReadError("revocation_snapshot_changed")
            if projection == "content" and image.get("aggregate_unavailable"):
                rows.append((self._project(route, image, None, removed=removed),
                             "aggregate_input_revoked"))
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
        self,
        versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    ) -> None:
        if self._audience is None:
            return
        subjects = {
            person
            for image, revoked in versions.values()
            if not revoked
            and isinstance(person := image.get("person"), str)
            and person not in self._social
        }
        if subjects:
            try:
                opted_out = await self._audience.access.social_off_ids(subjects)
            except Exception as exc:
                raise GraphReadError("access_view_unavailable") from exc
            self._social.update((person, person in opted_out) for person in subjects)

    def _permits(self, route: RowRoute, image: Mapping[str, Any], removed: bool) -> bool:
        if removed and self._authority in ("audience", "subject"):
            return False
        if route.tombstoned:
            return True
        if image.get("exposure") == "operator" and self._authority != "operator":
            return False
        if self._authority == "subject":
            return self._subject in (image.get("identities") or ())
        if self._audience is None:
            return self._authority in ("mechanical", "operator")
        audience = self._audience
        scope = audience.scope
        exclusions = frozenset(image.get("excluded_identities") or ())
        if exclusions and (not scope.audience_complete or scope.audience & exclusions):
            return False
        origin = image.get("origin_room")
        dm = origin in audience.dm_rooms or image.get("conversation_type") == "dm"
        if route.kind == "item" and dm and (not scope.is_dm or origin not in audience.aliases):
            return False
        if isinstance(person := image.get("person"), str) and self._social.get(person, False):
            return False
        return _permits(
            image.get("lineage"),
            audience.target,
            origin=origin,
            source=route.source,
            dm_rooms=audience.dm_rooms,
            reading_room=scope.room,
        )

    def _project(
        self,
        route: RowRoute,
        image: Mapping[str, Any],
        payload: Mapping[str, Any] | None,
        *,
        removed: bool,
    ) -> GraphRow:
        edge = None
        if route.kind == "edge" and (not removed or image.get("type") in _STRUCTURAL):
            edge = GraphEdge(image["src_id"], image["dst_id"], cast(EdgeType, image["type"]))
        occurred = (
            _datetime(image.get("occurred_at") or image.get("asserted_at")) or route.occurred_at
        )
        state = "tombstoned" if route.tombstoned else image.get("state", "hidden")
        if removed:
            return GraphRow(
                self._unit,
                route.graph_id,
                route.kind,
                route.source,
                state,
                None,
                replaces=image.get("replaces"),
                edge=edge,
            )
        valid_to = _datetime(image.get("valid_to"))
        at = self._time.event_ceiling or self._time.system_at or self._time.clock
        if (
            route.kind == "claim"
            and state in ("live", "awaiting_weighing")
            and valid_to is not None
            and valid_to <= at
        ):
            state = "ended"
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
            _datetime(image.get("asserted_at")),
            image.get("origin_room"),
            image.get("exposure"),
            image.get("possible_successor"),
        )


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None
