"""Add append-only `document_operation` table keyed per actor for idempotent document changes."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0173_document_operation"
down_revision = "0172_access_statement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_operation",
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("subject", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("digest", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("revision", sa.Integer, nullable=True),
        sa.Column("state", sa.Text, nullable=True),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("actor", "id", name="pk_document_operation"),
        sa.CheckConstraint("length(actor) > 0", name="ck_document_operation_actor"),
        sa.CheckConstraint(
            "kind IN ('publish', 'revise', 'restore', 'archive', 'delete')",
            name="ck_document_operation_kind",
        ),
        sa.CheckConstraint(
            "digest ~ '^[0-9a-f]{64}$'",
            name="ck_document_operation_digest",
        ),
        sa.CheckConstraint(
            "outcome IN ('complete', 'rejected')",
            name="ck_document_operation_outcome",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason IN ("
            "'no_such_document', 'stale_revision', 'not_active', "
            "'already_current', 'no_such_revision', 'invalid_document')",
            name="ck_document_operation_reason",
        ),
        sa.CheckConstraint(
            "(outcome = 'complete' AND reason IS NULL) "
            "OR (outcome = 'rejected' AND reason IS NOT NULL)",
            name="ck_document_operation_outcome_reason",
        ),
        sa.CheckConstraint(
            "revision IS NULL OR revision >= 1",
            name="ck_document_operation_revision",
        ),
        sa.CheckConstraint(
            "state IS NULL OR state IN ('active', 'archived', 'deleted')",
            name="ck_document_operation_state",
        ),
    )


def downgrade() -> None:
    op.drop_table("document_operation")
