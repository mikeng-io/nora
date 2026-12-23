"""Add `intention.event`, when and where what an intention is about takes place. It is null for
every stored row, and no row is read or rewritten."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0194_intention_event"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("intention", sa.Column("event", JSONB, nullable=True))
    op.create_check_constraint(
        "ck_intention_event", "intention", "event IS NULL OR jsonb_typeof(event) = 'object'",
    )


def downgrade() -> None:
    held = "SELECT EXISTS (SELECT FROM intention WHERE event IS NOT NULL)"
    if op.get_bind().exec_driver_sql(held).scalar_one():
        raise RuntimeError("recorded events must be removed before downgrade")
    op.drop_constraint("ck_intention_event", "intention", type_="check")
    op.drop_column("intention", "event")
