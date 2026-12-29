"""Social feed observation, polling, engagement count, perception, and blob tombstone tables."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA
from nora.infra.sql.schema_helpers import recorded_at

# Preserve what the network showed separately from subsequent readings.
SOCIAL_ITEM = sa.Table(
    "social_item",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("item_id", sa.Text, nullable=False),
    sa.Column("person", sa.Text, nullable=False),
    sa.Column("account", sa.Text, nullable=False),
    sa.Column("source_kind", sa.Text, nullable=False),
    sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True)),
    sa.Column("caption", sa.Text),
    sa.Column("alt_text", sa.Text),
    sa.Column("location", sa.Text),
    sa.Column("tagged", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("mentioned", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("media_ref", sa.Text),
    sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("collab", sa.Boolean, nullable=False, server_default=sa.text("false")),
    recorded_at(),
    # The read that recorded it, so a `social` stimulus waits for that read's items alone.
    # NULL on rows recorded without one.
    sa.Column("read_id", pg.UUID(as_uuid=False)),
    sa.CheckConstraint(
        "source_kind IN ('story_frame', 'post', 'reel', 'thread_post')", name="ck_social_item_kind",
    ),
    sa.CheckConstraint("origin IN ('poll', 'backfill')", name="ck_social_item_origin"),
    sa.CheckConstraint(
        "source_kind <> 'story_frame' OR expires_at IS NOT NULL",
        name="ck_social_item_story_frame_expires",
    ),
    sa.CheckConstraint("length(btrim(item_id)) > 0", name="ck_social_item_has_an_id"),
)
IDX_SOCIAL_ITEM_PERSON = sa.Index(
    "idx_social_item_person", SOCIAL_ITEM.c.network, SOCIAL_ITEM.c.person,
    SOCIAL_ITEM.c.taken_at,
)
IDX_SOCIAL_ITEM_READ = sa.Index("idx_social_item_read", SOCIAL_ITEM.c.read_id)

SOCIAL_POLL = sa.Table(
    "social_poll",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("person", sa.Text, nullable=False),
    sa.Column("stage", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("latest_reel_media", sa.BigInteger),
    sa.Column("media_count", sa.Integer),
    sa.Column("total_clips_count", sa.Integer),
    sa.Column("advanced_marker", sa.Boolean, nullable=False, server_default=sa.text("false")),
    sa.Column("advanced_counts", sa.Boolean, nullable=False, server_default=sa.text("false")),
    sa.Column("latency_ms", sa.Integer),
    recorded_at(),
    # A back-fill page's next cursor (null: the walk ended there).
    sa.Column("cursor", sa.Text),
    sa.Column("end_reason", sa.Text),
    sa.CheckConstraint(
        "stage IN ('probe', 'story', 'items', 'item', 'backfill', 'relist', 'recount')",
        name="ck_social_poll_stage",
    ),
    sa.CheckConstraint(
        "outcome IN ('unchanged', 'story_due', 'items_due', 'partial', 'count_fell', "
        "'read_ok', 'halted', 'backed_off', 'error', 'abandoned', 'unavailable')",
        name="ck_social_poll_outcome",
    ),
)
IDX_SOCIAL_POLL_PERSON = sa.Index(
    "idx_social_poll_person", SOCIAL_POLL.c.network, SOCIAL_POLL.c.person,
    SOCIAL_POLL.c.recorded_at,
)

SOCIAL_ITEM_STATE = sa.Table(
    "social_item_state",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("item_id", sa.Text, nullable=False),
    sa.Column("source_state", sa.Text, nullable=False),
    sa.Column("reason", sa.Text),
    recorded_at(),
    # A NULL place on a place change means removal. Other change kinds never carry a place.
    sa.Column("place", sa.Text),
    sa.CheckConstraint(
        "source_state IN ('gone', 'hidden', 'place')", name="ck_social_item_state_state",
    ),
    sa.CheckConstraint(
        "place IS NULL OR source_state = 'place'", name="ck_social_item_state_place",
    ),
)
IDX_SOCIAL_ITEM_STATE_ITEM = sa.Index(
    "idx_social_item_state_item", SOCIAL_ITEM_STATE.c.network, SOCIAL_ITEM_STATE.c.item_id,
    SOCIAL_ITEM_STATE.c.recorded_at,
)

# Append changed grid counts so earlier engagement remains observable.
SOCIAL_ITEM_COUNT = sa.Table(
    "social_item_count",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("item_id", sa.Text, nullable=False),
    sa.Column("likes", sa.BigInteger),
    sa.Column("comments", sa.BigInteger),
    sa.Column("reposts", sa.BigInteger),
    sa.Column("likes_hidden", sa.Boolean, nullable=False),
    sa.Column("read_id", pg.UUID(as_uuid=False)),
    recorded_at(),
    sa.CheckConstraint(
        "likes IS NULL OR NOT likes_hidden", name="ck_social_item_count_hidden",
    ),
)
IDX_SOCIAL_ITEM_COUNT_ITEM = sa.Index(
    "idx_social_item_count_item", SOCIAL_ITEM_COUNT.c.network, SOCIAL_ITEM_COUNT.c.item_id,
    SOCIAL_ITEM_COUNT.c.recorded_at,
)

# Keep each perception attempt so unavailable media cannot look like an empty reading.
SOCIAL_PERCEPTION = sa.Table(
    "social_perception",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("item_id", sa.Text, nullable=False),
    sa.Column("person", sa.Text, nullable=False),
    sa.Column("units", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("calls", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("reason", sa.Text),
    sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    recorded_at(),
    # What looking for faces found, whoever they were; null where nobody looked.
    sa.Column("faces", sa.Text),
    sa.CheckConstraint(
        "faces IN ('found', 'nothing_found', 'unavailable')", name="ck_social_perception_faces",
    ),
    sa.CheckConstraint("origin IN ('poll', 'backfill')", name="ck_social_perception_origin"),
    sa.CheckConstraint(
        "outcome IN ('ok', 'nothing_found', 'unavailable', 'failed', 'capped')",
        name="ck_social_perception_outcome",
    ),
    sa.CheckConstraint("calls >= 0", name="ck_social_perception_calls"),
)
IDX_SOCIAL_PERCEPTION_ITEM = sa.Index(
    "idx_social_perception_item", SOCIAL_PERCEPTION.c.network,
    SOCIAL_PERCEPTION.c.item_id, SOCIAL_PERCEPTION.c.at,
)
IDX_SOCIAL_PERCEPTION_AT = sa.Index("idx_social_perception_at", SOCIAL_PERCEPTION.c.at)

# Preserve deletion evidence after the underlying bytes disappear.
BLOB_TOMBSTONE = sa.Table(
    "blob_tombstone",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    recorded_at(),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_blob_tombstone_sha256"),
    sa.CheckConstraint("kind IN ('story_frame')", name="ck_blob_tombstone_kind"),
    sa.CheckConstraint(
        "reason IN ('embedded', 'hard_limit')", name="ck_blob_tombstone_reason",
    ),
)
IDX_BLOB_TOMBSTONE_SHA = sa.Index(
    "idx_blob_tombstone_sha", BLOB_TOMBSTONE.c.sha256, BLOB_TOMBSTONE.c.recorded_at,
)
