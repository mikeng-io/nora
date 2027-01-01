"""Which earlier versions may still be told, for all they came from is known and still stands.

An earlier version may repeat words that somebody took back since. What it came from is followed to
its end, through the versions before it too, for a revision may keep a sentence and cite only what
was new. Every row on the way has to be of a kind that is known here and stand as it was said, so
what is of any other kind, a post or a place, ends it: whether that still stands is not asked here.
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
    GRAPH_EXCHANGE,
    INTENTION,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_revocations import visible_media, visible_message_parent
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES
from nora.memory.adapters.query_engine_told import _stands
from nora.memory.domain.sightings import SIGHTING_PART

#: How many rows one question follows. Where there are more, none of its versions is told.
MOST = 20_000
#: The lines that say whom a row is about. Any other leads to what it came from, in whatever state
#: it is: a talk keeps the line to a message that was taken out of it.
_ABOUT = ("about", "watches")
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
        e.unit == _UNIT, e.src_id == came.c.id, e.type.not_in(_ABOUT))
    return sa.union_all(*(one.correlate(came) for one in (cited, *were, *said))).lateral("under")


def _known(key: sa.ColumnElement[str]) -> sa.ColumnElement[bool]:
    """Whether a row is of a kind that is followed here, and stands as it was said."""
    e, m, r = EDGE.c, MESSAGES.c, REGISTRY.c
    # What was sent is taken back everywhere once it is in one message.
    sent = sa.func.nora_attachment_digests(m.media_json).column_valued("sent")
    lost = sa.exists(sa.select(sent).where(~visible_media(sent, unit=_UNIT)).correlate(MESSAGES))
    said = sa.exists().where(
        m.unit == _UNIT, m.graph_id == key, visible_message_parent(), _stands(m.id), ~lost,
        # Nora's own message is edited while she writes it.
        sa.or_(m.is_nora == 1, ~sa.exists().where(MESSAGE_EDIT.c.message_id == m.id)))
    parts = [sa.exists().where(
        part.c.unit == _UNIT, part.c.graph_id == key, part.c.message_id == m.id,
        m.graph_id.is_not(None), *stands,
    ) for part, *stands in (
        (MEDIA_ITEM, visible_media(MEDIA_ITEM.c.sha256, unit=_UNIT)), (MESSAGE_EDIT,))]
    # Who was recognised on a picture is asked elsewhere, and is no belief that is followed here.
    hers = [sa.exists().where(kind.c.unit == _UNIT, id_ == key, *more) for kind, id_, *more in (
        (CLAIM, CLAIM.c.id, CLAIM.c.part != SIGHTING_PART), (INTENTION, INTENTION.c.id),
        (GRAPH_EXCHANGE, GRAPH_EXCHANGE.c.graph_id))]
    cites = sa.exists().where(e.unit == _UNIT, e.src_id == key, e.type.not_in(_ABOUT))
    return sa.and_(
        sa.exists().where(r.unit == _UNIT, r.id == key, r.state == "live"),
        ~sa.exists().where(DISPUTE.c.unit == _UNIT, DISPUTE.c.claim_id == key),
        ~sa.func.nora_graph_revoked(_UNIT, key),
        sa.or_(said, *parts, sa.and_(cites, sa.or_(*hers))),
    )


@functools.cache
def _standing() -> sa.Select[Any]:
    asked = sa.select(sa.func.unnest(_VERSIONS).label("version")).subquery("asked")
    came = sa.select(asked.c.version, asked.c.version.label("id")).cte("came", recursive=True)
    under = _under(came)
    came = came.union(sa.select(came.c.version, under.c.id).join_from(came, under, sa.true()))
    # The limit ends the walk itself, for nothing here asks for all of it first.
    walked = sa.select(came.c.version, came.c.id).limit(MOST + 1).subquery("walked")
    return sa.select(
        walked.c.version, sa.func.bool_and(_known(walked.c.id)), sa.func.count(),
    ).group_by(walked.c.version)


async def standing_ids(
    conn: AsyncConnection, unit: str, versions: tuple[str, ...],
) -> tuple[str, ...]:
    """Those of `versions` that may be told, for all they came from is known and still stands."""
    if not versions:
        return ()
    found = (await conn.execute(
        _standing(), {_UNIT.key: unit, _VERSIONS.key: list(versions)})).all()
    if sum(many for *_, many in found) > MOST:
        return ()
    return tuple(version for version, known, _ in found if known)
