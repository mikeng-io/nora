"""The member authority's session: what one signed-in person may be shown of one unit.

Authority comes from managed access answered once per read (`viewer_scopes`), never from
the caller, and never from `lineage_snapshot` or `read_room`, which hold the managed
mutation lock while they ask: a read waits for no writer. Rows come back as the engine
returns them; masking coordinates and screening text is the consumer's job.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, Protocol, TypeVar

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import PLATFORMS, room_key, split_room
from nora.domain.managed import CheckResult
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_ranges import (
    deed_ids_serving,
    open_anchor_ids,
    room_item_ids,
)
from nora.memory.adapters.query_engine_rows import GraphReadError, RowRoute
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_scope import opted_out_rows
from nora.memory.domain.member_scope import MemberScope, Place, evidence_rooms, member_permits
from nora.memory.domain.query_engine import (
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    GraphStop,
)
from nora.memory.domain.retrieval import RetrievalUnavailableError


class MemberScopeSnapshot(Protocol):
    """One viewer's managed access, as `viewer_scopes` answers it."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def rooms(self) -> frozenset[tuple[str, str]]: ...

    @property
    def direct_units(self) -> frozenset[str]: ...

    @property
    def room_units(self) -> Mapping[tuple[str, str], str]: ...


_T = TypeVar("_T")

MemberAccess = Callable[[str], Awaitable[MemberScopeSnapshot | CheckResult]]


async def member_scope(
    viewer_access: MemberAccess,
    access: IdentityAccess,
    lineage: LineagePolicy,
    unit: str,
    viewer: str,
) -> tuple[MemberScope, MemberScopeSnapshot]:
    """Mint the member's scope in `unit` from one answer of managed access."""
    try:
        snapshot = await viewer_access(viewer)
        family = await access.identity_ids(viewer)
    except Exception as exc:
        raise RetrievalUnavailableError("member_access_unavailable") from exc
    if isinstance(snapshot, CheckResult) or family is None:
        raise RetrievalUnavailableError("member_access_unavailable")
    readable = unit in snapshot.units
    rooms = frozenset(
        room_key(platform, ref) for (platform, ref), owner in snapshot.room_units.items()
        if owner == unit and readable
    )
    location = frozenset(
        room_key(room.platform, ref) for room in lineage.rooms
        if room.unit == unit and room.location for ref in room.ids
    )
    scope = MemberScope(
        unit=unit, viewer=viewer, viewer_ids=frozenset((viewer, *family)), rooms=rooms,
        direct=readable and unit in snapshot.direct_units, location_rooms=location,
    )
    return scope, snapshot


