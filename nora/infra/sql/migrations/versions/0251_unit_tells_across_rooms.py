"""Let a unit say that what is typed in its group rooms is open to all of it; no unit does yet.

What was typed is marked as it arrives, so nothing that was said before is."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0251_unit_tells_across_rooms"
down_revision = "0250_access_reader_statements"
branch_labels = None
depends_on = None

_MARKED = ("messages", "message_edit")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.add_column("unit", sa.Column(
        "tells_across_rooms", sa.Boolean, nullable=False, server_default=sa.false()))
    for table in _MARKED:
        op.add_column(table, sa.Column(
            "typed_words", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    for table in _MARKED:
        op.drop_column(table, "typed_words")
    op.drop_column("unit", "tells_across_rooms")
