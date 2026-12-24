"""Keep with a position when the provider says its person came to that place."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0217_arrival_from_provider"
down_revision = "0214_answers_kept_by_a_restore"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("presence_fixes", sa.Column("arrived_ms", sa.BigInteger, nullable=True))


def downgrade() -> None:
    op.drop_column("presence_fixes", "arrived_ms")
