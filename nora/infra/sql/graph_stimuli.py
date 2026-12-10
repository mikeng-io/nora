"""Postgres storage for per-unit Cognitive Graph stimuli."""

from dataclasses import asdict
from typing import cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import REPLAY_ITEM_STIMULI, GraphStimulus, StimulusKind
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, REGISTRY
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT, GRAPH_REPLAY_RECEIPT_INPUT


class SqlGraphStimuli:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def append(self, stimulus: GraphStimulus) -> None:
        async with self._engine.begin() as conn:
            await self.append_in(conn, stimulus)

    @staticmethod
    async def append_in(conn: AsyncConnection, stimulus: GraphStimulus) -> None:
        await conn.execute(
            insert(GRAPH_STIMULUS).values(**asdict(stimulus))
            .on_conflict_do_nothing(constraint="pk_graph_stimulus"),
        )
        if stimulus.kind in REPLAY_ITEM_STIMULI and stimulus.source != "source_health":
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
    await conn.execute(insert(GRAPH_REPLAY_READY_INPUT).from_select(
        ("unit", "graph_id", "event_time", "source"), candidate,
    ).on_conflict_do_nothing())


#: History queues an item no live stimulus announced through the same statement.
queue_replay_input = _queue_replay_input
