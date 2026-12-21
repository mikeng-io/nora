"""An ended parent takes its children with it to reconsideration (loop.md, «Following up»).

A child is held from delivery until a revision or drop written after a request
to reconsider it. A child triggered by its parent's own closing act, such as a
job's report, goes ahead whatever the outcome. Forgotten rows hold nothing.
"""

from collections.abc import Callable
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import RECONSIDER_CHILDREN, GraphStimulus
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_STIMULUS, INTENTION
from nora.infra.sql.graph_stimuli import SqlGraphStimuli


def _kept(table: sa.FromClause) -> sa.ColumnElement[bool]:
    return ~sa.func.nora_graph_revoked(table.c.unit, table.c.id)


def held_children(unit: str | None = None) -> sa.Subquery:
    """(unit, parent, child, room, owed_to): open children of an ended parent, not yet
    reconsidered."""
    serving, start = EDGE.alias("serving_edge"), INTENTION.alias("serving_child")
    # Only open children are walked: ended and replaced ones keep live edges forever.
    chain = sa.select(
        serving.c.unit, serving.c.src_id.label("child"), serving.c.dst_id.label("node"),
    ).join(start, sa.and_(start.c.unit == serving.c.unit, start.c.id == serving.c.src_id)).where(
        *((serving.c.unit == unit,) if unit is not None else ()),
        serving.c.type == "serves", serving.c.state == "live", _kept(serving),
        start.c.state == "open", start.c.exposure != "operator", _kept(start),
    ).cte("serves_chain", recursive=True)
    step = INTENTION.alias("serves_successor")
    chain = chain.union(sa.select(chain.c.unit, chain.c.child, step.c.id).join(
        step, sa.and_(step.c.unit == chain.c.unit, step.c.replaces == chain.c.node),
    ))
    parent, child = INTENTION.alias("ended_parent"), INTENTION.alias("held_child")
    asked = GRAPH_STIMULUS.alias("reconsider_request")
    trigger = child.c.trigger
    own_outcome = sa.and_(
        parent.c.done_when_form == "act_event",
        trigger["kind"].as_string() == "condition",
        trigger["form"].as_string() == "act_event",
        trigger["value"]["act_id"].as_string() == parent.c.done_when["act_id"].as_string(),
    )
    reconsidered = sa.exists(sa.select(1).where(
        asked.c.unit == parent.c.unit, asked.c.kind == "dependency",
        asked.c.graph_id == parent.c.id, asked.c.occurrence.startswith(RECONSIDER_CHILDREN),
        asked.c.eligible_at < child.c.asserted_at,
    ))
    return sa.select(
        chain.c.unit, parent.c.id.label("parent"), child.c.id.label("child"),
        child.c.origin_room.label("room"), child.c.owed_to,
    ).select_from(chain.join(
        parent, sa.and_(parent.c.unit == chain.c.unit, parent.c.id == chain.c.node),
    ).join(
        child, sa.and_(child.c.unit == chain.c.unit, child.c.id == chain.c.child),
    )).where(
        parent.c.state == "ended", _kept(parent),
        ~sa.func.coalesce(own_outcome, False), ~reconsidered,
    ).distinct().subquery("held_children")


async def held_intentions(
    conn: AsyncConnection, unit: str | None = None,
) -> frozenset[tuple[str, str]]:
    """(unit, intention) pairs no delivery may take up yet."""
    rows = held_children(unit)
    return frozenset((row.unit, row.child) for row in await conn.execute(
        sa.select(rows.c.unit, rows.c.child),
    ))


async def request_reconsideration(
    conn: AsyncConnection, clock: Callable[[], datetime], *, unit: str | None = None,
) -> None:
    """Ask once per held child, in the child's own room, to revise or drop it."""
    rows = held_children(unit)
    asked = GRAPH_STIMULUS.c
    occurrence = sa.literal(f"{RECONSIDER_CHILDREN}:") + rows.c.child
    pending = sa.select(
        rows.c.unit, rows.c.parent, rows.c.child, rows.c.room, rows.c.owed_to,
    ).where(~sa.exists(sa.select(1).where(
        asked.unit == rows.c.unit, asked.kind == "dependency", asked.graph_id == rows.c.parent,
        asked.occurrence == occurrence,
    ))).order_by(rows.c.unit, rows.c.parent, rows.c.child)
    for unit_id, parent, child, room, owed_to in await conn.execute(pending):
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit_id, "dependency", parent, clock(), "verify", room, owed_to,
            dependents=(child,), occurrence=f"{RECONSIDER_CHILDREN}:{child}",
        ))
