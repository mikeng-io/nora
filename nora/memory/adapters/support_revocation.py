"""Find the claims whose support a revocation changes, and judge derived evidence revoked."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.graph_revocations import visible_media, visible_message_parent
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.domain.registration import (
    AGGREGATE_SUPPORT_SOURCES,
    DERIVED_SUPPORT_SOURCES,
    TOUCH_SUPPORT_SOURCES,
)


async def claims_citing_revoked(
    conn: AsyncConnection, unit: str, targets: Sequence[str],
) -> list[str]:
    """Return the ids of live claims citing a revoked target or revoked derived evidence."""
    edge = EDGE.c
    # One array parameter each, so a large forget stays under the driver's parameter limit.
    ids = sa.literal(list(targets), pg.ARRAY(sa.Text))
    affected: list[sa.ColumnElement[bool]] = [edge.dst_id == sa.any_(ids), edge.id == sa.any_(ids)]
    for source in DERIVED_SUPPORT_SOURCES:
        c = METADATA.tables[source].c
        affected.append(sa.exists(sa.select(c.graph_id).where(
            c.unit == unit, c.graph_id == edge.dst_id,
            sa.or_(c.state != "live", derived_revoked(source)),
        )))
    claim = CLAIM.c
    return list(await conn.scalars(sa.select(edge.src_id).join(
        CLAIM, (claim.unit == edge.unit) & (claim.id == edge.src_id),
    ).distinct().where(
        edge.unit == unit, edge.type == "cites", edge.state == "live", sa.or_(*affected),
        claim.state.in_(("live", "awaiting_weighing")),
    ).order_by(edge.src_id)))


def derived_revoked(source: str) -> sa.ColumnElement[bool]:
    """Whether a derived support row's own source was revoked."""
    table = METADATA.tables[source]
    c = table.c
    if source == "graph_exchange":
        return sa.func.nora_exchange_revoked(c.unit, sa.func.to_jsonb(c.members))
    if source in AGGREGATE_SUPPORT_SOURCES:
        return aggregate_unavailable(table)
    parent = sa.exists().where(
        MESSAGES.c.id == c.message_id, MESSAGES.c.unit == c.unit, visible_message_parent(),
    )
    if source in TOUCH_SUPPORT_SOURCES:
        return ~parent
    return ~visible_media(c.sha256, unit=c.unit) | ~parent
