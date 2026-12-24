"""Add the parts a claim has beside its content: a title, a summary, which attribute a fact
states with its value, and of what sort a situation is. Claims already
stored have none until the reviser has looked at them."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0215_claim_parts"
down_revision = "0214_answers_kept_by_a_restore"
branch_labels = None
depends_on = None

_COLUMNS = ("title", "summary", "attribute", "value", "sort")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column("claim", sa.Column(name, sa.Text, nullable=True))
    op.add_column("claim", sa.Column(
        "parts_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_claim_attribute", "claim",
        "(attribute IS NULL) = (value IS NULL) AND (attribute IS NULL OR part = 'fact')")
    op.create_check_constraint(
        "ck_claim_sort", "claim",
        "sort IS NULL OR (part = 'situation' "
        "AND sort IN ('plan', 'question', 'ongoing', 'noticed'))")


def downgrade() -> None:
    op.drop_constraint("ck_claim_sort", "claim", type_="check")
    op.drop_constraint("ck_claim_attribute", "claim", type_="check")
    for name in ("parts_checked_at", *reversed(_COLUMNS)):
        op.drop_column("claim", name)
