"""The files people uploaded through the public door and no message has taken yet."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0201_file_uploads"
down_revision = "0200_client_sign_ins_ended"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_uploads",
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("key", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("begun_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.Column("media_type", sa.Text),
        sa.Column("size", sa.BigInteger),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("read_sha256", sa.Text),
        sa.Column("read_size", sa.BigInteger),
        sa.PrimaryKeyConstraint("person_id", "key", name="pk_file_uploads"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_file_uploads_sha256"),
        sa.CheckConstraint("(media_type IS NULL) = (size IS NULL)", name="ck_file_uploads_held"),
        sa.CheckConstraint("(width IS NULL) = (height IS NULL)", name="ck_file_uploads_measures"),
        sa.CheckConstraint("(read_sha256 IS NULL) = (read_size IS NULL)",
                           name="ck_file_uploads_read"),
    )
    op.create_index("idx_file_uploads_sha256", "file_uploads", ["sha256"])


def downgrade() -> None:
    op.drop_table("file_uploads")
