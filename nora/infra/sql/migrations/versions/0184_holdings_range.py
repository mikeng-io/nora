"""Order a unit's claims and intentions by when they happened, per room, holding only what a
member could be sent, so the holdings range reads a page newest first without sorting a
room's history.

Live passes write no `occurred_at` on a claim or an intention, so the time is
`coalesce(occurred_at, asserted_at)`, the same expression the range orders by.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0184_holdings_range"
down_revision = "0183_portal_operation"
branch_labels = None
depends_on = None

_TIME = "coalesce(occurred_at, asserted_at) DESC"
_SHOWN = "exposure IN ('external', 'location')"


def upgrade() -> None:
    op.create_index(
        "idx_q_claim_holdings", "claim", ["unit", "origin_room", sa.text(_TIME), "id"],
        postgresql_where=sa.text(
            "state IN ('live', 'awaiting_weighing', 'retired') AND "
            f"{_SHOWN} AND part IN ('fact', 'trait', 'guess', 'situation')"
        ),
    )
    op.create_index(
        "idx_q_intention_holdings", "intention", ["unit", "origin_room", sa.text(_TIME), "id"],
        postgresql_where=sa.text(f"state IN ('open', 'ended') AND {_SHOWN}"),
    )


def downgrade() -> None:
    op.drop_index("idx_q_intention_holdings", table_name="intention")
    op.drop_index("idx_q_claim_holdings", table_name="claim")
