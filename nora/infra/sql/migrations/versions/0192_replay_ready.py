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
    if not conn.scalar(sa.text("""
        SELECT indisvalid AND indisready FROM pg_index
         WHERE indexrelid = to_regclass('idx_graph_search_scope')
    """)):
        raise RuntimeError("the graph search scope index is invalid")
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


def downgrade() -> None:
    """Keep the additive replay tables at the preceding revision."""
