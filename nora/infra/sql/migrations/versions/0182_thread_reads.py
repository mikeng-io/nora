"""Index a unit's live situations, the deeds that served an intention and what kind each
conversation's lines say it is, so a thread read costs what it reaches, never the unit's
history."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0181_thread_reads"
down_revision = "0180_full_rooms"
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
    op.create_index(
        "idx_messages_room_kind", "messages", ["conversation_id", "platform", "conversation_type"],
    )


def downgrade() -> None:
    op.drop_index("idx_messages_room_kind", table_name="messages")
    op.drop_index("idx_graph_deed_intention", table_name="graph_deed")
    op.drop_index("idx_q_live_situation", table_name="claim")
