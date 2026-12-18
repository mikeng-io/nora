"""Presence events (graph items) and the collector's per-member coverage beside them."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from nora.infra.sql.metadata import METADATA

#: The collector's own record of each member's sharing state, one row per change seen
#: on a successful poll: `live`/`stale` is locatable; `sharing_off`, `disconnected`,
#: `no_fix` and `unavailable` are not. Never a graph row.
PRESENCE_MEMBER_STATE = sa.Table(
    "presence_member_state", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("at_ms", sa.BigInteger, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Index("idx_presence_member_state_at", "circle_id", "person_id", "at_ms"),
)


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
        # The interval the health proof covered: before an arrival, after a departure.
        sa.Column("proof_from_ts", sa.BigInteger, nullable=False),
        sa.Column("proof_to_ts", sa.BigInteger, nullable=False),
        # What the proof tested (`CoverageReference`); NULL was recorded without one.
        sa.Column("coverage", JSONB(none_as_null=True)),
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
