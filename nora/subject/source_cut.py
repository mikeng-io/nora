"""Read the eval source's revision and visible watermark from one SQL snapshot."""

from __future__ import annotations

import sqlalchemy as sa

from nora.infra.sql import create_readonly_sql_engine


async def source_snapshot(source_url: str) -> dict[str, object]:
    """Return the database name, sole Alembic revision and newest visible message time."""
    engine = create_readonly_sql_engine(source_url)
    try:
        async with engine.connect() as conn:
            row = (await conn.execute(sa.text(
                "SELECT current_database() AS source, "
                "(SELECT version_num FROM alembic_version) AS alembic_head, "
                "(SELECT coalesce(max(m.ts), 0) FROM messages m"
                " WHERE m.hidden_at IS NULL AND m.state = 'live'"
                " AND NOT nora_graph_revoked(m.unit, m.graph_id, 'messages', m.id::text))"
                " AS watermark_ms"
            ))).mappings().one()
            return dict(row)
    finally:
        await engine.dispose()
