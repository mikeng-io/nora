"""What each source said when it was read, and the stretches in which it said the same."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

SOURCE_HEALTH = sa.Table(
    "source_health",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("scope", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("event", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("detail", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("at_ms", sa.BigInteger, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    # Units admitted when it was read; NULL for a row stored before any were recorded.
    sa.Column("units", pg.ARRAY(sa.Text)),
    sa.Column("revoked", sa.Boolean, nullable=False, server_default=sa.text("false")),
    sa.Column("registrations", pg.JSONB),  # Each unit's retired graph id, for older denials.
    sa.CheckConstraint("event IN ('poll', 'transition')", name="ck_source_health_event"),
    # «was this source healthy over [a, b]» reads one scope of a source by time.
    sa.Index("idx_source_health_scope_at", "source", "scope", "at_ms", "id"),
)

#: One row for each stretch of readings that say the same with no silence over five minutes, for
#: the status read. A trigger on `source_health` writes it; nothing else but retention may.
SOURCE_HEALTH_STRETCH = sa.Table(
    "source_health_stretch",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("from_ms", sa.BigInteger, nullable=False),
    sa.Column("until_ms", sa.BigInteger, nullable=False),
    sa.Index("idx_source_health_stretch", "source", "scope", "from_ms", "id"),
)
