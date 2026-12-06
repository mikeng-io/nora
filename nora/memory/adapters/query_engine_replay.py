"""Read the indexed ready range and its receipt point-checks in one snapshot."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_READY_STATE,
    GRAPH_REPLAY_RECEIPT_INPUT,
)
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.query_engine import ReadyGraphInput, ReplayReadyPage


def ready_page_statement(
    unit: str,
    until: datetime,
    after: tuple[datetime, str] | None,
    limit: int,
) -> sa.Select:
    candidate, member = GRAPH_REPLAY_READY_INPUT.c, GRAPH_REPLAY_RECEIPT_INPUT.c
    page = sa.select(candidate.event_time, candidate.graph_id, candidate.source).where(
        candidate.unit == unit,
        candidate.event_time <= until,
    )
    if after is not None:
        page = page.where(sa.tuple_(candidate.event_time, candidate.graph_id) > after)
    seek = page.order_by(candidate.event_time, candidate.graph_id).limit(limit + 1).subquery()
    membership = (
        sa.select(member.graph_id)
        .where(
            member.unit == unit,
            member.graph_id >= seek.c.graph_id,
        )
        .correlate(seek)
        .order_by(member.graph_id, member.pass_id)
        .limit(1)
        .lateral()
    )
    return sa.select(
        seek.c.event_time, seek.c.graph_id, seek.c.source,
        sa.func.coalesce(membership.c.graph_id == seek.c.graph_id, False).label("covered"),
    ).outerjoin(membership, sa.true()).order_by(seek.c.event_time, seek.c.graph_id)


async def ready_page(
    conn: AsyncConnection,
    unit: str,
    until: datetime,
    after: tuple[datetime, str] | None,
    limit: int,
) -> ReplayReadyPage:
    result = await conn.execute(ready_page_statement(unit, until, after, limit))
    examined = result.all()
    admitted = tuple(
        ReadyGraphInput(row.event_time, row.graph_id, row.source)
        for row in examined[:limit]
        if not row.covered
    )
    next_cursor = (
        (examined[limit - 1].event_time, examined[limit - 1].graph_id)
        if len(examined) > limit
        else None
    )
    stale = tuple(row.source for row in examined[:limit] if row.covered)
    return ReplayReadyPage(admitted, next_cursor, stale)


async def unavailable_inputs(conn: AsyncConnection, unit: str) -> dict[str, int]:
    ready = GRAPH_REPLAY_READY_STATE.c
    state = await conn.scalar(sa.select(ready.unavailable_inputs).where(ready.unit == unit))
    if not isinstance(state, dict):
        raise GraphReadError("replay_ready_unavailable")
    if any(
        not isinstance(key, str) or type(count) is not int or count < 0
        for key, count in state.items()
    ):
        raise GraphReadError("replay_ready_incomplete")
    return {key: count for key, count in state.items() if count}
