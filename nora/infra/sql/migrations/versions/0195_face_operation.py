"""Add append-only `face_operation`, one record for each time a person says that a face is theirs,
refuses a name or removes a reference, and `learned` to `face_reference`: whether Nora's own
learning bears it out, as it does every one held so far."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0195_face_operation"
down_revision = "0194_small_copy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("face_reference", sa.Column(
        "learned", sa.Boolean, nullable=False, server_default=sa.true()))
    op.create_table(
        "face_operation",
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("turned_off", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("actor", "id", name="pk_face_operation"),
        sa.CheckConstraint(
            "length(actor) > 0 AND length(subject) > 0", name="ck_face_operation_ids",
        ),
        sa.CheckConstraint(
            "kind IN ('name_own_face', 'refuse_name', 'remove_reference')",
            name="ck_face_operation_kind",
        ),
        sa.CheckConstraint(
            "outcome IN ('complete', 'rejected')", name="ck_face_operation_outcome",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason IN ('no_such_mark', 'no_such_medium', 'no_such_reference', "
            "'recognition_off', 'already_named', 'taken_back')",
            name="ck_face_operation_reason",
        ),
        sa.CheckConstraint(
            "(outcome = 'rejected') = (reason IS NOT NULL)",
            name="ck_face_operation_outcome_reason",
        ),
        sa.CheckConstraint(
            "NOT turned_off OR (outcome = 'complete' AND kind = 'remove_reference')",
            name="ck_face_operation_turned_off",
        ),
    )


def downgrade() -> None:
    op.drop_table("face_operation")
    op.drop_column("face_reference", "learned")
