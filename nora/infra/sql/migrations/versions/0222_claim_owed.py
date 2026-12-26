"""Say by which day a situation has to be done, and who owes it to whom."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0222_claim_owed"
down_revision = "0221_claim_places"
branch_labels = None
depends_on = None

_COLUMNS = (("due", sa.Date), ("owed_by", sa.Text), ("owed_to", sa.Text))


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column("claim", sa.Column(name, kind, nullable=True))
        op.create_check_constraint(
            f"ck_claim_{name}", "claim", f"{name} IS NULL OR part = 'situation'")


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_constraint(f"ck_claim_{name}", "claim", type_="check")
        op.drop_column("claim", name)
