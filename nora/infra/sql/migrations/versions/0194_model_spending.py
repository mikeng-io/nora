"""The month's sum of model costs, one row per database name and month."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0194_model_spending"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_spending",
        sa.Column("database_name", sa.Text, nullable=False),
        sa.Column("month", sa.Date, nullable=False),
        sa.Column("usd", sa.Numeric, nullable=False),
        sa.PrimaryKeyConstraint("database_name", "month", name="pk_model_spending"),
        sa.CheckConstraint("usd >= 0", name="ck_model_spending_usd"),
    )


def downgrade() -> None:
    op.drop_table("model_spending")
