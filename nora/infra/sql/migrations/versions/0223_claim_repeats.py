"""Say when a fact comes back, such as every Tuesday at seven."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0223_claim_repeats"
down_revision = "0222_claim_owed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claim", sa.Column("repeats", pg.JSONB, nullable=True))
    op.create_check_constraint(
        "ck_claim_repeats", "claim", "repeats IS NULL OR part = 'fact'")


def downgrade() -> None:
    op.drop_constraint("ck_claim_repeats", "claim", type_="check")
    op.drop_column("claim", "repeats")
