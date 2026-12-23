"""An ended parent takes its children with it to reconsideration (loop.md, «Following up»).

A child is held from delivery until a revision or drop written after a request
to reconsider it. When a person stopped the parent, so is every step below it.
A child triggered by its parent's own closing act, such as a job's report, goes
ahead whatever the outcome. Forgotten rows hold nothing.
"""

from collections.abc import Callable
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import RECONSIDER_CHILDREN, GraphStimulus
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_STIMULUS,
    INTENTION,
    INTENTION_STOP,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli


def _kept(table: sa.FromClause) -> sa.ColumnElement[bool]:
    return ~sa.func.nora_graph_revoked(table.c.unit, table.c.id)


def _reports(child: sa.FromClause, parent: sa.FromClause) -> sa.ColumnElement[bool]:
    """Whether `child` waits for the outcome of the act `parent` waited for, as a job's report."""
    trigger = child.c.trigger
    return sa.func.coalesce(sa.and_(
        parent.c.done_when_form == "act_event",
        trigger["kind"].as_string() == "condition",
        trigger["form"].as_string() == "act_event",
        trigger["value"]["act_id"].as_string() == parent.c.done_when["act_id"].as_string(),
    ), False)


def _reconsidered(
    parent: sa.ColumnElement[str], child: sa.FromClause,
) -> sa.ColumnElement[bool]:
    asked = GRAPH_STIMULUS.alias("reconsider_request")
    return sa.exists(sa.select(1).where(
        asked.c.unit == child.c.unit, asked.c.kind == "dependency",
        asked.c.graph_id == parent, asked.c.occurrence.startswith(RECONSIDER_CHILDREN),
        asked.c.eligible_at < child.c.asserted_at,
    ))


def stop_of(intention: sa.FromClause) -> sa.ScalarSelect[str]:
    """The graph id of the person's stop that ended `intention`, or NULL."""
    stop = INTENTION_STOP.alias("ending_stop")
    return sa.select(stop.c.graph_id).where(
        stop.c.unit == intention.c.unit, stop.c.intention_id == intention.c.id,
    ).scalar_subquery()


def _served(unit: str | None) -> sa.CTE:
    """(unit, child, node): what each open child serves, followed through its revisions."""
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
    return chain.union(sa.select(chain.c.unit, chain.c.child, step.c.id).join(
        step, sa.and_(step.c.unit == chain.c.unit, step.c.replaces == chain.c.node),
    ))


def stopped_steps(unit: str | None = None, *, served: sa.CTE | None = None) -> sa.Subquery:
    """(unit, parent, child): the open steps, at any depth, of a parent a person stopped. One
    revised after its reconsideration was asked for goes on, and so does what serves it."""
    chain = _served(unit) if served is None else served
    parent, child = INTENTION.alias("stopped_parent"), INTENTION.alias("stopped_child")
    held = sa.select(chain.c.unit, parent.c.id.label("parent"), child.c.id.label("child")).join(
        parent, sa.and_(parent.c.unit == chain.c.unit, parent.c.id == chain.c.node),
    ).join(child, sa.and_(child.c.unit == chain.c.unit, child.c.id == chain.c.child)).where(
        parent.c.state == "ended", stop_of(parent).is_not(None), _kept(parent),
        ~_reports(child, parent), ~_reconsidered(parent.c.id, child),
    ).cte("stopped_steps", recursive=True)
    above, below = INTENTION.alias("held_step"), INTENTION.alias("lower_step")
    held = held.union(sa.select(held.c.unit, held.c.parent, below.c.id).join(
        above, sa.and_(above.c.unit == held.c.unit, above.c.id == held.c.child),
    ).join(chain, sa.and_(chain.c.unit == above.c.unit, chain.c.node == above.c.id)).join(
        below, sa.and_(below.c.unit == chain.c.unit, below.c.id == chain.c.child),
    ).where(~_reports(below, above), ~_reconsidered(held.c.parent, below)))
    return sa.select(held.c.unit, held.c.parent, held.c.child).subquery("steps_of_stopped")


