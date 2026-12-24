"""Add what a person reads of a claim at a glance: its short name, and which attribute a fact
states with its value. Claims already stored have none until `nora memory name-claims` runs."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0214_claim_short_name"
down_revision = "0213_channel_category"
branch_labels = None
depends_on = None

_COLUMNS = ("short_name", "attribute", "value")
_ATTRIBUTES = (
    "'home', 'work', 'education', 'birthday', 'languages', 'relationship', 'nickname', 'owns', "
    "'diet', 'request', 'other'"
)


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column("claim", sa.Column(name, sa.Text, nullable=True))
    op.create_check_constraint(
        "ck_claim_attribute", "claim",
        f"attribute IS NULL OR (part = 'fact' AND attribute IN ({_ATTRIBUTES}))")
    op.create_check_constraint(
        "ck_claim_value", "claim", "(attribute IS NULL) = (value IS NULL)")


def downgrade() -> None:
    op.drop_constraint("ck_claim_value", "claim", type_="check")
    op.drop_constraint("ck_claim_attribute", "claim", type_="check")
    for name in reversed(_COLUMNS):
        op.drop_column("claim", name)
