"""Read the indexed ready range and its receipt point-checks in one snapshot."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import REPLAY_ITEM_STIMULI, GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS
from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_READY_STATE,
    GRAPH_REPLAY_RECEIPT_INPUT,
    GRAPH_REPLAY_UNKNOWN_INPUT,
)
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.query_engine import ReadyGraphInput, ReplayReadyPage, UnknownReplayInputs


def ready_page_statement(
    unit: str,
    until: datetime,
    after: tuple[datetime, str] | None,
    limit: int,
    since: datetime | None = None,
) -> sa.Select:
    candidate, member = GRAPH_REPLAY_READY_INPUT.c, GRAPH_REPLAY_RECEIPT_INPUT.c
    page = sa.select(candidate.event_time, candidate.graph_id, candidate.source).where(
        candidate.unit == unit,
        candidate.event_time <= until,
    )
    if since is not None:
        page = page.where(candidate.event_time >= since)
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
    stimuli = GRAPH_STIMULUS.c
    recorded = sa.select(
        stimuli.kind, stimuli.room, stimuli.identity, stimuli.cues,
        stimuli.revision_id, stimuli.dependents, stimuli.occurrence,
        stimuli.platform, stimuli.event_kind,
    ).where(
        stimuli.unit == unit, stimuli.kind.in_(REPLAY_ITEM_STIMULI),
        stimuli.graph_id == seek.c.graph_id, stimuli.source == seek.c.source,
        stimuli.eligible_at == seek.c.event_time,
    ).correlate(seek).order_by(stimuli.kind, stimuli.occurrence).limit(1).lateral()
    return sa.select(
        seek.c.event_time, seek.c.graph_id, seek.c.source,
        sa.func.coalesce(membership.c.graph_id == seek.c.graph_id, False).label("covered"),
        *recorded.c,
    ).select_from(
        seek.outerjoin(membership, sa.true()).outerjoin(recorded, sa.true()),
    ).order_by(seek.c.event_time, seek.c.graph_id)


async def ready_page(
    conn: AsyncConnection,
    unit: str,
    until: datetime,
    after: tuple[datetime, str] | None,
    limit: int,
    since: datetime | None = None,
) -> ReplayReadyPage:
    result = await conn.execute(ready_page_statement(unit, until, after, limit, since))
    examined = result.all()
    admitted = tuple(
        ReadyGraphInput(
            row.event_time, row.graph_id, row.source,
            GraphStimulus(
                unit, row.kind, row.graph_id, row.event_time, row.source, row.room, row.identity,
                tuple(row.cues), row.revision_id, tuple(row.dependents), row.occurrence,
                row.platform, row.event_kind,
            ) if row.kind is not None else None,
        )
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


async def unavailable_inputs(
    conn: AsyncConnection, unit: str, until: datetime, since: datetime | None = None,
) -> tuple[UnknownReplayInputs, ...]:
    ready = GRAPH_REPLAY_READY_STATE.c
    if await conn.scalar(sa.select(ready.as_of).where(ready.unit == unit)) is None:
        raise GraphReadError("replay_ready_unavailable")
    unknown = GRAPH_REPLAY_UNKNOWN_INPUT.c
    window = unknown.event_time <= until
    if since is not None:
        window &= unknown.event_time >= since
    located = unknown.event_time.is_not(None)
    in_window = sa.func.coalesce(window, False)
    rows = await conn.execute(
        sa.select(
            unknown.source, unknown.origin_room, located.label("located"),
            in_window.label("in_window"), sa.func.count().label("inputs"),
        )
        .where(unknown.unit == unit)
        .group_by(unknown.source, unknown.origin_room, located, in_window)
        .order_by(unknown.source, unknown.origin_room),
    )
    return tuple(
        UnknownReplayInputs(row.source, row.origin_room, row.located, row.in_window, row.inputs)
        for row in rows
    )
