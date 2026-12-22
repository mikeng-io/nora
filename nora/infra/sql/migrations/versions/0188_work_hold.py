"""Add `work_hold`: which acquisition holds a unit's reflection or an operation's identity, and
until when on Postgres's clock.

A new table only. No hold exists before it, so every unit and identity starts free.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0188_work_hold"
down_revision = "0187_room_hold"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_hold",
        sa.Column("work", sa.Text, primary_key=True),
        sa.Column("holder", sa.Text, nullable=False),
        sa.Column("held_until", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("work_hold")
