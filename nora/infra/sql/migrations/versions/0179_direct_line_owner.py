"""Record on each direct line the person who held its address when it was written.

Fills in no owner: a direct line written before this revision stays unowned, and no person
reads an unowned line.
"""

import sqlalchemy as sa
from alembic import op

revision = "0179_direct_line_owner"
down_revision = "0178_memory_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("direct_owner", sa.Text, nullable=True))
    op.create_index(
        "idx_messages_direct_owner", "messages", ["direct_owner", "ts", "id"],
        postgresql_where=sa.text("direct_owner IS NOT NULL"),
    )
    op.create_index(
        "idx_messages_unowned_direct", "messages", ["person_id"],
        postgresql_where=sa.text("conversation_type = 'dm' AND direct_owner IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("idx_messages_unowned_direct", table_name="messages")
    op.drop_index("idx_messages_direct_owner", table_name="messages")
    op.drop_column("messages", "direct_owner")
