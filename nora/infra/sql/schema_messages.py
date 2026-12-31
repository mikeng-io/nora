"""Message record tables and their indexes: messages, edits, reactions, and deletions."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA
from nora.infra.sql.schema_helpers import recorded_at

MESSAGES = sa.Table(
    "messages",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("conversation_type", sa.Text, nullable=False),
    sa.Column("sender_id", sa.Text, nullable=False),
    sa.Column("sender_name", sa.Text),
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("body", sa.Text),
    sa.Column("is_nora", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "delivery_status", sa.Text, nullable=False, server_default=sa.text("'pending'")
    ),
    sa.Column("raw_json", sa.Text),
    sa.Column(
        "created_at",
        sa.Text,
        nullable=False,
        server_default=sa.text("now()::text"),
    ),
    # Freeze identity resolution at ingest. NULL means the sender was unresolved then.
    sa.Column("person_id", sa.Text),
    # Signal's quote ID is a timestamp. NULL leaves the message unthreaded.
    sa.Column("quoted_ts", sa.BigInteger),
    # Keep the attachment list on the message so pruning removes both. NULL means no
    # bytes held, including failed copies. The body preserves missing attachments.
    sa.Column("media_json", sa.Text),
    # Capture recognized provider handles at ingest so later reads need not reinterpret the body.
    sa.Column("external_files_json", sa.Text),
    # Preserve the platform handle for edits, quotes and reactions. Signal uses author
    # and timestamp instead.
    sa.Column("platform_message_id", sa.Text),
    # A single send can produce multiple independently addressable posts.
    sa.Column("platform_message_ids_json", pg.JSONB),
    # Retain sorted platform IDs so unresolved mentions remain attributable. NULL on a row
    # stored before the column existed.
    sa.Column("mentions_json", sa.Text),
    # Freeze resolved people separately because identity mappings can change after ingest.
    sa.Column("mention_persons_json", sa.Text),
    # Epoch milliseconds of first withdrawal. Keep the row for history while excluding
    # it from visible reads.
    sa.Column("hidden_at", sa.BigInteger, nullable=True),
    # The canonical person who held a direct line's address when it was written; NULL on a
    # group line and on a direct line whose holder was unknown, which no person then reads.
    sa.Column("direct_owner", sa.Text, nullable=True),
    # Whether it is nothing but what a person typed in a group (`record_insert.typed`).
    sa.Column("typed_words", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.CheckConstraint("conversation_type IN ('group','dm')"),
    # An uncertain send may have landed and cannot safely be retried.
    sa.CheckConstraint(
        "delivery_status IN ('pending','sent','failed','uncertain','withheld')",
        name="ck_messages_delivery_status", postgresql_not_valid=True),
)

#: An edit names its target by the platform's handle, within one room.
IDX_MESSAGES_CONV_PLATFORM_ID = sa.Index(
    "idx_messages_conv_platform_message_id",
    MESSAGES.c.conversation_id, MESSAGES.c.platform_message_id,
)

# Append revisions so replay can reconstruct the message as it appeared at a cutoff.
MESSAGE_EDIT = sa.Table(
    "message_edit",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column(
        "message_id", sa.Integer,
        sa.ForeignKey("messages.id", name="message_edit_message_id_fkey",
                      ondelete="CASCADE"),
        nullable=False,
    ),
    # The platform's edit time, ms: the clock `edited` renders an age from.
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("body", sa.Text),
    # The edit's own envelope. The row it edits keeps its own `raw_json`, which
    # is what a reply or a reaction reads the platform handle from.
    sa.Column("raw_json", sa.Text),
    sa.Column("mentions_json", sa.Text),
    # The edit's mentions resolved to person ids, as on `messages`; NULL when
    # this edit could not carry mentions, and the projector keeps the row's own edges then.
    sa.Column("mention_persons_json", sa.Text),
    sa.Column(
        "created_at", sa.Text, nullable=False,
        server_default=sa.text("now()::text"),
    ),
    recorded_at(),
    # As on `messages`, of this wording.
    sa.Column("typed_words", sa.Boolean, nullable=False, server_default=sa.false()),
)

#: The fold's read: the newest edit of each message. Ascending on purpose —
#: Postgres scans it backwards for `ts DESC`, and a plain index keeps it out of
#: `env.py`'s DESC-expression exclusion list.
IDX_MESSAGE_EDIT_MESSAGE_TS = sa.Index(
    "idx_message_edit_message_ts", MESSAGE_EDIT.c.message_id, MESSAGE_EDIT.c.ts,
)

# Store reactions and deletions as events so later changes cannot leak into earlier windows.
MESSAGE_REACTION = sa.Table(
    "message_reaction",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column(
        "message_id", sa.Integer,
        sa.ForeignKey("messages.id", name="message_reaction_message_id_fkey",
                      ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("sender_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text),
    sa.Column("emoji", sa.Text, nullable=False),
    sa.Column("removed", sa.Integer, nullable=False, server_default=sa.text("0")),
    # The platform's time for the reaction, ms (arrival when it gives none).
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("raw_json", sa.Text),
    sa.Column(
        "created_at", sa.Text, nullable=False,
        server_default=sa.text("now()::text"),
    ),
)

IDX_MESSAGE_REACTION_MESSAGE = sa.Index(
    "idx_message_reaction_message", MESSAGE_REACTION.c.message_id,
)

MESSAGE_DELETE = sa.Table(
    "message_delete",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column(
        "message_id", sa.Integer,
        sa.ForeignKey("messages.id", name="message_delete_message_id_fkey",
                      ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("sender_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text),
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("raw_json", sa.Text),
    sa.Column(
        "created_at", sa.Text, nullable=False,
        server_default=sa.text("now()::text"),
    ),
)

IDX_MESSAGE_DELETE_MESSAGE = sa.Index("idx_message_delete_message", MESSAGE_DELETE.c.message_id)

# Declare after the table because the descending expression needs its column object.
IDX_CONV_TS = sa.Index("idx_messages_conv_ts", MESSAGES.c.conversation_id, sa.text("ts DESC"))
IDX_IS_NORA = sa.Index("idx_messages_is_nora", MESSAGES.c.is_nora)
#: What a room is, read by the member authority: one probe per conversation and kind.
IDX_MESSAGES_ROOM_KIND = sa.Index(
    "idx_messages_room_kind",
    MESSAGES.c.conversation_id, MESSAGES.c.platform, MESSAGES.c.conversation_type,
)
IDX_MESSAGES_DIRECT_OWNER = sa.Index(
    "idx_messages_direct_owner", MESSAGES.c.direct_owner, MESSAGES.c.ts, MESSAGES.c.id,
    postgresql_where=MESSAGES.c.direct_owner.is_not(None),
)
IDX_MESSAGES_UNOWNED_DIRECT = sa.Index(
    "idx_messages_unowned_direct", MESSAGES.c.person_id,
    postgresql_where=sa.text("conversation_type = 'dm' AND direct_owner IS NULL"),
)
#: A portal line's handle is its operation's identity: one line per operation and room.
UQ_MESSAGES_PORTAL_OPERATION = sa.Index(
    "uq_messages_portal_operation",
    MESSAGES.c.platform, MESSAGES.c.conversation_id, MESSAGES.c.platform_message_id,
    unique=True, postgresql_where=sa.text("platform = 'portal'"),
)

# Trigrams support substring search without relying on word boundaries.
IDX_MESSAGES_BODY_TRGM = sa.Index(
    "idx_messages_body_trgm", MESSAGES.c.body,
    postgresql_using="gin", postgresql_ops={"body": "gin_trgm_ops"},
)

# Match the lag query's conversation equality followed by the row ID range.
IDX_MESSAGES_DREAM_LAG = sa.Index(
    "idx_messages_dream_lag",
    MESSAGES.c.conversation_id,
    MESSAGES.c.id,
    postgresql_where=MESSAGES.c.is_nora == 0,
)
