"""A hidden or removed source leaves the index of the memory before the graph too.

Nothing reads that index any more, but until its tables are dropped it holds the words and who said
them where; this module goes with them. No fault here stops the hiding or the removal itself: a
deploy may have dropped the tables while the processes it has not replaced yet still serve."""

import logging

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.memory_index import HUB_KINDS
from nora.infra.sql.schema import MEMORY_EDGE, MEMORY_NODE

log = logging.getLogger("nora.infra.sql.old_index")

_NODE = sa.tuple_(MEMORY_NODE.c.kind, MEMORY_NODE.c.source_id)


async def drop_message_copy(conn: AsyncConnection, message_id: int) -> None:
    await _drop(conn, ("message",), "media", str(message_id))


async def drop_social_copy(conn: AsyncConnection, network: str, item_id: str) -> None:
    await _drop(conn, ("social", "social_location"), "social_media", f"{network}:{item_id}")


async def _drop(conn: AsyncConnection, kinds: tuple[str, ...], carried: str, key: str) -> None:
    """The source and the media it carries, then each person, room or place nothing names now."""
    edge = MEMORY_EDGE.c
    try:
        async with conn.begin_nested():
            media = await conn.scalars(sa.select(edge.src_id).where(
                edge.rel == "attached_to", edge.dst_kind == kinds[0], edge.dst_id == key))
            sources = [*((kind, key) for kind in kinds), *((carried, held) for held in media)]
            await conn.execute(sa.delete(MEMORY_NODE).where(_NODE.in_(sources)))
            while sources:
                named = await conn.execute(sa.delete(MEMORY_EDGE).where(
                    sa.tuple_(edge.src_kind, edge.src_id).in_(sources),
                ).returning(edge.dst_kind, edge.dst_id))
                sources = await _drop_unnamed(conn, sorted({(k, i) for k, i in named}))
    except Exception as exc:  # noqa: BLE001 -- the hiding goes on whatever fails here
        log.warning("the old index keeps the words of a source that was taken away: %s",
                    type(exc).__name__)


async def _drop_unnamed(
    conn: AsyncConnection, ends: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Drop those of `ends` that no edge reaches; one that another removal holds is left to it."""
    node, edge = MEMORY_NODE.c, MEMORY_EDGE.c
    named = sa.exists().where(edge.dst_kind == node.kind, edge.dst_id == node.source_id)
    unnamed = sa.select(node.id).where(
        _NODE.in_(ends), node.kind.in_(HUB_KINDS), ~named,
    ).with_for_update(skip_locked=True)
    gone = await conn.execute(sa.delete(MEMORY_NODE).where(node.id.in_(unnamed))
                              .returning(node.kind, node.source_id))
    return [(kind, key) for kind, key in gone]
