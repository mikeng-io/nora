"""Say where a plan takes place: each place as it was told, and the point found for it."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0221_claim_places"
down_revision = "0220_feature_change"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claim", sa.Column("places", pg.JSONB, nullable=True))
    op.create_check_constraint(
        "ck_claim_places", "claim", "places IS NULL OR part = 'situation'")


def downgrade() -> None:
    op.drop_constraint("ck_claim_places", "claim", type_="check")
    op.drop_column("claim", "places")