class SqlMemberRead(SqlGraphRead):
    """A read under the member authority: every row passes `member_permits` or is absent."""

    def __init__(
        self,
        conn: Any,
        scope: MemberScope,
        snapshot: MemberScopeSnapshot,
        access: IdentityAccess,
        time: GraphReadTime,
        budget: GraphReadBudget,
        deadline: float,
    ) -> None:
        if time.system_at is not None or time.event_ceiling is not None:
            raise RetrievalUnavailableError("member_history_unavailable")
        super().__init__(conn, scope.unit, "member", time, budget, deadline)
        self.scope = scope
        self.snapshot = snapshot
        self._identity = access
        self._places: dict[str, Place] = {}
        self._unplaced: set[str] = set()

    def from_direct_room(self, row: GraphRow) -> bool:
        """Whether an admitted row was said in a direct room (its holder's own)."""
        place = self._places.get(row.origin_room or "")
        return place is not None and place[1] is not None

    async def _place(self, ref: str) -> None:
        """Resolve a stored room reference to one canonical room and its direct holder."""
        if ref in self._places or ref in self._unplaced:
            return
        platform, conversation = split_room(ref)
        platforms = (platform,) if platform is not None else tuple(sorted(PLATFORMS))
        options: set[Place] = set()
        for name in platforms:
            key = room_key(name, conversation)
            holder = await self._identity.direct_holder(name, conversation)
            if holder is not None or key in self.scope.rooms or platform is not None:
                options.add((key, holder))
        if len(options) == 1:
            self._places[ref] = options.pop()
        else:
            self._unplaced.add(ref)

    async def _load_social_preferences(
        self, versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    ) -> set[str]:
        try:
            blocked = await opted_out_rows(self._identity, versions, self._social)
            for image, _ in versions.values():
                refs = evidence_rooms(image.get("origin_room"), image.get("lineage")) or ()
                for ref in refs:
                    await self._place(ref)
        except Exception as exc:
            raise GraphReadError("access_view_unavailable") from exc
        return blocked

    def _permits(
        self, route: RowRoute, image: Mapping[str, Any], removed: bool, *, social_blocked: bool,
    ) -> bool:
        if route.tombstoned:
            # The engine answers a retention tombstone to every authority; a presentation
            # decides what it shows of one (query-engine.md «Authority»).
            return not removed
        return member_permits(
            self.scope, source=route.source, image=image, places=self._places,
            removed=removed, social_blocked=social_blocked,
        )

    async def anchor_candidates(self) -> GraphReadResult[GraphRow]:
        """The unit's open intentions and live situations the member may see, with content."""
        cap = self._budget.candidates
        try:
            async with asyncio.timeout_at(self._deadline):
                ids = await open_anchor_ids(self._conn, self._unit, cap + 1)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return _capped(await self.open_rows(ids[:cap]), len(ids) > cap, "range")

    async def deeds_serving(self, intentions: tuple[str, ...]) -> GraphReadResult[GraphRow]:
        """Deeds of the passes that served `intentions`, newest first, with content."""
        cap = min(self._budget.candidates, self._budget.rows)
        try:
            async with asyncio.timeout_at(self._deadline):
                ids = await deed_ids_serving(self._conn, self._unit, intentions, cap + 1)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        return _capped(await self.open_rows(ids[:cap]), len(ids) > cap, "range")

    async def current(self, graph_ids: tuple[str, ...]) -> GraphReadResult[tuple[str, GraphRow]]:
        """Each visible id's current revision, ended ones included: (asked id, current row)."""
        if self._closed:
            return GraphReadResult("unavailable", cause="snapshot_closed")
        keys = tuple(dict.fromkeys(graph_ids))[: min(self._budget.anchors, self._budget.candidates)]
        try:
            async with asyncio.timeout_at(self._deadline):
                roots = {row.graph_id: row for row, _ in await self._open(keys, "structure")}
                current, incomplete = await advance_revisions(self, roots)
        except GraphReadError as exc:
            return GraphReadResult("unavailable", cause=str(exc))
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        pairs = tuple(
            (root, row) for root, row in current.items()
            if row.state != "superseded" and not row.deleted_source
        )
        if incomplete:
            return GraphReadResult("partial", pairs, GraphStop("revisions", "revision_hops"))
        return _capped(GraphReadResult("ok", pairs), len(graph_ids) > len(keys), "revisions")

    async def items_since(self, ref: str, since: datetime) -> GraphReadResult[int]:
        """How many items the member may see arrived since, in a shared room they may view."""
        place = self._places.get(ref)
        shared = place is not None and place[1] is None and place[0] in self.scope.rooms
        if self._closed or place is None or not shared:
            return GraphReadResult("unavailable", cause="reading_room_unavailable")
        room = (place[0], split_room(place[0])[1])
        cap = self._budget.candidates
        try:
            async with asyncio.timeout_at(self._deadline):
                ids = await room_item_ids(
                    self._conn, self._unit, room, since, self._time.clock, cap,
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


def _capped(result: GraphReadResult[_T], over: bool, operation: Any) -> GraphReadResult[_T]:
    if result.status != "ok" or not over:
        return result
    return GraphReadResult("partial", result.values, GraphStop(operation, "candidates"))
