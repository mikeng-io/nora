"""Add append-only `memory_operation`: one record per person's `intake` dispute or forget."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0175_memory_operation"
down_revision = "0174_document_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "memory_operation",
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("digest", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("current", sa.Text, nullable=True),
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
            "kind IN ('dispute', 'forget')", name="ck_memory_operation_kind",
        ),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_memory_operation_digest"),
        sa.CheckConstraint(
            "outcome IN ('complete', 'rejected')", name="ck_memory_operation_outcome",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason IN ('no_such_claim', 'stale_claim')",
            name="ck_memory_operation_reason",
        ),
        sa.CheckConstraint(
            "(outcome = 'complete' AND reason IS NULL) "
            "OR (outcome = 'rejected' AND reason IS NOT NULL)",
            name="ck_memory_operation_outcome_reason",
        ),
        sa.CheckConstraint(
            "(reason IS NOT DISTINCT FROM 'stale_claim') = (current IS NOT NULL)",
            name="ck_memory_operation_current",
        ),
    )


def downgrade() -> None:
    op.drop_table("memory_operation")
