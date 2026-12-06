"""Reject cutover until every stored embedding has its inline prefix."""

import sqlalchemy as sa
from alembic import op

revision = "0202_search_short_vector_ready"
down_revision = "0201_search_short_vector"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL statement_timeout = '750ms'")
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS (
            SELECT 1 FROM graph_search WHERE embedding IS NOT NULL AND embedding_prefix IS NULL
        )
    """)):
        raise RuntimeError("search short-vector preparation is incomplete")


def downgrade() -> None:
    """Keep maintaining the projection at the expansion revision."""
