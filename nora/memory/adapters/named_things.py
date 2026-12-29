"""The things of a unit by what they are called, to join a talk, picture or post to them."""

from __future__ import annotations

from collections.abc import Mapping

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.agent.room import name_key
from nora.infra.sql.activity import game_pointer
from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY, GRAPH_EXCHANGE
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.domain.admission_proposals import Thing


async def talk_of(conn: AsyncConnection, unit: str, message: str) -> str | None:
    """The talk that holds a message now."""
    e, x = EDGE.c, GRAPH_EXCHANGE.c
    return await conn.scalar(sa.select(x.graph_id).join(
        EDGE, sa.and_(e.unit == x.unit, e.src_id == x.graph_id),
    ).where(x.unit == unit, x.state == "live", e.dst_id == message, e.type == "cites",
            e.state == "live").limit(1))


async def things_called(
    conn: AsyncConnection, unit: str, thing: Thing, source: str,
) -> Mapping[str, bool]:
    """Every entity that goes by the name or an alias of `thing`, by id, with whether `source` is
    joined to it. Who may know of one is for the caller to ask before anything is made of it."""
    n, e = ENTITY.c, EDGE.c
    # What people play has an entity by its title, which code made and nobody named.
    played = game_pointer(unit, thing.name) if thing.game else None
    linked = sa.exists().where(e.unit == unit, e.src_id == source, e.dst_id == n.id,
                               e.type == "about", e.state == "live")
    # ponytail: every name of the unit is read once for each thing (some dozens now); a key beside
    # the name is due when a unit holds many thousands.
    rows = (await conn.execute(sa.select(
        n.id, n.name, n.aliases, linked.label("linked"),
    ).where(
        n.unit == unit, n.state == "admitted", n.exposure != "operator",
        sa.or_(n.pointer_kind.is_(None), n.id == played), visible_to_reads(ENTITY),
    ).order_by(n.pointer_kind.is_(None), n.asserted_at, n.id))).all()
    wanted = {name_key(name) for name in (thing.name, *thing.aliases)}
    by_name = [row for row in rows
               if row.id == played or name_key(row.name) == name_key(thing.name)]
    by_alias = [row for row in rows
                if wanted & {name_key(name) for name in (row.name, *(row.aliases or ()))}]
    return {row.id: row.linked for row in (*by_name, *by_alias)}
