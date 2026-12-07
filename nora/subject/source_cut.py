"""Read the eval source's revision and visible watermark from one SQL snapshot."""

from __future__ import annotations

import sqlalchemy as sa

from nora.infra.sql import create_readonly_sql_engine, revision_is_known

_VISIBLE = (
    " AND m.state = 'live'"
    " AND NOT nora_graph_revoked(m.unit, m.graph_id, 'messages', m.id::text)"
)
_BEFORE_OVERLAY = (
    " AND m.state = 'live'"
    " AND NOT EXISTS (SELECT FROM forget_request f"
    " WHERE f.unit = m.unit AND f.state = 'live' AND f.targets @> ARRAY[m.graph_id])"
)
_BEFORE_GRAPH_FORGET = " AND coalesce(to_jsonb(m)->>'state', 'live') = 'live'"


async def source_snapshot(source_url: str) -> dict[str, object]:
    """Return the database name, sole Alembic revision and newest visible message time."""
    engine = create_readonly_sql_engine(source_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            ))
            revision, guard, overlay, forget = (await conn.execute(sa.text(
                "SELECT (SELECT version_num FROM alembic_version),"
                " to_regprocedure('nora_graph_revoked(text,text,text,text)') IS NOT NULL,"
                " to_regclass('graph_restore_revocation') IS NOT NULL,"
                " to_regclass('forget_request') IS NOT NULL"
            ))).one()
            if guard and overlay and forget:
                visibility = _VISIBLE
            elif (guard or overlay or revision is None or revision >= "0188_graph_search_scope"
                  or not revision_is_known(revision)
                  or forget != (revision >= "0173_forget_dispute")):
                raise ValueError("source revocation guard is unavailable")
            else:
                # Retained sources can predate the overlay and its shared SQL function.
                visibility = _BEFORE_OVERLAY if forget else _BEFORE_GRAPH_FORGET
            row = (await conn.execute(sa.text(
                "SELECT current_database() AS source, "  # noqa: S608 — visibility is a fixed clause.
                "(SELECT version_num FROM alembic_version) AS alembic_head, "
                "(SELECT coalesce(max(m.ts), 0) FROM messages m"
                " WHERE m.hidden_at IS NULL" + visibility + ") AS watermark_ms"
            ))).mappings().one()
            return dict(row)
    finally:
        await engine.dispose()
