"""Follow intention revisions to the opening of each selected lineage."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import PORTAL
from nora.domain.spoken import SPOKEN_KEY
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.schema import BRIDGE_WORK


def intention_lineages(unit: str, heads: sa.Select) -> sa.CTE:
    """Return each selected head and its ancestors within the unit."""
    i = INTENTION.c
    lineage = heads.cte("intention_lineage", recursive=True)
    return lineage.union_all(
        sa.select(lineage.c.head, i.replaces, i.asserted_at).where(
            i.unit == unit, i.id == lineage.c.replaces,
        )
    )


async def asked_aloud(conn: AsyncConnection, unit: str, intention: str) -> bool:
    """Whether a voice in a live call asked for this intention, or for one it replaces. The turn
    that opened it is named by its pass, and says whether it answered such a call."""
    i, work = INTENTION.c, BRIDGE_WORK.c
    lineage = intention_lineages(unit, sa.select(
        i.id.label("head"), i.replaces, i.asserted_at,
    ).where(i.unit == unit, i.id == intention))
    passes = sa.select(i["pass"]).where(i.unit == unit, sa.or_(
        i.id == intention, i.id.in_(sa.select(lineage.c.replaces))))
    return bool(await conn.scalar(sa.select(sa.exists(sa.select(1).where(
        work.kind == "turn", work.platform == PORTAL,
        work.payload["tag_id"].astext.in_(passes),
        work.payload["message"]["raw"].has_key(SPOKEN_KEY))))))
