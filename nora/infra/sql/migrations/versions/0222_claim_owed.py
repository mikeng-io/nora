"""Say by which day a situation has to be done, and who owes it to whom."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0222_claim_owed"
down_revision = "0221_claim_places"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claim", sa.Column("due", sa.Date, nullable=True))
    op.add_column("claim", sa.Column("owed_by", sa.Text, nullable=True))
    op.add_column("claim", sa.Column("owed_to", sa.Text, nullable=True))
    op.create_check_constraint(
        "ck_claim_owed", "claim",
        "part = 'situation' OR (due IS NULL AND owed_by IS NULL AND owed_to IS NULL)")


def downgrade() -> None:
    op.drop_constraint("ck_claim_owed", "claim", type_="check")
    for name in ("owed_to", "owed_by", "due"):
        op.drop_column("claim", name)
