"""The small copies of held pictures and videos, and the clean films of videos, each one row per
original (media's)."""

from __future__ import annotations

import sqlalchemy as sa

from nora.infra.sql.metadata import METADATA

# `kept` may be shown. `going` names bytes being written or deleted, so a stop in between leaves
# none unnamed. `failed` could not be made. A row holds no unit: whoever may read the original may.
SMALL_COPY = sa.Table(
    "small_copy",
    METADATA,
    sa.Column("original_sha256", sa.Text, primary_key=True),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("small_sha256", sa.Text),
    sa.Column("width", sa.Integer),
    sa.Column("height", sa.Integer),
    # The original's own, as it is shown upright.
    sa.Column("original_width", sa.Integer),
    sa.Column("original_height", sa.Integer),
    sa.Column("seconds", sa.Float),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "tried_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.CheckConstraint("state IN ('kept', 'going', 'failed')", name="ck_small_copy_state"),
    sa.CheckConstraint(
        "original_sha256 ~ '^[0-9a-f]{64}$' "
        "AND (small_sha256 IS NULL OR small_sha256 ~ '^[0-9a-f]{64}$')",
        name="ck_small_copy_sha256",
    ),
    sa.CheckConstraint(
        "(state = 'failed') = (small_sha256 IS NULL)", name="ck_small_copy_names_its_bytes",
    ),
    sa.CheckConstraint(
        "small_sha256 IS NULL OR (width > 0 AND height > 0 "
        "AND original_width > 0 AND original_height > 0)",
        name="ck_small_copy_measured",
    ),
    sa.CheckConstraint("attempts >= 0", name="ck_small_copy_attempts"),
)

IDX_SMALL_COPY_SMALL = sa.Index("idx_small_copy_small", SMALL_COPY.c.small_sha256)

# The states are those of `small_copy`. Only videos that a shared room shows have a row.
CLEAN_FILM = sa.Table(
    "clean_film",
    METADATA,
    sa.Column("original_sha256", sa.Text, primary_key=True),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("film_sha256", sa.Text),
    sa.Column("size", sa.BigInteger),
    # As it is seen, upright.
    sa.Column("width", sa.Integer),
    sa.Column("height", sa.Integer),
    sa.Column("seconds", sa.Float),
    sa.Column("codecs", sa.Text),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "tried_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.CheckConstraint("state IN ('kept', 'going', 'failed')", name="ck_clean_film_state"),
    sa.CheckConstraint(
        "original_sha256 ~ '^[0-9a-f]{64}$' "
        "AND (film_sha256 IS NULL OR film_sha256 ~ '^[0-9a-f]{64}$')",
        name="ck_clean_film_sha256",
    ),
    sa.CheckConstraint(
        "(state = 'failed') = (film_sha256 IS NULL)", name="ck_clean_film_names_its_bytes",
    ),
    sa.CheckConstraint(
        "film_sha256 IS NULL OR (size > 0 AND width > 0 AND height > 0 AND seconds >= 0 "
        "AND codecs <> '')",
        name="ck_clean_film_described",
    ),
    sa.CheckConstraint("attempts >= 0", name="ck_clean_film_attempts"),
)

IDX_CLEAN_FILM_FILM = sa.Index("idx_clean_film_film", CLEAN_FILM.c.film_sha256)
