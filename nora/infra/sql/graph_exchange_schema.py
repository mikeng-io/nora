"""Native fields and indexes of a computed exchange."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg


def graph_exchange_table(metadata: sa.MetaData) -> sa.Table:
    return sa.Table(
        "graph_exchange",
        metadata,
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("first_ts", sa.BigInteger(), nullable=False),
        sa.Column("first_id", sa.BigInteger(), nullable=False),
        sa.Column("last_ts", sa.BigInteger(), nullable=False),
        sa.Column("last_id", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("members", pg.ARRAY(sa.Text()), nullable=False),
    )


def attach_exchange_keys(table: sa.Table) -> None:
    table.append_constraint(sa.PrimaryKeyConstraint("unit", "graph_id"))
    sa.Index(
        "idx_graph_exchange_room_start",
        table.c.unit,
        table.c.platform,
        table.c.conversation_id,
        table.c.first_ts,
        table.c.first_id,
    )
