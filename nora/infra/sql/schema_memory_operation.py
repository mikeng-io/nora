"""Memory's append-only record of each `intake` dispute, forget or stop, keyed per actor."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

# The vocabularies of `nora.memory.domain.operations`, which this module may not import.
_KINDS = ("dispute", "forget", "stop")
_OUTCOMES = ("complete", "rejected")
_STOP_REASONS = (
    "no_such_thread", "already_ended", "owed_to_someone_else", "owed_to_no_one_person",
    "being_delivered",
)


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


# `subject` has no foreign key: an id no claim or thread holds is recorded as rejected too.
MEMORY_OPERATION = sa.Table(
    "memory_operation",
    METADATA,
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("digest", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=True),
    sa.Column(
        "recorded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.PrimaryKeyConstraint("actor", "id", name="pk_memory_operation"),
    sa.CheckConstraint(
        "length(actor) > 0 AND length(unit) > 0 AND length(subject) > 0",
        name="ck_memory_operation_ids",
    ),
    sa.CheckConstraint(
        f"kind IN ({_sql_in(_KINDS)})", name="ck_memory_operation_kind",
    ),
    sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_memory_operation_digest"),
    sa.CheckConstraint(
        f"outcome IN ({_sql_in(_OUTCOMES)})", name="ck_memory_operation_outcome",
    ),
    sa.CheckConstraint(
        f"reason IS NULL OR (kind <> 'stop' AND reason = 'no_such_claim') "
        f"OR (kind = 'stop' AND reason IN ({_sql_in(_STOP_REASONS)}))",
        name="ck_memory_operation_reason",
    ),
    sa.CheckConstraint(
        "(outcome = 'complete' AND reason IS NULL) "
        "OR (outcome = 'rejected' AND reason IS NOT NULL)",
        name="ck_memory_operation_outcome_reason",
    ),
)
