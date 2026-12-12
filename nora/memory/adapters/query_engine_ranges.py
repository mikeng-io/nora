"""Candidate paths keyed by a reached row, an identity or a room."""

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM_SUPPORT,
    EDGE,
    GRAPH_STIMULUS,
    INTENTION,
    INTENTION_VERDICT,
    LESSON_TALLY,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.domain.registration import ITEM_SOURCES


def _about_items(
    unit: str,
    subject_ids: tuple[str, ...],
    identities: tuple[str, ...],
    since: datetime,
    until: datetime,
    cap: int,
) -> sa.Select[Any] | sa.CompoundSelect[Any]:
    edge = EDGE.c
    direct = (
        sa.select(edge.src_id.label("graph_id"))
        .where(
            edge.unit == unit,
            edge.dst_id.in_(subject_ids),
            edge.type == "about",
            edge.state == "live",
            sa.func.coalesce(edge.occurred_at, edge.asserted_at) <= until,
        )
        .order_by(edge.asserted_at.desc(), edge.id)
        .limit(cap + 1)
    )
    message = MESSAGES.c
    typed = (
        sa.select(message.graph_id)
        .where(
            message.unit == unit,
            message.graph_id.is_not(None),
            message.identities.overlap(identities),
            message.asserted_at > since,
            message.asserted_at <= until,
        )
        .order_by(message.asserted_at.desc(), message.graph_id)
        .limit(cap + 1)
    )
    return direct.union(typed) if identities else direct


async def about_items(
    conn: AsyncConnection,
    unit: str,
    targets: tuple[tuple[str, tuple[str, ...], tuple[str, ...], datetime], ...],
    until: datetime,
    cap: int,
) -> tuple[tuple[str, str], ...]:
    paths = []
    for root, subjects, identities, since in targets:
        candidates = _about_items(unit, subjects, identities, since, until, cap).subquery()
        paths.append(sa.select(sa.literal(root).label("root"), candidates.c.graph_id))
    if not paths:
        return ()
    batch = (paths[0] if len(paths) == 1 else sa.union_all(*paths)).limit(cap + 1)
    return tuple((root, key) for root, key in await conn.execute(batch))


async def enrichment_keys(
    conn: AsyncConnection,
    unit: str,
    claim_ids: tuple[str, ...],
) -> tuple[str, ...]:
    if not claim_ids:
        return ()
    support, tally = CLAIM_SUPPORT.c, LESSON_TALLY.c
    keys = (
        sa.select(support.graph_id)
        .where(
            support.unit == unit,
            support.claim_id.in_(claim_ids),
            support.graph_id.is_not(None),
        )
        .union_all(
            sa.select(tally.graph_id).where(
                tally.unit == unit,
                tally.claim_id.in_(claim_ids),
                tally.graph_id.is_not(None),
            )
        )
    )
    return tuple(await conn.scalars(keys))


async def occurrence_counts(
    conn: AsyncConnection,
    unit: str,
    intentions: tuple[str, ...],
    ceiling: datetime | None,
) -> tuple[dict[str, int], bool]:
    """Published occurrences per intention, and whether the count is unavailable."""
    stimulus = GRAPH_STIMULUS.c
    statement = sa.select(stimulus.graph_id, sa.func.count()).where(
        stimulus.unit == unit,
        stimulus.graph_id.in_(intentions),
        stimulus.kind == "intention_due",
        visible_to_reads(GRAPH_STIMULUS),
    ).group_by(stimulus.graph_id)
    if ceiling is not None:
        statement = statement.where(stimulus.recorded_at <= ceiling)
    try:
        async with conn.begin_nested():
            return dict((await conn.execute(statement)).tuples().all()), False
    except sa.exc.SQLAlchemyError:
        # An unread count leaves the trigger undecided: the read reports it partial.
        return {}, True


async def room_item_ids(
    conn: AsyncConnection,
    unit: str,
    room_refs: tuple[str, ...],
    since: datetime,
    until: datetime,
    cap: int,
) -> tuple[str, ...]:
    queries = []
    for name in ITEM_SOURCES:
        if name == "source_health":
            continue  # The health collector writes unit context without a room.
        item = METADATA.tables[name].c
        at = sa.func.coalesce(item.occurred_at, item.asserted_at)
        queries.append(
            sa.select(item.graph_id)
            .where(
                item.unit == unit,
                item.origin_room.in_(room_refs),
                item.graph_id.is_not(None),
                at > since,
                at <= until,
            )
            .limit(cap + 1)
        )
    candidates = sa.union_all(*queries).limit(cap + 1).cte("room_item_candidates")
    return tuple(await conn.scalars(sa.select(candidates.c.graph_id)))


def standing_candidates(unit: str, rooms: tuple[str, ...], cap: int) -> sa.Select[Any]:
    c = INTENTION.c
    return sa.select(c.id).where(
        c.unit == unit, c.state == "open",
        (c.origin_room.is_(None) | c.origin_room.in_(rooms)),
    ).order_by(c.id).limit(cap)


async def settled_candidates(
    conn: AsyncConnection, unit: str, rooms: tuple[str, ...], at: datetime, cap: int,
    *, after: tuple[str, datetime] | None,
) -> tuple[tuple[str, datetime], ...]:
    c = INTENTION.c
    statement = sa.select(c.id, c.ended_at).where(
        c.unit == unit, c.state == "ended", c.ended_at <= at,
        c.origin_room.is_(None) | c.origin_room.in_(rooms),
    )
    if after is not None:
        key, ended_at = after
        statement = statement.where(
            (c.ended_at < ended_at) | ((c.ended_at == ended_at) & (c.id > key)),
        )
    return tuple(
        (key, ended_at) for key, ended_at in await conn.execute(
            statement.order_by(c.ended_at.desc(), c.id).limit(cap),
        )
    )


async def preceding_verdict_ids(
    conn: AsyncConnection, unit: str, claimed: tuple[str, ...], cap: int,
) -> tuple[str, ...]:
    if not claimed:
        return ()
    seed = INTENTION_VERDICT.c
    candidate = INTENTION_VERDICT.alias("preceding_verdict").c
    previous = sa.select(candidate.graph_id).where(
        candidate.unit == unit,
        candidate.ended_at < seed.ended_at,
        *(candidate[key].is_not_distinct_from(seed[key])
          for key in ("form", "owed_to", "condition_form")),
    ).order_by(candidate.ended_at.desc(), candidate.graph_id).limit(10).correlate(
        INTENTION_VERDICT,
    ).lateral()
    statement = sa.select(previous.c.graph_id).select_from(
        INTENTION_VERDICT.join(previous, sa.true()),
    ).where(seed.unit == unit, seed.graph_id.in_(claimed)).limit(cap)
    return tuple(await conn.scalars(statement))
