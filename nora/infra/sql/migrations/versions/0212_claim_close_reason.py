"""Record why a stimulus claim closed without its stimulus being shown, and count apart the tries
that ended because rights or membership could not be read."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0212_claim_close_reason"
down_revision = "0211_presence_person_indexes"
branch_labels = None
depends_on = None

_CHECK = "ck_graph_stimulus_claim_close_reason"


def upgrade() -> None:
    op.add_column("graph_stimulus_claim", sa.Column("close_reason", sa.Text, nullable=True))
    op.create_check_constraint(
        _CHECK, "graph_stimulus_claim", "close_reason IS NULL OR state = 'closed'")
    op.add_column("graph_stimulus_claim", sa.Column(
        "deferred", sa.Integer, nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("graph_stimulus_claim", "deferred")
    op.drop_constraint(_CHECK, "graph_stimulus_claim", type_="check")
    op.drop_column("graph_stimulus_claim", "close_reason")
