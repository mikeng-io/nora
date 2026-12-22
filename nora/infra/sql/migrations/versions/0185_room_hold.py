"""Add `room_hold`: which acquisition holds a room's slot, and until when on Postgres's clock.

A new table only. No hold exists before it, so every room starts free.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0185_room_hold"
down_revision = "0184_compute_job_lease"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "room_hold",
        sa.Column("room", sa.Text, primary_key=True),
        sa.Column("holder", sa.Text, nullable=False),
        sa.Column("held_until", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("room_hold")
