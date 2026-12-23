"""What the gallery is told with the write that causes it. A notice names a unit and nobody, and
only a unit that shows one of the pictures the write is about."""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.changes import Change
from nora.infra.sql.changes import publish
from nora.infra.sql.held_media import shown_media
from nora.infra.sql.schema import SOCIAL_ITEM

_MEDIA = sa.func.string_to_array(SOCIAL_ITEM.c.media_ref, ",")


def text_array(values: Collection[str]) -> sa.ColumnElement[Any]:
    """The values as one parameter, so that no number of them is too many for a statement."""
    return sa.cast(list(values), pg.ARRAY(sa.Text))


def holds_any(digests: Any) -> sa.ColumnElement[bool]:
    """Whether a post holds one of `digests`, a text array."""
    return _MEDIA.op("&&")(digests)


async def tell_media(
    conn: AsyncConnection, change: Callable[[str], Change], *which: sa.ColumnElement[bool],
) -> None:
    """Publish `change` on the writer's transaction, once for each unit that shows a post `which`
    selects as the transaction sees it now: before a write that hides, after one that shows."""
    # ponytail: a poster who turned social reading off is not asked about here, because a writer
    # waits for no other service; at worst a unit reads again and finds nothing new.
    shown = shown_media((), *which)
    for unit in sorted(await conn.scalars(sa.select(shown.c.unit).distinct())):
        await publish(conn, change(unit))
