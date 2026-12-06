"""Keep discovered channel observations across process restarts."""

import sqlalchemy as sa
from alembic import op

revision = "0164_resource_registry"
down_revision = "0163_managed_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resource_channel_observation",
        sa.Column("guild_id", sa.Text, primary_key=True),
        sa.Column("channel_id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("retired", sa.Boolean, nullable=False),
        sa.Column("registered", sa.Boolean, nullable=False),
    )
    op.execute(
        "CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE "
        "ON resource_channel_observation FOR EACH ROW "
        "EXECUTE FUNCTION nora_row_history('guild_id', 'channel_id')"
    )
    op.execute(
        "CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE "
        "ON resource_channel_observation FOR EACH STATEMENT "
        "EXECUTE FUNCTION nora_row_history_refuse_truncate()"
    )


def downgrade() -> None:
    op.drop_table("resource_channel_observation")
    op.execute("DELETE FROM row_history WHERE table_name = 'resource_channel_observation'")
