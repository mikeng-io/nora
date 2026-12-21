"""Operational heads and immutable milestone admissions, then graph projections."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from nora.infra.sql.metadata import METADATA

HEAD = sa.Table(
    "activity_head",
    METADATA,
    sa.Column("person_id", sa.Text, primary_key=True),
    sa.Column("source", sa.Text, primary_key=True),
    sa.Column("account_key", sa.Text, primary_key=True),
    sa.Column("units", ARRAY(sa.Text), nullable=False),
    sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("visibility", sa.Text, nullable=False),
    sa.Column("availability", sa.Text, nullable=False),
    sa.Column("activities", JSONB, nullable=False),
    sa.Column("sessions", JSONB, nullable=False),
)
MILESTONES = sa.Table(
    "activity_admission",
    METADATA,
    sa.Column("event_key", sa.Text, primary_key=True),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("admitted_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("idx_activity_admitted", "person_id", "admitted_at"),
)


def _projection(name: str, *fields: sa.Column[Any]) -> sa.Table:
    table = sa.Table(
        name,
        METADATA,
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("activity", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("activity_key", sa.Text, nullable=False),
        *fields,
    )
    return table


EVENT = _projection(
    "activity_event",
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("event", sa.Text, nullable=False),
    sa.Column("stimulates", sa.Boolean, nullable=False),
)
SESSION = _projection(
    "activity_session",
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("begin_event", sa.Text, nullable=False),
    sa.Column("end_event", sa.Text),
    sa.Column("coverage", JSONB, nullable=False),
)
COPLAY = _projection(
    "rollup_coplay",
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("coverage", JSONB, nullable=False),
)


def attach_keys() -> None:
    EVENT.append_constraint(
        sa.CheckConstraint(
            "event IN ('session_began', 'session_ended', 'milestone')", name="ck_activity_event"
        )
    )
    for table in (EVENT, SESSION, COPLAY):
        sa.Index(f"uq_{table.name}_graph", table.c.unit, table.c.graph_id, unique=True)
    sa.Index(
        "idx_activity_milestone",
        EVENT.c.unit,
        EVENT.c.person_id,
        EVENT.c.event,
        EVENT.c.occurred_at,
    )
    sa.Index("idx_activity_timeline", SESSION.c.unit, SESSION.c.person_id, SESSION.c.valid_from)
    sa.Index("idx_activity_overlap", SESSION.c.unit, SESSION.c.activity_key, SESSION.c.valid_to)
