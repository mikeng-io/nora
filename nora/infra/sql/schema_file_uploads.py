"""The files people uploaded through the public door and no message has taken yet."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

#: How long a file waits for the message that takes it.
KEPT = sa.text("interval '1 day'")

#: `media_type` and `size` are null until the bytes are held.
FILE_UPLOADS = sa.Table(
    "file_uploads",
    METADATA,
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("key", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column("begun_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Column("media_type", sa.Text),
    sa.Column("size", sa.BigInteger),
    sa.Column("width", sa.Integer),
    sa.Column("height", sa.Integer),
    sa.PrimaryKeyConstraint("person_id", "key", name="pk_file_uploads"),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_file_uploads_sha256"),
    sa.CheckConstraint("(media_type IS NULL) = (size IS NULL)", name="ck_file_uploads_held"),
    sa.CheckConstraint("(width IS NULL) = (height IS NULL)", name="ck_file_uploads_measures"),
)

IDX_FILE_UPLOADS_SHA256 = sa.Index("idx_file_uploads_sha256", FILE_UPLOADS.c.sha256)
