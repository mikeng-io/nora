"""Validate the prepared Rollup revocation state before readers can use it."""

import sqlalchemy as sa
from alembic import op

revision = "0198_aggregate_revocations_ready"
down_revision = "0197_aggregate_revocations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if not conn.scalar(sa.text("""
        SELECT indisvalid AND indisready FROM pg_index
        WHERE indexrelid = to_regclass('idx_graph_aggregate_revocation_build')
    """)):
        raise RuntimeError("the Rollup invalidation index is unavailable")
    required = conn.scalar(sa.text("""
        SELECT EXISTS (SELECT FROM rollup_build)
           AND (EXISTS (SELECT FROM forget_request WHERE state = 'live')
                OR EXISTS (SELECT FROM messages WHERE hidden_at IS NOT NULL OR state = 'hidden'))
    """))
    if required and not conn.scalar(sa.text("""
        SELECT nora_aggregate_unavailable('', 'preparation', 'complete')
    """)):
        raise RuntimeError(
            "Rollup revocation preparation is incomplete. "
            "Run python -m nora.infra.sql.graph_query_prepare --reader-indexes before startup."
        )


def downgrade() -> None:
    pass
