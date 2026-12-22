"""One line per operation in a portal room, so a message sent twice is recorded once."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0183_portal_operation"
down_revision = "0182_thread_reads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_messages_portal_operation", "messages",
        ["platform", "conversation_id", "platform_message_id"], unique=True,
        postgresql_where=sa.text("platform = 'portal'"),
    )


def downgrade() -> None:
    op.drop_index("uq_messages_portal_operation", table_name="messages")
