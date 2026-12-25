"""The clean films of videos that people sent in shared rooms, one row per original.

The table starts empty: until a film is made, its video stays a still. Going back drops the only
rows that name the films' bytes: they then stay in the store, and nothing deletes them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0222_clean_film"
down_revision = "0221_claim_places"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "clean_film",
        sa.Column("original_sha256", sa.Text, primary_key=True),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("film_sha256", sa.Text),
        sa.Column("size", sa.BigInteger),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("seconds", sa.Float),
        sa.Column("codecs", sa.Text),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("tried_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.CheckConstraint("state IN ('kept', 'going', 'failed')", name="ck_clean_film_state"),
        sa.CheckConstraint(
            "original_sha256 ~ '^[0-9a-f]{64}$' "
            "AND (film_sha256 IS NULL OR film_sha256 ~ '^[0-9a-f]{64}$')",
            name="ck_clean_film_sha256",
        ),
        sa.CheckConstraint(
            "(state = 'failed') = (film_sha256 IS NULL)", name="ck_clean_film_names_its_bytes",
        ),
        sa.CheckConstraint(
            "film_sha256 IS NULL OR (size > 0 AND width > 0 AND height > 0 AND seconds >= 0 "
            "AND codecs <> '')",
            name="ck_clean_film_described",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_clean_film_attempts"),
    )
    op.create_index("idx_clean_film_film", "clean_film", ["film_sha256"])


def downgrade() -> None:
    op.drop_table("clean_film")
