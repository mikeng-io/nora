"""What the gallery publishes with the write that causes it: that a name may be shown no more, and
that small copies were made. Each names nobody, and only a unit that shows the picture."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.changes import copies_made, names_lost
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.media.adapters.held_items import held_media

_I = SOCIAL_ITEM.c


async def _units(conn: AsyncConnection, m: sa.Subquery, *which: Any) -> list[str]:
    # ponytail: a poster who turned social reading off is not asked about here; at worst a unit is
    # told to read again and finds nothing new.
    return sorted(await conn.scalars(sa.select(m.c.unit).distinct().where(*which)))


async def tell_names_lost(conn: AsyncConnection, items: Collection[tuple[str, str]]) -> None:
    """Publish on the writer's transaction, once for each unit whose pictures showed one of the
    names that `items` (unit, graph id) are losing."""
    if not items:
        return
    m = held_media((), sa.tuple_(_I.unit, _I.graph_id).in_(sorted(items)))
    for unit in await _units(conn, m):
        await publish(conn, names_lost(unit))


async def tell_copies_made(conn: AsyncConnection, originals: Collection[str]) -> None:
    """Publish on the writer's transaction, once for each unit that holds any of `originals`."""
    if not originals:
        return
    ours = sorted(originals)
    m = held_media((), sa.func.string_to_array(_I.media_ref, ",").op("&&")(
        sa.cast(ours, pg.ARRAY(sa.Text))))
    for unit in await _units(conn, m, m.c.sha256.in_(ours)):
        await publish(conn, copies_made(unit))
