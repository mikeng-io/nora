"""Add `account_relink`: somebody asks in the web app for WhatsApp to be linked again.

The table starts empty. Its code is only ever there sealed, and never once it is not shown.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0218_account_relink"
down_revision = "0217_arrival_from_provider"
branch_labels = None
depends_on = None

_STATES = ("asked", "showing", "joining", "linked", "other_number", "no_number", "working",
           "failed", "closed")


def upgrade() -> None:
    now = sa.text("clock_timestamp()")
    op.create_table(
        "account_relink",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("platform", sa.Text, nullable=False),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default="asked"),
        sa.Column("sealed", sa.Text),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.CheckConstraint("platform = 'whatsapp'", name="account_relink_platform_check"),
        sa.CheckConstraint("state IN (" + ", ".join(f"'{s}'" for s in _STATES) + ")",
                           name="account_relink_state_check"),
        sa.CheckConstraint(
            "sealed IS NULL OR state = 'showing'", name="account_relink_sealed_check"),
    )


def downgrade() -> None:
    op.drop_table("account_relink")
