"""Give the posts that a test recorded without a registration to one unit, as recording them with
one does."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import REGISTRY


async def give_posts_to(engine: AsyncEngine, unit: str) -> None:
    async with engine.begin() as conn:
        for table in ("social_item", "social_item_state"):
            await conn.execute(sa.text(
                f"INSERT INTO {REGISTRY.name} (id, unit, kind, table_name) "  # noqa: S608
                f"SELECT '{table}:' || id, :unit, 'item', '{table}' FROM {table} "
                "WHERE unit IS NULL"), {"unit": unit})
            await conn.execute(sa.text(
                f"UPDATE {table} SET unit = :unit, graph_id = '{table}:' || id "  # noqa: S608
                "WHERE unit IS NULL"), {"unit": unit})
