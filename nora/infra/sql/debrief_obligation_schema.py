"""A pass's owed debrief: the room it must report to and how far it got."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg


def debrief_obligation_table(metadata: sa.MetaData) -> sa.Table:
    table = sa.Table(
        "debrief_obligation", metadata,
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("pass_id", sa.Text, primary_key=True),
        sa.Column("room", sa.Text, nullable=False),
        sa.Column("occasion", sa.Text, nullable=False),
        sa.Column("intention", sa.Text),
        sa.Column("state", sa.Text, nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled", sa.DateTime(timezone=True)),
        sa.Column("first_message_id", sa.BigInteger),
        sa.Column("last_message_id", sa.BigInteger),
        sa.Column("proposal_ids", pg.JSONB(none_as_null=True)),
        sa.CheckConstraint("state IN ('pending', 'settled', 'parked')",
                           name="ck_debrief_obligation_state"),
        sa.CheckConstraint("(state = 'settled') = (settled IS NOT NULL)",
                           name="ck_debrief_obligation_settled"),
        sa.CheckConstraint("attempts >= 0", name="ck_debrief_obligation_attempts"),
        sa.CheckConstraint("(first_message_id IS NULL) = (last_message_id IS NULL)",
                           name="ck_debrief_obligation_window"),
    )
    sa.Index("idx_debrief_obligation_room", table.c.unit, table.c.room, table.c.created)
    return table
