"""Add recognition's tables: `person_consent`, a person's choice to be off or on, and
`face_reference` and `face_refusal`, the faces learned in a unit and the pictures a person kept
out of learning. None has a history trigger: a deleted face must not survive anywhere."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql as pg

revision = "0184_face_recognition"
down_revision = "0183_portal_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "person_consent",
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("consent", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("set_by", sa.Text, nullable=False),
        sa.Column(
            "set_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("person_id", "consent", name="pk_person_consent"),
        sa.CheckConstraint(
            "length(person_id) > 0 AND length(set_by) > 0", name="ck_person_consent_ids",
        ),
        sa.CheckConstraint("consent IN ('recognition')", name="ck_person_consent_consent"),
        sa.CheckConstraint("state IN ('off', 'on')", name="ck_person_consent_state"),
    )
    op.create_table(
        "face_reference",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("vector", VECTOR(128), nullable=False),
        sa.Column("matcher", sa.Text, nullable=False),
        sa.Column("picture_sha256", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("source_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quality", pg.JSONB, nullable=False),
        sa.Column("confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "length(unit) > 0 AND length(person_id) > 0 AND length(matcher) > 0 "
            "AND length(source) > 0",
            name="ck_face_reference_ids",
        ),
        sa.CheckConstraint(
            "picture_sha256 ~ '^[0-9a-f]{64}$'", name="ck_face_reference_picture",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(quality) = 'object'", name="ck_face_reference_quality",
        ),
    )
    op.create_index("idx_face_reference_unit_person", "face_reference", ["unit", "person_id"])
    op.create_index("idx_face_reference_person", "face_reference", ["person_id"])
    op.create_table(
        "face_refusal",
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("picture_sha256", sa.Text, nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("person_id", "picture_sha256", name="pk_face_refusal"),
        sa.CheckConstraint("length(person_id) > 0", name="ck_face_refusal_person"),
        sa.CheckConstraint(
            "picture_sha256 ~ '^[0-9a-f]{64}$'", name="ck_face_refusal_picture",
        ),
    )


def downgrade() -> None:
    op.drop_table("face_refusal")
    op.drop_index("idx_face_reference_person", table_name="face_reference")
    op.drop_index("idx_face_reference_unit_person", table_name="face_reference")
    op.drop_table("face_reference")
    op.drop_table("person_consent")
