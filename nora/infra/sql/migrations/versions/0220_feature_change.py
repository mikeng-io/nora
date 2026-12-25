"""Add `feature_change`: who switched a feature of the web app on or off under Manage, and when.

The table starts empty, so every feature is off.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0220_feature_change"
down_revision = "0219_claim_part_of_day"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feature_change",
        sa.Column("number", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("feature", sa.Text, nullable=False),
        sa.Column("turned_on", sa.Boolean, nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.UniqueConstraint("person_id", "id", name="feature_change_person_id_id_key"),
    )


def downgrade() -> None:
    op.drop_table("feature_change")
