"""What a watch recorded, and what it last read."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg


def watch_result_table(metadata: sa.MetaData) -> sa.Table:
    return sa.Table(
        "watch_result", metadata,
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("watch_edge", sa.Text, nullable=False),
        sa.Column("content_hash", sa.Text, nullable=False),
        # A record-less source (a page) leaves both NULL; a record always names its `kind`.
        sa.Column("record_key", sa.Text),
        sa.Column("record", pg.JSONB(none_as_null=True)),
        # The same key's record at the read before, so a trigger fires only when a record starts
        # to match; NULL for a key not read before.
        sa.Column("prior", pg.JSONB(none_as_null=True)),
        sa.CheckConstraint(
            "(record_key IS NULL) = (record IS NULL)"
            " AND (record IS NULL OR (jsonb_typeof(record) = 'object' AND record ? 'kind'))",
            name="ck_watch_result_record",
        ),
    )


def watch_read_table(metadata: sa.MetaData) -> sa.Table:
    """A watch's last read, per record key ('' for the whole read): the baseline the next read
    is compared with. State, not an item: the first read writes only this."""
    return sa.Table(
        "watch_read", metadata,
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("watch_edge", sa.Text, nullable=False),
        sa.Column("record_key", sa.Text, nullable=False),
        sa.Column("content_hash", sa.Text, nullable=False),
        # The record as last read, kept as the next change's prior; NULL for a whole read.
        sa.Column("record", pg.JSONB(none_as_null=True)),
        sa.PrimaryKeyConstraint("unit", "watch_edge", "record_key", name="pk_watch_read"),
        sa.ForeignKeyConstraint(
            ["watch_edge", "unit"], ["edge.id", "edge.unit"], name="fk_watch_read_edge",
            ondelete="CASCADE",
        ),
    )
