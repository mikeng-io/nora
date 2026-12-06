"""Validate derived receipt membership before its indexed reader is activated."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0192_replay_ready"
down_revision = "0191_replay_membership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    import_module("nora.infra.sql.migrations.versions.0187_query_validate").validate()
    import_module("nora.infra.sql.migrations.versions.0190_search_scope_ready").upgrade()
    conn = op.get_bind()
    if conn.scalar(sa.text("""
        SELECT count(*) FROM pg_index
         WHERE indexrelid IN (to_regclass('idx_graph_search_scope'),
                              to_regclass('idx_q_registry_ready'))
           AND indisvalid AND indisready
    """)) != 2:
        raise RuntimeError("the graph search or replay bootstrap index is invalid")
    mismatch = conn.scalar(sa.text("""
        WITH expected AS (
            SELECT unit, jsonb_object_keys(inputs) AS graph_id, pass_id
              FROM graph_replay_receipt
        )
        SELECT EXISTS (
            (SELECT * FROM expected EXCEPT SELECT * FROM graph_replay_receipt_input)
            UNION ALL
            (SELECT * FROM graph_replay_receipt_input EXCEPT SELECT * FROM expected)
        )
    """))
    if mismatch:
        raise RuntimeError(
            "graph replay receipt preparation is incomplete. "
            "Run python -m nora.infra.sql.graph_query_prepare before startup."
        )
    # Activate only once the compatible process has handed off to the writer
    # that takes the visibility fence before writing the request or its targets.
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("""
        CREATE TRIGGER graph_search_evict_forgotten AFTER INSERT OR UPDATE ON forget_request
        FOR EACH ROW EXECUTE FUNCTION nora_graph_search_evict_forgotten()
    """)
    # The trigger's table lock excludes forget writers until the sweep commits.
    op.execute("""
        DELETE FROM graph_search AS search
         USING forget_request AS request
         CROSS JOIN LATERAL unnest(request.targets) AS target(graph_id)
         WHERE request.state = 'live'
           AND search.unit = request.unit
           AND search.graph_id = target.graph_id
    """)


def downgrade() -> None:
    """Keep the additive replay tables at the preceding revision."""
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.execute("DROP TRIGGER graph_search_evict_forgotten ON forget_request")
