"""Postgres storage for per-unit Cognitive Graph stimuli."""

from dataclasses import asdict
from typing import cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import (
    REPLAY_INPUT_SOURCES,
    REPLAY_ITEM_STIMULI,
    GraphStimulus,
    StimulusKind,
)
from nora.domain.source_coverage import CoverageReference
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, REGISTRY
from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_RECEIPT_INPUT,
    GRAPH_REPLAY_UNKNOWN_INPUT,
)
from nora.infra.sql.work_nudges import nudge_after_commit


class SqlGraphStimuli:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def append(self, stimulus: GraphStimulus) -> None:
        async with self._engine.begin() as conn:
            await self.append_in(conn, stimulus)

    @staticmethod
    async def append_in(conn: AsyncConnection, stimulus: GraphStimulus) -> None:
        appended = await conn.execute(
            insert(GRAPH_STIMULUS).values(**asdict(stimulus))
            .on_conflict_do_nothing(),
        )
        if appended.rowcount:
            nudge_after_commit(
                conn, WorkKind.REMINDER if stimulus.kind == "intention_due"
                else WorkKind.REFLECTION, stimulus.unit, stimulus.eligible_at,
            )
        if stimulus.kind in REPLAY_ITEM_STIMULI:
            await _queue_replay_input(conn, stimulus)

    async def read(self, unit: str) -> tuple[GraphStimulus, ...]:
        table = GRAPH_STIMULUS
        stmt = sa.select(table).where(table.c.unit == unit).order_by(
            table.c.eligible_at, table.c.kind, table.c.graph_id, table.c.occurrence,
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().all()
        return tuple(
            GraphStimulus(
                row["unit"], cast(StimulusKind, row["kind"]), row["graph_id"],
                row["eligible_at"], row["source"], row["room"], row["identity"],
                tuple(row["cues"]), row["revision_id"], tuple(row["dependents"]), row["occurrence"],
                row["platform"], row["event_kind"],
                None if row["coverage"] is None else CoverageReference.from_json(row["coverage"]),
            )
            for row in rows
        )


async def _queue_replay_input(conn: AsyncConnection, stimulus: GraphStimulus) -> None:
    registry, receipts = REGISTRY.c, GRAPH_REPLAY_RECEIPT_INPUT.c
    registered = sa.exists(sa.select(1).where(
        registry.unit == stimulus.unit,
        registry.id == stimulus.graph_id,
        registry.kind == "item",
        registry.state == "live",
        registry.table_name == stimulus.source,
    ))
    receipted = sa.exists(sa.select(1).where(
        receipts.unit == stimulus.unit, receipts.graph_id == stimulus.graph_id,
    ))
    candidate = sa.select(
        sa.literal(stimulus.unit), sa.literal(stimulus.graph_id),
        sa.literal(stimulus.eligible_at, type_=sa.DateTime(timezone=True)),
        sa.literal(stimulus.source),
    ).where(registered, ~receipted)
    columns = ("unit", "graph_id", "event_time", "source")
    if stimulus.source in REPLAY_INPUT_SOURCES:
        await conn.execute(insert(GRAPH_REPLAY_READY_INPUT).from_select(
            columns, candidate,
        ).on_conflict_do_nothing())
        return
    # A source with no replay role stimulates live but is never a replay input.
    unknown = GRAPH_REPLAY_UNKNOWN_INPUT.c
    await conn.execute(insert(GRAPH_REPLAY_UNKNOWN_INPUT).from_select(
        columns, candidate,
    ).on_conflict_do_nothing())
    await conn.execute(sa.update(GRAPH_REPLAY_UNKNOWN_INPUT).where(
        unknown.unit == stimulus.unit, unknown.graph_id == stimulus.graph_id,
    ).values(origin_room=stimulus.room))


#: History queues an item no live stimulus announced through the same statement.
queue_replay_input = _queue_replay_input
