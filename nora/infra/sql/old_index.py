"""Words of a hidden or removed source leave the index of the memory before the graph too.

Nothing reads that index any more, but it holds the words until its tables are dropped, and this
module goes with them."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.schema import MEMORY_EDGE, MEMORY_NODE


async def drop_message_copy(conn: AsyncConnection, message_id: int) -> None:
    await _drop(conn, ("message",), "media", str(message_id))


async def drop_social_copy(conn: AsyncConnection, network: str, item_id: str) -> None:
    await _drop(conn, ("social", "social_location"), "social_media", f"{network}:{item_id}")


async def _drop(conn: AsyncConnection, kinds: tuple[str, ...], carried: str, key: str) -> None:
    """The source's own nodes, and those of the media it carries."""
    # A release that drops the tables migrates while the processes of this one still serve.
    if await conn.scalar(sa.select(sa.func.to_regclass("memory_node"))) is None:
        return
    node, edge = MEMORY_NODE.c, MEMORY_EDGE.c
    media = sa.select(edge.src_id).where(
        edge.rel == "attached_to", edge.dst_kind == kinds[0], edge.dst_id == key)
    await conn.execute(sa.delete(MEMORY_NODE).where(sa.or_(
        sa.and_(node.kind.in_(kinds), node.source_id == key),
        sa.and_(node.kind == carried, node.source_id.in_(media)),
    )))
