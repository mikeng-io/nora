"""Add `person_look`: how a person chose to be drawn, one row for each who chose."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0194_person_look"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "person_look",
        sa.Column("person_id", sa.Text,
                  sa.ForeignKey("managed_person.person_id", ondelete="CASCADE",
                                name="person_look_person_fkey"),
                  primary_key=True),
        sa.Column("hue", sa.Double),
        sa.Column("shape", sa.Text),
        sa.Column("eyes", sa.Text),
        sa.Column("mouth", sa.Text),
        sa.Column("chosen_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
    )


def downgrade() -> None:
    op.drop_table("person_look")
