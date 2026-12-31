"""Which earlier versions rest on something that no longer stands as it was said.

An earlier version may repeat words that somebody took back since, so it is told only while
everything it came from stands. That is followed to its end, through the versions before it too,
for a revision may keep a sentence and cite only what was new.
"""

from __future__ import annotations

import functools
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    DISPUTE,
    EDGE,
    INTENTION,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES
from nora.memory.adapters.query_engine_told import _stands

#: How many rows one question follows. Where there are more, none of its versions is told.
MOST = 20_000
#: The lines from a row to what it came from. A talk keeps the line to a message that was taken out
#: of it, so a line counts in whatever state it is.
_CAME_BY = ("cites", "draws_on", "rests_on", "serves")
_UNIT = sa.bindparam("unit", type_=sa.Text)
_VERSIONS = sa.bindparam("versions", type_=pg.ARRAY(sa.Text))


def _under(came: sa.CTE) -> sa.FromClause:
    """What one row came from: what it cites, the version before it, and a picture's message."""
    e, m = EDGE.c, MESSAGES.c
    said = [sa.select(m.graph_id).join(part, part.c.message_id == m.id).where(
        part.c.unit == _UNIT, part.c.graph_id == came.c.id, m.graph_id.is_not(None),
    ) for part in (MEDIA_ITEM, MESSAGE_EDIT)]
    were = [sa.select(kind.c.replaces).where(
        kind.c.unit == _UNIT, kind.c.id == came.c.id, kind.c.replaces.is_not(None),
    ) for kind in (CLAIM, INTENTION)]
    cited = sa.select(e.dst_id.label("id")).where(
        e.unit == _UNIT, e.src_id == came.c.id, e.type.in_(_CAME_BY))
    return sa.union_all(*(one.correlate(came) for one in (cited, *were, *said))).lateral("under")


def _changed(key: sa.ColumnElement[str]) -> sa.ColumnElement[bool]:
    """Whether a row was taken back, forgotten or disputed, or edited by who said it."""
    m, r = MESSAGES.c, REGISTRY.c
    # Nora's own message is edited while she writes it.
    edited = sa.exists().where(MESSAGE_EDIT.c.message_id == m.id)
    return sa.or_(
        sa.exists().where(r.unit == _UNIT, r.id == key, r.kind == "item", r.state != "live"),
        sa.exists().where(DISPUTE.c.unit == _UNIT, DISPUTE.c.claim_id == key),
        sa.exists().where(m.unit == _UNIT, m.graph_id == key, sa.or_(
            sa.not_(_stands(m.id)), sa.and_(m.is_nora == 0, edited))),
        sa.func.nora_graph_revoked(_UNIT, key),
    )


@functools.cache
def _taken_back() -> sa.Select[Any]:
    asked = sa.select(sa.func.unnest(_VERSIONS).label("version")).subquery("asked")
    came = sa.select(asked.c.version, asked.c.version.label("id")).cte("came", recursive=True)
    under = _under(came)
    came = came.union(sa.select(came.c.version, under.c.id).join_from(came, under, sa.true()))
    # The limit ends the walk itself, for nothing here asks for all of it first.
    walked = sa.select(came.c.version, came.c.id).limit(MOST + 1).subquery("walked")
    return sa.select(
        walked.c.version, sa.func.bool_or(_changed(walked.c.id)), sa.func.count(),
    ).group_by(walked.c.version)


async def taken_back_ids(
    conn: AsyncConnection, unit: str, versions: tuple[str, ...],
) -> tuple[str, ...]:
    """Those of `versions` that may not be told, for something they came from changed since."""
    if not versions:
        return ()
    found = (await conn.execute(
        _taken_back(), {_UNIT.key: unit, _VERSIONS.key: list(versions)})).all()
    if sum(many for *_, many in found) > MOST:
        return versions
    return tuple(version for version, changed, _ in found if changed)
