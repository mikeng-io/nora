"""One work list for replay and its coverage, scoped like graph retrieval."""

from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import split_room
from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_RECEIPT,
)
from nora.memory.adapters.query_engine import SqlGraphQueryEngine, _read_snapshot
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, ReadyGraphInput
from nora.memory.domain.retrieval import ReadingRoom, RetrievalUnavailableError
from nora.memory.domain.wake import NotObservable, ReplayCoverage, ReplayItem


class SqlReplayReceipts:
    def __init__(
        self,
        engine: AsyncEngine,
        access: IdentityAccess,
        lineage: LineagePolicy,
        *,
        zone: ZoneInfo,
    ) -> None:
        self._engine = engine
        self._queries = SqlGraphQueryEngine(engine, access, lineage, zone=zone)
        self._access = RetrievalAccess(access, lineage)

    @asynccontextmanager
    async def unit_lock(self, unit: str) -> AsyncIterator[None]:
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.select(
                    sa.func.pg_advisory_xact_lock(
                        sa.func.hashtextextended(f"graph-replay:{unit}", 0),
                    )
                )
            )
            yield

    async def coverage(
        self, unit: str, until: datetime, *, since: datetime | None = None,
        room: str | None = None,
    ) -> ReplayCoverage:
        """Pending inputs in `since <= t <= until` read in `room` (a room key), with
        the unprovable ones split by those bounds. Reads stay bounded by `until` only."""
        time = GraphReadTime(until, event_ceiling=until)
        budget = GraphReadBudget(256, 256, 1, 256, 120)
        pending: list[tuple[ReplayItem, str | None]] = []
        _, keys, direct = await self._access.unit_room_index(unit)
        excluded: dict[str, NotObservable] = {}
        async with (
            _read_snapshot(self._engine) as conn,
            self._queries.open_operator(
                unit,
                time,
                budget,
                transaction=conn,
            ) as operator,
        ):
            unavailable: Counter[str] = Counter()
            outside: Counter[str] = Counter()
            for unknown in await operator.replay_readiness(since):
                bounded = not unknown.located or (
                    unknown.in_window and (room is None or keys.get(unknown.origin_room) == room)
                )
                (unavailable if bounded else outside)[unknown.source] += unknown.count
            after = None
            while True:
                batch = await operator.replay_page(after, since)
                unavailable.update(batch.stale_membership)
                pending.extend(
                    item for item in await self._screen_page(
                        conn,
                        operator,
                        batch.items,
                        time,
                        budget,
                        excluded,
                        unavailable,
                        keys, direct,
                    )
                    if room is None or keys.get(item[0].origin) == room
                )
                if batch.after is None:
                    break
                after = batch.after
        return ReplayCoverage(tuple(pending), excluded, dict(unavailable), dict(outside))

    async def _screen_page(
        self,
        conn: AsyncConnection,
        operator: SqlGraphRead,
        items: tuple[ReadyGraphInput, ...],
        time: GraphReadTime,
        budget: GraphReadBudget,
        excluded: dict[str, NotObservable],
        unavailable: Counter[str],
        keys: dict[str, str], direct: frozenset[str],
    ) -> tuple[tuple[ReplayItem, str | None], ...]:
        opened = await operator.open_rows(
            tuple(item.graph_id for item in items), projection="structure"
        )
        if not opened.whole:
            raise RetrievalUnavailableError(opened.cause or "replay_candidate_bound")
        rows = {row.graph_id: row for row in opened.values}
        pending: dict[str, tuple[ReplayItem, str | None]] = {}
        grouped: dict[ReadingRoom, list[str]] = defaultdict(list)
        for item in items:
            row = rows.get(item.graph_id)
            if row is None or row.source != item.source or row.kind != "item":
                unavailable[item.source] += 1
                continue
            if row.deleted_source:
                excluded[item.graph_id] = "outside_reading_scope"
                continue
            if row.revoked:
                excluded[item.graph_id] = "revoked"
                continue
            if row.exposure == "operator":
                excluded[item.graph_id] = "operator_exposure"
                continue
            origin = row.origin_room
            if origin is not None and origin not in keys:
                excluded[item.graph_id] = "outside_reading_scope"
                continue
            lane = keys[origin] if origin in direct else None
            if lane is None:
                reading = ReadingRoom("", "", expected_unit=operator.unit, whole_unit=True)
            else:
                platform, conversation = split_room(lane)
                if platform is None:
                    excluded[item.graph_id] = "outside_reading_scope"
                    continue
                reading = ReadingRoom(platform, conversation)
            grouped[reading].append(item.graph_id)
            pending[item.graph_id] = (
                ReplayItem(item.graph_id, item.source, item.event_time, origin, item.stimulus),
                lane,
            )
        for reading, ids in grouped.items():
            async with self._queries.audience_in(
                conn,
                operator.unit,
                reading,
                time,
                budget,
            ) as audience:
                visible = await audience.open_rows(tuple(ids), projection="structure")
            if not visible.whole:
                raise RetrievalUnavailableError(visible.cause or "replay_audience_bound")
            admitted = {row.graph_id for row in visible.values if row.state == "live"}
            for graph_id in ids:
                if graph_id not in admitted:
                    excluded[graph_id] = "outside_reading_scope"
                    del pending[graph_id]
        return tuple(pending.values())

    async def record(
        self,
        unit: str,
        pass_id: str,
        clock: datetime,
        inputs: dict[str, str],
    ) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.insert(GRAPH_REPLAY_RECEIPT).values(
                    unit=unit,
                    pass_id=pass_id,
                    clock=clock,
                    inputs=inputs,
                )
            )
            if inputs:
                ids = tuple(inputs)
                # The receipt trigger writes the indexed members on this transaction.
                ready = GRAPH_REPLAY_READY_INPUT.c
                await conn.execute(
                    sa.delete(GRAPH_REPLAY_READY_INPUT).where(
                        ready.unit == unit,
                        ready.graph_id.in_(ids),
                    )
                )
