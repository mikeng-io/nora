"""Add `recognition_notice`: each recognition notice sent to a room, the people who could view the
room just before, and when the platform confirmed it, which is when they were told."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0186_recognition_notice"
down_revision = "0185_face_recognition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recognition_notice",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("platform", sa.Text, nullable=False),
        sa.Column("conversation_id", sa.Text, nullable=False),
        sa.Column("viewers", pg.ARRAY(sa.Text), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default="open"),
        sa.Column("message_id", sa.BigInteger),
        sa.Column("told_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "length(unit) > 0 AND length(platform) > 0 AND length(conversation_id) > 0 "
            "AND cardinality(viewers) > 0",
            name="ck_recognition_notice_ids",
        ),
        sa.CheckConstraint(
            "state IN ('open', 'told', 'not_sent')", name="ck_recognition_notice_state",
        ),
        sa.CheckConstraint(
            "(state = 'told') = (told_at IS NOT NULL) "
            "AND (told_at IS NULL OR (message_id IS NOT NULL AND told_at >= read_at))",
            name="ck_recognition_notice_told",
        ),
    )
    op.create_index("idx_recognition_notice_unit", "recognition_notice", ["unit", "read_at"])


def downgrade() -> None:
    op.drop_index("idx_recognition_notice_unit", table_name="recognition_notice")
    op.drop_table("recognition_notice")
