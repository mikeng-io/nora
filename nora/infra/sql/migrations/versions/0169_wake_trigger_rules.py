"""Record what a stimulus came from and which source rule each wake spends."""

import sqlalchemy as sa
from alembic import op

revision = "0169_wake_trigger_rules"
down_revision = "0168_document_search"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("platform", "event_kind"):
        op.add_column("graph_stimulus", sa.Column(name, sa.Text))
    for name in ("trigger_rule", "trigger_room"):
        op.add_column("graph_stimulus_claim", sa.Column(name, sa.Text))
    op.create_index(
        "idx_graph_stimulus_claim_trigger", "graph_stimulus_claim",
        ("unit", "trigger_rule", "settled"),
        postgresql_where=sa.text("trigger_rule IS NOT NULL AND state = 'closed'"),
    )


def downgrade() -> None:
    op.drop_index("idx_graph_stimulus_claim_trigger", table_name="graph_stimulus_claim")
    for name in ("trigger_room", "trigger_rule"):
        op.drop_column("graph_stimulus_claim", name)
    for name in ("event_kind", "platform"):
        op.drop_column("graph_stimulus", name)
