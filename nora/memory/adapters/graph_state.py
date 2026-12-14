"""Read a unit's complete typed edges and admitted anchors for before/after evaluation. Callers
explicitly hold the unit boundary. Subject retrieval remains bounded."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY


async def unit_edges(engine: AsyncEngine, *, unit: str) -> list[Mapping[str, Any]]:
    """Every typed edge row the unit holds, oldest first."""
    async with engine.connect() as conn:
        rows = (await conn.execute(
            sa.select(EDGE).where(EDGE.c.unit == unit)
            .order_by(EDGE.c.asserted_at, EDGE.c.id)
        )).mappings().all()
    return [dict(row) for row in rows]


async def entity_anchor_aliases(engine: AsyncEngine, *, unit: str) -> Mapping[str, str]:
    """Map casefolded names and aliases to admitted graph IDs. Canonical identities, rooms, units
    and Nora use pointer entities so the same lookup covers every anchor."""
    row = ENTITY.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(row.id, row.name, row.aliases).where(
                row.unit == unit, row.state == "admitted",
            ).order_by(row.id)
        )
    aliases: dict[str, str] = {}
    for entity_id, name, extra in rows:
        for label in (name, *(extra or ())):
            if label:
                aliases[str(label).casefold()] = str(entity_id)
    return aliases
