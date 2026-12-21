"""An ended parent takes its children with it to reconsideration (loop.md, «Following up»).

A child is held from delivery until a revision or drop written after the
request to reconsider it. A child triggered by its parent's own closing act,
such as a job's report, goes ahead whatever the outcome.
"""

from collections.abc import Callable
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import RECONSIDER_CHILDREN as RECONSIDER
from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_STIMULUS, INTENTION
from nora.infra.sql.graph_stimuli import SqlGraphStimuli


def held_children(unit: str | None = None) -> sa.Subquery:
    """(unit, parent, child): open children of an ended parent, not yet reconsidered."""
    edge, step = EDGE.c, INTENTION.alias("serves_successor")
    chain = sa.select(
        edge.unit, edge.src_id.label("child"), edge.dst_id.label("node"),
    ).where(
        *((edge.unit == unit,) if unit is not None else ()),
        edge.type == "serves", edge.state == "live",
    ).cte("serves_chain", recursive=True)
    chain = chain.union(sa.select(chain.c.unit, chain.c.child, step.c.id).join(
        step, sa.and_(step.c.unit == chain.c.unit, step.c.replaces == chain.c.node),
    ))
    parent, child, asked = (INTENTION.alias("ended_parent"), INTENTION.alias("held_child"),
                            GRAPH_STIMULUS.alias("reconsider_request"))
    trigger = child.c.trigger
    own_outcome = sa.and_(
        trigger["kind"].as_string() == "condition",
        trigger["form"].as_string() == "act_event",
        trigger["value"]["act_id"].as_string() == parent.c.done_when["act_id"].as_string(),
    )
    reconsidered = sa.exists(sa.select(1).where(
        asked.c.unit == parent.c.unit, asked.c.kind == "dependency",
        asked.c.graph_id == parent.c.id, asked.c.occurrence == RECONSIDER,
        asked.c.eligible_at < child.c.asserted_at,
    ))
    return sa.select(
        chain.c.unit, parent.c.id.label("parent"), child.c.id.label("child"),
    ).select_from(chain.join(
        parent, sa.and_(parent.c.unit == chain.c.unit, parent.c.id == chain.c.node),
    ).join(
        child, sa.and_(child.c.unit == chain.c.unit, child.c.id == chain.c.child),
    )).where(
        parent.c.state == "ended", child.c.state == "open",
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
    """Raise one reconsideration request per ended parent, naming its held children."""
    rows = held_children(unit)
    asked = GRAPH_STIMULUS.c
    pending = sa.select(
        rows.c.unit, rows.c.parent, sa.func.array_agg(sa.distinct(rows.c.child)),
        INTENTION.c.origin_room, INTENTION.c.owed_to,
    ).join(
        INTENTION, sa.and_(INTENTION.c.unit == rows.c.unit, INTENTION.c.id == rows.c.parent),
    ).where(~sa.exists(sa.select(1).where(
        asked.unit == rows.c.unit, asked.kind == "dependency", asked.graph_id == rows.c.parent,
        asked.occurrence == RECONSIDER,
    ))).group_by(
        rows.c.unit, rows.c.parent, INTENTION.c.origin_room, INTENTION.c.owed_to,
    ).order_by(rows.c.unit, rows.c.parent)
    for unit_id, parent, children, room, owed_to in await conn.execute(pending):
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit_id, "dependency", parent, clock(), "verify", room, owed_to,
            dependents=tuple(sorted(children)), occurrence=RECONSIDER,
        ))
