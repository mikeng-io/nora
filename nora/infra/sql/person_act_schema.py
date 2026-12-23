"""The items a person makes by acting on what Nora holds: forget, dispute and stop."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg


def person_act_tables(metadata: sa.MetaData) -> tuple[sa.Table, sa.Table, sa.Table]:
    """`forget_request`, `dispute` and `intention_stop`, which ends an intention owed to its
    author alone and is what closed it."""
    return (
        sa.Table(
            "forget_request", metadata,
            sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
            sa.Column("author", sa.Text, nullable=False),
            sa.Column("targets", pg.ARRAY(sa.Text), nullable=False),
            sa.Column("delete_now", sa.Boolean, nullable=False),
            sa.Column(
                "blocked", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        ),
        sa.Table(
            "dispute", metadata,
            sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
            sa.Column("author", sa.Text, nullable=False),
            sa.Column("claim_id", sa.Text, nullable=False),
        ),
        sa.Table(
            "intention_stop", metadata,
            sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
            sa.Column("author", sa.Text, nullable=False),
            sa.Column("intention_id", sa.Text, nullable=False),
        ),
    )


def attach_person_act_keys(dispute: sa.Table, stop: sa.Table) -> None:
    dispute.append_constraint(sa.ForeignKeyConstraint(
        ["claim_id", "unit"], ["claim.id", "claim.unit"], name="fk_dispute_claim",
    ))
    stop.append_constraint(sa.UniqueConstraint(
        "intention_id", "unit", name="uq_intention_stop_intention",
    ))
    stop.append_constraint(sa.ForeignKeyConstraint(
        ["intention_id", "unit"], ["intention.id", "intention.unit"],
        name="fk_intention_stop_intention",
    ))
