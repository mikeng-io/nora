"""A person's stop and Nora's deliveries, settled against each other under one lock per unit.

A stop ends the intention and withdraws what is still to be sent for it; a delivery that was
reserved first goes out, and the stop changes nothing. One of the two is always first."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    INTENTION_STOP,
    NORA_ACT,
    NORA_ACT_OUTCOME,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, visible_to_reads
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.memory.adapters.delivery_arbitration import lock_deliveries
from nora.memory.adapters.ended_parents import held_children, held_intentions
from nora.memory.adapters.memory_intake import find_operation, held_operation, write_operation
from nora.memory.domain.conditions import OwnDelivery, decode_condition
from nora.memory.domain.operations import (
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationWrite,
    StopRefusal,
)
from nora.memory.domain.time_trigger import decode_time_trigger

_I = INTENTION.c


async def withdrawn(conn: AsyncConnection, unit: str, intention: str) -> bool:
    """Whether a delivery of `intention` may no longer be reserved: it was dropped, as a stop
    drops it, or what it serves ended. Takes the unit's delivery lock, which a stop holds."""
    await lock_deliveries(conn, unit)
    dropped = await conn.scalar(sa.select(sa.exists().where(
        _I.unit == unit, _I.id == intention, _I.state == "ended", _I.ending == "dropped",
    )))
    return bool(dropped) or (unit, intention) in await held_intentions(conn, unit)


async def _went_out(conn: AsyncConnection, row: Mapping[str, Any]) -> bool:
    """Whether a delivery of the just ended `row`, or of a step that served it, was first."""
    # A running pass's reserved send is on its way; and one delivery may have fulfilled it.
    act, outcome, claim = NORA_ACT.c, NORA_ACT_OUTCOME.c, GRAPH_STIMULUS_CLAIM.c
    steps = held_children(row["unit"])
    latest = sa.func.coalesce(sa.select(outcome.verdict).where(
        outcome.unit == act.unit, outcome.act_id == act.id,
    ).order_by(outcome.id.desc()).limit(1).scalar_subquery(), "uncertain")
    running = sa.exists().where(
        claim.unit == act.unit, claim.pass_id == act["pass"], claim.claimant == "proactive",
        claim.state == "claimed",
    )
    first = sa.and_(running, latest != "failed", sa.or_(
        act.authority_intention == row["id"],
        act.authority_intention.in_(
            sa.select(steps.c.child).where(steps.c.parent == row["id"])),
    ))
    if _one_delivery_ends(row):
        first = sa.or_(first, sa.and_(
            act.authority_intention == row["id"], act.fulfils.is_(True), latest == "done",
        ))
    return bool(await conn.scalar(sa.select(sa.exists().where(
        act.unit == row["unit"], act.act_kind == "delivery", first,
    ))))


def _one_delivery_ends(row: Mapping[str, Any]) -> bool:
    condition = decode_condition(row["done_when_form"], row["done_when"])
    schedule = decode_time_trigger(row["trigger"])
    return isinstance(condition, OwnDelivery) and (
        schedule is None or schedule.recurrence is None or schedule.stop_after_delivery)


class SqlThreadStops:
    """`ThreadStopping` in Postgres: the act, the ending and the record commit together."""

    def __init__(
        self, engine: AsyncEngine, registration: SqlItemRegistration, graph: SqlCognitiveGraph,
    ) -> None:
        self._engine = engine
        self._registration = registration
        self._graph = graph

    async def stop(
        self, record: MemoryOperationIn, *, intention: str, owed_to: str, at: datetime,
    ) -> MemoryOperationWrite | StopRefusal:
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            try:
                result = await self._stop_in(conn, record, intention, owed_to, at)
                if isinstance(result, str) or result.status != "written":
                    return result  # Whatever was written is rolled back below.
                try:
                    await trans.commit()
                except Exception as exc:
                    raise MemoryCommitUncertainError("stop commit unknown") from exc
                return result
            finally:
                if trans.is_active:
                    await trans.rollback()

    async def _stop_in(
        self, conn: AsyncConnection, record: MemoryOperationIn, intention: str, owed_to: str,
        at: datetime,
    ) -> MemoryOperationWrite | StopRefusal:
        unit = record.unit
        await lock_deliveries(conn, unit)
        existing = await find_operation(conn, record.actor, record.id)
        if existing is not None:
            return held_operation(existing, record.digest)
        row = (await conn.execute(sa.select(INTENTION).where(
            _I.unit == unit, _I.id == intention, _I.owed_to == owed_to,
            visible_to_reads(INTENTION),
        ).with_for_update(of=INTENTION))).mappings().one_or_none()
        if row is None or row["state"] not in ("open", "ended"):
            return MemoryOperationWrite("gone")
        if row["state"] == "ended":
            return "already_ended"
        await self._end(conn, row, record.actor, at)
        if await _went_out(conn, row):
            return "being_delivered"
        return await write_operation(conn, record)

    async def _end(
        self, conn: AsyncConnection, row: sa.RowMapping, author: str, at: datetime,
    ) -> None:
        planes = await self._registration.planes(
            conn, INTENTION_STOP, unit=row["unit"], occurred_at=at, identities=(author,),
            room=row["origin_room"], linked=True,
        )
        # The act says only that this intention was stopped, so it is shown where that is.
        planes.update(exposure=row["exposure"], lineage=row["lineage"])
        await conn.execute(sa.insert(INTENTION_STOP).values(
            **planes, author=author, intention_id=row["id"],
        ))
        await self._graph.end_intention_in(
            conn, row, "dropped", witness_id=planes["graph_id"], witness_at=at,
            witness_scope=planes, witness_source=INTENTION_STOP.name, writer="SqlThreadStops",
        )
