"""Expand the replay receipt and uncovered-input indexes."""

import sqlalchemy as sa
from alembic import op

revision = "0191_replay_membership"
down_revision = "0190_search_scope_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.create_table(
        "graph_replay_receipt_input",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("pass_id", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("unit", "graph_id", "pass_id",
                                name="pk_graph_replay_receipt_input"),
        sa.ForeignKeyConstraint(
            ["unit", "pass_id"], ["graph_replay_receipt.unit", "graph_replay_receipt.pass_id"],
            ondelete="CASCADE", name="fk_graph_replay_receipt_input_parent",
        ),
    )
    op.create_index(
        "idx_graph_replay_receipt_input_parent", "graph_replay_receipt_input", ["unit", "pass_id"],
    )
    op.create_table(
        "graph_replay_ready_input",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_graph_replay_ready_input"),
    )
    op.create_index(
        "idx_graph_replay_ready_input_order", "graph_replay_ready_input",
        ["unit", "event_time", "graph_id"],
    )
    op.create_table(
        "graph_replay_ready_state",
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unavailable_inputs", sa.BigInteger, nullable=False),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.drop_table("graph_replay_ready_state")
    op.drop_table("graph_replay_ready_input")
    op.drop_table("graph_replay_receipt_input")
