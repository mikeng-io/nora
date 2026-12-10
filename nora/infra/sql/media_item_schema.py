"""A visual attachment's sighting: the scoped graph item a message carries.

Bytes stay in custody, so identical bytes in two rooms are independent items,
each owned by its message's cascade. The rows are derived
(`nora.infra.sql.media_items`); registration planes attach with the graph's.
"""

import sqlalchemy as sa


def media_item_table(metadata: sa.MetaData) -> sa.Table:
    table = sa.Table(
        "media_item",
        metadata,
        sa.Column(
            "message_id", sa.Integer,
            sa.ForeignKey("messages.id", name="media_item_message_id_fkey", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("media_type", sa.Text, nullable=False, server_default=""),
        sa.Column("size", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("filename", sa.Text),
        sa.Column("role", sa.Text, nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("message_id", "sha256", name="pk_media_item"),
        sa.CheckConstraint(
            "split_part(media_type, '/', 1) IN ('image', 'video')",
            name="ck_media_item_visual",
        ),
    )
    sa.Index("idx_media_item_digest", table.c.sha256)
    sa.Index("idx_media_item_message", table.c.message_id)
    return table
