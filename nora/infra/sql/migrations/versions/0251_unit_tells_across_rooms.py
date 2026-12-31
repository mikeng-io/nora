"""Let a unit say that what is said in its group rooms is open to all of it; no unit does yet."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0251_unit_tells_across_rooms"
down_revision = "0250_access_reader_statements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("unit", sa.Column(
        "tells_across_rooms", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("unit", "tells_across_rooms")
