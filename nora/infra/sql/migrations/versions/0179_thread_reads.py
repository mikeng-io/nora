"""Index a unit's live situations and the deeds that served an intention, so a thread read
costs what it reaches, never the unit's history."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0179_thread_reads"
down_revision = "0177_learned_skills"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "idx_q_live_situation", "claim", ["unit", "id", "valid_to"],
        postgresql_where=sa.text("part = 'situation' AND state = 'live'"),
    )
    op.create_index(
        "idx_graph_deed_intention", "graph_deed",
        ["unit", "intention_id", sa.text("coalesce(occurred_at, asserted_at) DESC"), "graph_id"],
        postgresql_where=sa.text("intention_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("idx_graph_deed_intention", table_name="graph_deed")
    op.drop_index("idx_q_live_situation", table_name="claim")
