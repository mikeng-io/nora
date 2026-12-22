"""Order a unit's items and aggregates by when they happened, per room, holding only the live
rows a member could be sent, so the holdings range reads a page of them newest first without
sorting a room's history. Messages keep the room and time key they already have.

The time is `coalesce(occurred_at, asserted_at)`, the same expression the range orders by.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0186_holdings_items"
down_revision = "0185_holdings_range"
branch_labels = None
depends_on = None

_TABLES = (
    "media_item", "message_reaction", "message_edit", "message_delete", "fetched_pages",
    "social_item", "platform_observation", "graph_exchange", "rollup_response",
    "platform_object_state",
)
_TIME = "coalesce(occurred_at, asserted_at) DESC"
_SHOWN = "state = 'live' AND exposure IN ('external', 'location')"


def upgrade() -> None:
    for table in _TABLES:
        op.create_index(
            f"idx_q_{table}_holdings", table, ["unit", "origin_room", sa.text(_TIME), "graph_id"],
            postgresql_where=sa.text(_SHOWN),
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_index(f"idx_q_{table}_holdings", table_name=table)
