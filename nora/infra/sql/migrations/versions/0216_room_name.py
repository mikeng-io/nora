"""Add `room_name`: what a platform itself calls a room, and Discord a server, as last seen.

The table starts empty, so the web app shows a room's label until Nora reads its members again.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0216_room_name"
down_revision = "0214_answers_kept_by_a_restore"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "room_name",
        sa.Column("platform", sa.Text, primary_key=True),
        sa.Column("chat_id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.CheckConstraint("btrim(name) <> ''", name="room_name_said_check"),
    )


def downgrade() -> None:
    op.drop_table("room_name")
