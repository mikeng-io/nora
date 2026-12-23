"""Add `resource_channel_listing`: when the running Nora last listed a Discord server's channels
whole, so a process without that listing can tell whether the stored channels are current.

It creates one empty table and locks no table that exists. The first listing fills it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0194_channel_listing"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resource_channel_listing",
        sa.Column("guild_id", sa.Text, primary_key=True),
        sa.Column("listed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("resource_channel_listing")
