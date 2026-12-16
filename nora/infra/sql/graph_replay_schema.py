"""Receipts for closed historical graph wakes."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from nora.infra.sql.schema import METADATA

GRAPH_REPLAY_RECEIPT = sa.Table(
    "graph_replay_receipt", METADATA,
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("pass_id", sa.Text, nullable=False),
    sa.Column("clock", sa.DateTime(timezone=True), nullable=False),
    sa.Column("inputs", JSONB, nullable=False),
    sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("unit", "pass_id", name="pk_graph_replay_receipt"),
)

GRAPH_REPLAY_RECEIPT_INPUT = sa.Table(
    "graph_replay_receipt_input", METADATA,
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("graph_id", sa.Text, nullable=False),
    sa.Column("pass_id", sa.Text, nullable=False),
    sa.PrimaryKeyConstraint("unit", "graph_id", "pass_id", name="pk_graph_replay_receipt_input"),
    sa.ForeignKeyConstraint(
        ["unit", "pass_id"], ["graph_replay_receipt.unit", "graph_replay_receipt.pass_id"],
        ondelete="CASCADE", name="fk_graph_replay_receipt_input_parent",
    ),
)
sa.Index("idx_graph_replay_receipt_input_parent",
         GRAPH_REPLAY_RECEIPT_INPUT.c.unit, GRAPH_REPLAY_RECEIPT_INPUT.c.pass_id)

GRAPH_REPLAY_READY_INPUT = sa.Table(
    "graph_replay_ready_input", METADATA,
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("graph_id", sa.Text, nullable=False),
    sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_graph_replay_ready_input"),
)
sa.Index("idx_graph_replay_ready_input_order", GRAPH_REPLAY_READY_INPUT.c.unit,
         GRAPH_REPLAY_READY_INPUT.c.event_time, GRAPH_REPLAY_READY_INPUT.c.graph_id)

GRAPH_REPLAY_READY_STATE = sa.Table(
    "graph_replay_ready_state", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
    sa.Column("unavailable_inputs", JSONB, nullable=False),
)

# Each registered input the readiness scan could not prove, with what bounds it to a slice.
# A NULL event time means the row could not be read, so no bound can exclude it.
GRAPH_REPLAY_UNKNOWN_INPUT = sa.Table(
    "graph_replay_unknown_input", METADATA,
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("graph_id", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("event_time", sa.DateTime(timezone=True)),
    sa.Column("origin_room", sa.Text),
    sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_graph_replay_unknown_input"),
)
