"""The presence event item table: one stay or trip boundary per row."""

import sqlalchemy as sa


def presence_event_table(metadata: sa.MetaData) -> sa.Table:
    """Keyed by subject, kind and the bounded episode's start, one copy per observing
    unit, with no coordinate. `source_healthy`: the collector was proved healthy around
    `at_ts`; an unproved event stimulates nothing."""
    return sa.Table(
        "presence_event",
        metadata,
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("subject_id", sa.Text, nullable=False),
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("circle_id", sa.Text, nullable=False),
        sa.Column("event", sa.Text, nullable=False),
        sa.Column("episode_ts", sa.BigInteger, nullable=False),
        sa.Column("at_ts", sa.BigInteger, nullable=False),
        sa.Column("source_healthy", sa.Boolean, nullable=False),
        sa.CheckConstraint(
            "event IN ('stay_began', 'stay_ended', 'trip_began', 'trip_ended')",
            name="ck_presence_event_kind",
        ),
    )


def attach_presence_event_key(table: sa.Table) -> None:
    """One event per unit, person, kind and episode, once the registration planes exist."""
    c = table.c
    sa.Index(
        "uq_presence_event_key", c.unit, c.subject_id, c.event, c.episode_ts,
        unique=True, postgresql_nulls_not_distinct=True,
    )