def on_hold(intention: sa.FromClause, unit: str | None = None) -> sa.ColumnElement[bool]:
    """Whether `intention` is an open step of a parent a person stopped, not yet reconsidered."""
    steps = stopped_steps(unit)
    return sa.exists().where(
        steps.c.unit == intention.c.unit, steps.c.child == intention.c.id)


def held_children(unit: str | None = None) -> sa.Subquery:
    """(unit, parent, child, room, owed_to, stop): open children of an ended parent, not yet
    reconsidered; of one a person stopped, at any depth and with that stop."""
    chain = _served(unit)
    deeper = stopped_steps(unit, served=chain)
    parent, child = INTENTION.alias("ended_parent"), INTENTION.alias("held_child")
    direct = sa.select(chain.c.unit, parent.c.id.label("parent"), child.c.id.label("child")).join(
        parent, sa.and_(parent.c.unit == chain.c.unit, parent.c.id == chain.c.node),
    ).join(child, sa.and_(child.c.unit == chain.c.unit, child.c.id == chain.c.child)).where(
        parent.c.state == "ended", _kept(parent),
        ~_reports(child, parent), ~_reconsidered(parent.c.id, child),
    )
    pairs = direct.union(sa.select(deeper)).subquery("held_pairs")
    head, row = INTENTION.alias("held_parent"), INTENTION.alias("held_row")
    return sa.select(
        pairs.c.unit, pairs.c.parent, pairs.c.child, row.c.origin_room.label("room"),
        row.c.owed_to, stop_of(head).label("stop"),
    ).join(head, sa.and_(head.c.unit == pairs.c.unit, head.c.id == pairs.c.parent)).join(
        row, sa.and_(row.c.unit == pairs.c.unit, row.c.id == pairs.c.child),
    ).subquery("held_children")


async def stopped_by_person(conn: AsyncConnection, unit: str, intention: str) -> bool:
    """Whether a person's stop reaches `intention` as it stands now, whichever revision of it is
    named: the stop ended it, or ended what it serves and nobody has reconsidered it since."""
    i = INTENTION.c
    heads = sa.select(i.id).where(i.unit == unit, i.id == intention).cte(
        "stopped_revisions", recursive=True)
    heads = heads.union(sa.select(i.id).where(i.unit == unit).join(
        heads, i.replaces == heads.c.id))
    steps, ended = stopped_steps(unit), INTENTION.alias("stopped_revision")
    return bool(await conn.scalar(sa.select(sa.or_(
        sa.exists().where(ended.c.unit == unit, ended.c.id.in_(sa.select(heads.c.id)),
                          ended.c.state == "ended", stop_of(ended).is_not(None)),
        sa.exists().where(steps.c.child.in_(sa.select(heads.c.id))),
    ))))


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
    """Ask once per held child, in the child's own room, to revise or drop it; a parent a person
    stopped is shown with that stop."""
    rows = held_children(unit)
    asked = GRAPH_STIMULUS.c
    occurrence = sa.literal(f"{RECONSIDER_CHILDREN}:") + rows.c.child
    pending = sa.select(
        rows.c.unit, rows.c.parent, rows.c.child, rows.c.room, rows.c.owed_to, rows.c.stop,
    ).where(~sa.exists(sa.select(1).where(
        asked.unit == rows.c.unit, asked.kind == "dependency", asked.graph_id == rows.c.parent,
        asked.occurrence == occurrence,
    ))).order_by(rows.c.unit, rows.c.parent, rows.c.child)
    for unit_id, parent, child, room, owed_to, stop in await conn.execute(pending):
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit_id, "dependency", parent, clock(), "verify", room, owed_to,
            dependents=(child,) if stop is None else (child, stop),
            occurrence=f"{RECONSIDER_CHILDREN}:{child}",
        ))
