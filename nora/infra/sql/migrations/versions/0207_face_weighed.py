"""Add `face_weighed`: for each post in a unit, what its faces were last compared with."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0207_face_weighed"
down_revision = "0206_face_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "face_weighed",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("known", sa.Text, nullable=True),
        sa.Column(
            "weighed_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_face_weighed"),
    )


def downgrade() -> None:
    op.drop_table("face_weighed")
