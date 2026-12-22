"""Native fields and indexes of a computed deed."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg


def graph_deed_table(metadata: sa.MetaData) -> sa.Table:
    return sa.Table(
        "graph_deed",
        metadata,
        sa.Column("pass_id", sa.Text(), nullable=False),
        sa.Column("room_key", sa.Text(), nullable=False, server_default=""),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("incomplete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("needs_answer", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("started_by", sa.Text()),
        sa.Column("intention_id", sa.Text()),
        sa.Column("handoff_note_id", sa.Text()),
        sa.Column("items", pg.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.CheckConstraint("revision >= 1", name="ck_graph_deed_revision"),
        sa.CheckConstraint(
            "outcome IN ('answered', 'silent', 'failed', 'cut_off')",
            name="ck_graph_deed_outcome",
        ),
    )


def attach_deed_keys(table: sa.Table) -> None:
    table.append_constraint(sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_graph_deed"))
    sa.Index(
        "uq_graph_deed_pass_room",
        table.c.unit,
        table.c.pass_id,
        table.c.room_key,
        unique=True,
    )
    sa.Index(
        "idx_graph_deed_room_time",
        table.c.unit,
        table.c.origin_room,
        sa.func.coalesce(table.c.occurred_at, table.c.asserted_at).desc(),
        table.c.graph_id,
    )
    sa.Index(
        "idx_graph_deed_unit_time",
        table.c.unit,
        sa.func.coalesce(table.c.occurred_at, table.c.asserted_at).desc(),
        table.c.graph_id,
    )
    sa.Index(
        "idx_graph_deed_intention",
        table.c.unit,
        table.c.intention_id,
        sa.func.coalesce(table.c.occurred_at, table.c.asserted_at).desc(),
        table.c.graph_id,
        postgresql_where=table.c.intention_id.is_not(None),
    )
