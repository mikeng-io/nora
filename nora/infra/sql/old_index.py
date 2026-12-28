"""Words of a hidden or removed source leave the index of the memory before the graph too.

Nothing reads that index any more, but it holds the words until its tables are dropped, and this
module goes with them. No fault here stops the hiding or the removal itself: the tables may be gone
already, since a deploy migrates while the processes it has not replaced yet still serve."""

import logging

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.schema import MEMORY_EDGE, MEMORY_NODE

log = logging.getLogger("nora.infra.sql.old_index")


async def drop_message_copy(conn: AsyncConnection, message_id: int) -> None:
    await _drop(conn, ("message",), "media", str(message_id))


async def drop_social_copy(conn: AsyncConnection, network: str, item_id: str) -> None:
    await _drop(conn, ("social", "social_location"), "social_media", f"{network}:{item_id}")


async def _drop(conn: AsyncConnection, kinds: tuple[str, ...], carried: str, key: str) -> None:
    """The source's own nodes, and those of the media it carries."""
    node, edge = MEMORY_NODE.c, MEMORY_EDGE.c
    media = sa.select(edge.src_id).where(
        edge.rel == "attached_to", edge.dst_kind == kinds[0], edge.dst_id == key)
    try:
        async with conn.begin_nested():
            # Two statements: joined by an OR, PostgreSQL reads the media of every source there is.
            for kind, ids in ((node.kind.in_(kinds), [key]), (node.kind == carried, media)):
                await conn.execute(sa.delete(MEMORY_NODE).where(kind, node.source_id.in_(ids)))
    except Exception as exc:  # noqa: BLE001 -- the hiding goes on whatever fails here
        log.warning("the old index keeps the words of a source that was taken away: %s",
                    type(exc).__name__)
