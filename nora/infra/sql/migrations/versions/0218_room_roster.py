"""Record each room's membership as seen, one row per change."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0218_room_roster"
down_revision = "0217_replay_unknown_input"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "room_roster",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("members", pg.JSONB(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.CheckConstraint("status IN ('ok', 'unreadable')", name="room_roster_status_check"),
        sa.CheckConstraint(
            "(status = 'ok') = (members IS NOT NULL)", name="room_roster_members_check",
        ),
    )
    op.create_index(
        "idx_room_roster_room_observed", "room_roster",
        ["platform", "conversation_id", "observed_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_room_roster_room_observed", table_name="room_roster")
    op.drop_table("room_roster")
