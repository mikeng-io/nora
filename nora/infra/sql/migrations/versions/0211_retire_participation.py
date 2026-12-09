"""Retire the participation trigger's per-room cursor table."""

import sqlalchemy as sa
from alembic import op

revision = "0211_retire_participation"
down_revision = "0210_media_revocation_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Close the open history versions before dropping the cursor table. Hold
    # the lock across both statements so no cursor can appear between them.
    op.execute("LOCK TABLE participation_window_state IN ACCESS EXCLUSIVE MODE")
    op.execute("DELETE FROM participation_window_state")
    op.drop_table("participation_window_state")


def downgrade() -> None:
    op.create_table(
        "participation_window_state",
        sa.Column("platform", sa.Text, primary_key=True),
        sa.Column("conversation_id", sa.Text, primary_key=True),
        sa.Column("last_window_end_at", sa.BigInteger, nullable=False),
        sa.Column("last_send_at", sa.BigInteger),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.execute(
        "CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE "
        "ON participation_window_state FOR EACH ROW "
        "EXECUTE FUNCTION nora_row_history('platform', 'conversation_id')"
    )
    op.execute(
        "CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE "
        "ON participation_window_state FOR EACH STATEMENT "
        "EXECUTE FUNCTION nora_row_history_refuse_truncate()"
    )
