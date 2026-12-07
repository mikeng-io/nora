"""Prepare durable attachment keys before activating unit-scoped reads."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine


async def backfill_media_revocations(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        # Serialize the backfill with the hide/forget triggers. A lift that
        # starts during the scan refreshes its own keys after the scan commits.
        await conn.execute(sa.text("SELECT pg_advisory_xact_lock(190203)"))
        await conn.execute(sa.text("""
            INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id)
            SELECT unit, sha256, owner_kind, owner_id FROM graph_media_revocation_candidates
            ON CONFLICT DO NOTHING
        """))
