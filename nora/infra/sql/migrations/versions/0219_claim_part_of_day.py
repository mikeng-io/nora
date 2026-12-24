"""Say the part of the day a situation begins on, such as the evening, while no hour is known."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0219_claim_part_of_day"
down_revision = "0218_account_relink"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claim", sa.Column("part_of_day", sa.Text, nullable=True))
    op.create_check_constraint(
        "ck_claim_part_of_day", "claim",
        "part_of_day IS NULL OR (part = 'situation' AND valid_from IS NOT NULL "
        "AND part_of_day IN ('morning', 'afternoon', 'evening', 'night'))")


def downgrade() -> None:
    op.drop_constraint("ck_claim_part_of_day", "claim", type_="check")
    op.drop_column("claim", "part_of_day")
