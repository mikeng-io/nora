"""Keep each unprovable replay input with its event time and origin room."""

import sqlalchemy as sa
from alembic import op

revision = "0217_replay_unknown_input"
down_revision = "0215_media_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.create_table(
        "graph_replay_unknown_input",
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True)),
        sa.Column("origin_room", sa.Text),
        sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_graph_replay_unknown_input"),
    )
    # A projection built before this table counted its unknowns without their bounds.
    # Dropping its state makes replay refuse until readiness is rebuilt.
    op.execute("DELETE FROM graph_replay_ready_state")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.drop_table("graph_replay_unknown_input")
