"""The small copies of held pictures and videos, one row per original."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0194_small_copy"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "small_copy",
        sa.Column("original_sha256", sa.Text, primary_key=True),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("small_sha256", sa.Text),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("original_width", sa.Integer),
        sa.Column("original_height", sa.Integer),
        sa.Column("seconds", sa.Float),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("tried_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.CheckConstraint("state IN ('kept', 'going', 'failed')", name="ck_small_copy_state"),
        sa.CheckConstraint(
            "original_sha256 ~ '^[0-9a-f]{64}$' "
            "AND (small_sha256 IS NULL OR small_sha256 ~ '^[0-9a-f]{64}$')",
            name="ck_small_copy_sha256",
        ),
        sa.CheckConstraint(
            "(state = 'failed') = (small_sha256 IS NULL)", name="ck_small_copy_names_its_bytes",
        ),
        sa.CheckConstraint(
            "small_sha256 IS NULL OR (width > 0 AND height > 0 "
            "AND original_width > 0 AND original_height > 0)",
            name="ck_small_copy_measured",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_small_copy_attempts"),
    )
    op.create_index("idx_small_copy_small", "small_copy", ["small_sha256"])


def downgrade() -> None:
    op.drop_table("small_copy")
