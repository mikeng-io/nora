"""PostgreSQL table metadata. Epoch milliseconds overflow INT4, so timestamps need
INT8 even when row IDs fit INT4. BY DEFAULT identity permits explicit IDs on bulk
load. Reseed the sequence above the imported maximum. Cast now() to text for text
columns. Keep expression indexes and triggers aligned with migrations because
Alembic cannot compare them all."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

# Use the domain's closed vocabularies for SQL checks so writers and storage reject the
# same unknown values.
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql as pg

from nora.domain.browser_tasks import TAB_STATUSES as BROWSER_TAB_STATUSES
from nora.domain.computer_events import ACTORS as COMPUTER_ACTORS
from nora.domain.computer_events import CALL_PATHS as COMPUTER_CALL_PATHS
from nora.domain.computer_events import DREAMER_ACTOR_PREFIX
from nora.domain.computer_events import PHASES as COMPUTER_PHASES
from nora.domain.computer_exports import DESTINATIONS as COMPUTER_EXPORT_DESTINATIONS
from nora.domain.computer_sessions import EXPIRY_REASONS as COMPUTER_EXPIRY_REASONS
from nora.domain.computer_sessions import STORED_STATUSES as COMPUTER_SESSION_STATUSES
from nora.domain.computer_tasks import (
    TASK_KINDS as COMPUTER_TASK_KINDS,
)
from nora.domain.computer_tasks import (
    TASK_STATUSES as COMPUTER_TASK_STATUSES,
)
from nora.domain.decision_log import REASON_MAX_CHARS, VERDICTS, WRITERS
from nora.domain.facts import (
    FACT_PREDICATE_CEILING_CHARS,
    FACT_TERM_CEILING_CHARS,
)
from nora.domain.lineage import CONFIDENCES, REASONING_MODES
from nora.domain.memory_index import EMBED_INPUTS as MEMORY_EMBED_INPUTS
from nora.domain.memory_index import EMBEDDED_KINDS as MEMORY_EMBEDDED_KINDS
from nora.domain.memory_index import HUB_KINDS as MEMORY_HUB_KINDS
from nora.domain.memory_index import NODE_KINDS as MEMORY_NODE_KINDS
from nora.domain.memory_index import NODE_STATES as MEMORY_NODE_STATES
from nora.domain.memory_index import RELATIONS as MEMORY_RELATIONS
from nora.domain.notes import (
    MERGE_REASON_MAX_CHARS,
    NOTE_BODY_CEILING_CHARS,
    NOTE_MERGE_MODES,
    NOTE_MERGE_OUTCOMES,
)
from nora.domain.standing import (
    STANDING_BODY_CEILING_CHARS,
    WORKING_SET_CEILING_BYTES,
    WORKING_SET_CEILING_ITEMS,
)
from nora.infra.sql.metadata import METADATA as METADATA
from nora.infra.sql.schema_documents import (
    DOCUMENT_OPERATION as DOCUMENT_OPERATION,
)
from nora.infra.sql.schema_documents import (
    DOCUMENT_REVISION as DOCUMENT_REVISION,
)
from nora.infra.sql.schema_documents import (
    DOCUMENT_STATE as DOCUMENT_STATE,
)
from nora.infra.sql.schema_documents import (
    DOCUMENTS as DOCUMENTS,
)
from nora.infra.sql.schema_documents import (
    IDX_DOCUMENT_STATE_LATEST as IDX_DOCUMENT_STATE_LATEST,
)
from nora.infra.sql.schema_documents import (
    IDX_DOCUMENTS_CREATOR as IDX_DOCUMENTS_CREATOR,
)
from nora.infra.sql.schema_documents import (
    IDX_DOCUMENTS_ROOM as IDX_DOCUMENTS_ROOM,
)
from nora.infra.sql.schema_managed import (
    MANAGED_LINK_DECISION as MANAGED_LINK_DECISION,
)
from nora.infra.sql.schema_managed import (
    MANAGED_LINK_DELIVERY as MANAGED_LINK_DELIVERY,
)
from nora.infra.sql.schema_managed import (
    MANAGED_LINK_REQUEST as MANAGED_LINK_REQUEST,
)
from nora.infra.sql.schema_memory_operation import (
    MEMORY_OPERATION as MEMORY_OPERATION,
)

#: Qwen3-VL-Embedding-2B's width, and the leading slice the HNSW index holds
#: (migration 0106 spells both).
EMBEDDING_DIMENSIONS = 2048
EMBEDDING_INDEXED_DIMENSIONS = 256


def _recorded_at() -> sa.Column[Any]:
    """Use insert time because now() is fixed at transaction start."""
    return sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    )


def _derived(table: str, *, per_row: bool) -> list[Any]:
    """Empty lineage limits disclosure to the origin room, per row or per section."""
    shape, shape_empty = ("array", "[]") if per_row else ("object", "{}")
    return [
        sa.Column("reasoning", sa.Text, nullable=True),
        sa.Column("confidence", sa.Text, nullable=True),
        sa.Column("lineage", pg.JSONB, nullable=False,
                  server_default=sa.text(f"'{shape_empty}'::jsonb")),
        sa.Column("exclude_persons", pg.ARRAY(sa.Text), nullable=False,
                  server_default=sa.text("'{}'")),
        # Epoch ms, the clock of the neighbouring written_at/updated_at columns.
        sa.Column("as_of", sa.BigInteger, nullable=True),
        sa.CheckConstraint(
            "reasoning is null or reasoning in "
            f"({', '.join(repr(m) for m in REASONING_MODES)})",
            name=f"{table}_reasoning_is_a_mode_check",
        ),
        sa.CheckConstraint(
            "confidence is null or confidence in "
            f"({', '.join(repr(c) for c in CONFIDENCES)})",
            name=f"{table}_confidence_is_a_level_check",
        ),
        sa.CheckConstraint(
            f"jsonb_typeof(lineage) = '{shape}'",
            name=f"{table}_lineage_shape_check",
        ),
    ]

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
    sa.CheckConstraint("conversation_type IN ('group','dm')"),
    # An uncertain send may have landed and cannot safely be retried.
    sa.CheckConstraint(
        "delivery_status IN ('pending','sent','failed','uncertain')",
        name="ck_messages_delivery_status"),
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
    # The PLATFORM'S edit time, ms — the clock `edited` renders an age from.
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("body", sa.Text),
    # The edit's own envelope. The row it edits keeps its own `raw_json`, which
    # is what a reply or a reaction reads the platform handle from.
    sa.Column("raw_json", sa.Text),
    sa.Column("mentions_json", sa.Text),
    # The edit's mentions resolved to person ids, as on `messages`; NULL when
    # this edit could not carry mentions (`record_insert.edit_mentions_json`'s rule), and
    # the projector keeps the row's own edges then.
    sa.Column("mention_persons_json", sa.Text),
    sa.Column(
        "created_at", sa.Text, nullable=False,
        server_default=sa.text("now()::text"),
    ),
    _recorded_at(),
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
    # The PLATFORM's time for the reaction, ms (arrival when it gives none).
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


# Co-locate raw presence fixes with the Record so analytics can derive stays without
# copying source data.
PRESENCE_FIXES = sa.Table(
    "presence_fixes",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    # The observing unit this collector copy belongs to; NULL is unscoped input,
    # never a graph registration.
    sa.Column("unit", sa.Text),
    # Epoch MILLISECONDS — the position's own timestamp (Life360's unit). BIGINT
    # for the same overflow reason `messages.ts` is.
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("accuracy_m", sa.Float),
    sa.Column("is_driving", sa.Integer),
    sa.Column("battery", sa.Float),
    sa.Column("address", sa.Text),
    # Life360's own reported ground speed, km/h, converted from wire m/s at
    # parse time; the wire's `-1` "unknown" sentinel is already `None` by the
    # time it reaches here (`nora.infra.life360.members._speed_kmh`).
    sa.Column("speed_kmh", sa.Float),
    sa.Column("wire_state", sa.Text, nullable=False),
    # Epoch MILLISECONDS: when Nora wrote this row, distinct from `ts`. Kept
    # separate because a stationary phone holds one fix for many minutes — `ts`
    # is the age of the POSITION, `recorded_at` the age of the OBSERVATION.
    sa.Column("recorded_at", sa.BigInteger, nullable=False),
)

# Alembic cannot compare the descending expression. Keep the newest fix first within
# each circle and person.
IDX_PRESENCE_MEMBER_TS = sa.Index(
    "idx_presence_member_ts",
    PRESENCE_FIXES.c.circle_id,
    PRESENCE_FIXES.c.person_id,
    sa.text("ts DESC"),
)

# Named household landmarks are independent of inferred stays.
PRESENCE_PLACES = sa.Table(
    "presence_places",
    METADATA,
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("place_id", sa.Text, nullable=False),
    sa.Column("name", sa.Text),
    sa.Column("lat", sa.Float),
    sa.Column("lng", sa.Float),
    sa.Column("radius_m", sa.Float),
    # Life360 wire address (address1/address2 joined) — falls back to null, never fabricated.
    sa.Column("address", sa.Text),
    # Epoch MILLISECONDS: when Nora last saw this place on the wire.
    sa.Column("updated_ms", sa.BigInteger, nullable=False),
)


# Track derivation progress separately so rebuilding stays and places never mutates source fixes.
PRESENCE_STAYS = sa.Table(
    "presence_stays",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    # The stable key: person_id is mutable (a rename splits one person) and is kept as observed.
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("started_ts", sa.BigInteger, nullable=False),
    sa.Column("ended_ts", sa.BigInteger, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("fix_count", sa.Integer, nullable=False),
    sa.Column("place_id", sa.Integer, nullable=True),
    # The mode Life360 address of the stay's fixes (`Stay.address`), kept so a place's name is a
    # function of its stays, not of the one cycle that saw their fixes.
    sa.Column("address", sa.Text, nullable=True),
    # The build that computed this row, the lineage it rests on (one person's
    # fixes, `[["presence", <subject>, null]]`) and system time.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    _recorded_at(),
)

# Keep descending order within each subject for the latest stay lookup.
IDX_PRESENCE_STAYS_SUBJECT_TS = sa.Index(
    "idx_presence_stays_subject_ts",
    PRESENCE_STAYS.c.subject_id,
    sa.text("started_ts DESC"),
)

PRESENCE_DERIVED_PLACES = sa.Table(
    "presence_derived_places",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("source_kind", sa.Text, nullable=False),
    sa.Column("place_confidence", sa.Float, nullable=False),
    sa.Column("label", sa.Text, nullable=True),
    sa.Column("saved_place_id", sa.Text, nullable=True),
    sa.Column("first_seen_ts", sa.BigInteger, nullable=False),
    sa.Column("last_seen_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    _recorded_at(),
    sa.CheckConstraint(
        "source_kind IN ('home','work','unlabeled')", name="ck_derived_places_kind"
    ),
)

IDX_PRESENCE_DERIVED_PLACES_SUBJECT_KIND = sa.Index(
    "idx_presence_derived_places_subject_kind",
    PRESENCE_DERIVED_PLACES.c.subject_id,
    PRESENCE_DERIVED_PLACES.c.source_kind,
)

# Key occupancy and rhythm by derived place so observations share a stable spatial identity.
PRESENCE_OCCUPANCY = sa.Table(
    "presence_occupancy",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("place_id", sa.Integer, nullable=False),
    # 0..167, Monday 00:00 local = 0; Asia/Hong_Kong has no DST, so a flat day step is safe.
    sa.Column("hour_of_week", sa.Integer, nullable=False),
    sa.Column("dwell_ms", sa.BigInteger, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    _recorded_at(),
    sa.UniqueConstraint(
        "subject_id", "place_id", "hour_of_week", name="uq_occupancy_bin"
    ),
    sa.CheckConstraint(
        "hour_of_week >= 0 AND hour_of_week < 168", name="ck_occupancy_how"
    ),
)

# Replace the whole rhythm on recomputation so obsolete bins cannot survive.
PRESENCE_PLACE_RHYTHM = sa.Table(
    "presence_place_rhythm",
    METADATA,
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("place_id", sa.Integer, primary_key=True),
    # Circular mean, LOCAL time-of-day in minutes (0..1439.999) — an arithmetic mean of 23:50 and
    # 00:10 is nonsense (12:00); the circular mean of those two is correctly ~00:00.
    sa.Column("mean_arrival_minute", sa.Float, nullable=True),
    sa.Column("mean_departure_minute", sa.Float, nullable=True),
    sa.Column("duration_median_ms", sa.BigInteger, nullable=True),
    sa.Column("duration_mad_ms", sa.BigInteger, nullable=True),
    sa.Column("sample_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    _recorded_at(),
)

# Keep individual journeys distinct from recurring corridors and their speed summaries.
PRESENCE_TRIPS = sa.Table(
    "presence_trips",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("started_ts", sa.BigInteger, nullable=False),
    sa.Column("ended_ts", sa.BigInteger, nullable=False),
    sa.Column("distance_m", sa.Float, nullable=False),
    sa.Column("avg_speed_kmh", sa.Float, nullable=False),
    sa.Column("fix_count", sa.Integer, nullable=False),
    # The trip's own road sequence, so an unlinked trip is re-clustered against later trips and a
    # corridor can accumulate. [] means no address; NULL only on a row from before 0020.
    sa.Column("sequence", pg.JSONB, nullable=True),
    # NULL marks an unclustered trip eligible for a later pass.
    sa.Column("corridor_id", sa.Integer, nullable=True),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    _recorded_at(),
)

IDX_PRESENCE_TRIPS_SUBJECT_STARTED = sa.Index(
    "idx_presence_trips_subject_started",
    PRESENCE_TRIPS.c.subject_id, sa.text("started_ts DESC"),
)

# Store a representative address sequence for matching new trips to a named corridor.
PRESENCE_CORRIDORS = sa.Table(
    "presence_corridors",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("sequence", pg.JSONB, nullable=False),
    sa.Column("sample_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("first_seen_ts", sa.BigInteger, nullable=False),
    sa.Column("last_seen_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    _recorded_at(),
)

IDX_PRESENCE_CORRIDORS_SUBJECT = sa.Index(
    "idx_presence_corridors_subject", PRESENCE_CORRIDORS.c.subject_id,
)

# Every reader of the presence Rollup reads ONE build (the current one, or the
# one a run writes), so each is scoped by `(build_id, subject_id)` first.
IDX_PRESENCE_STAYS_BUILD_SUBJECT = sa.Index(
    "idx_presence_stays_build_subject",
    PRESENCE_STAYS.c.build_id, PRESENCE_STAYS.c.subject_id, PRESENCE_STAYS.c.started_ts,
)
IDX_PRESENCE_TRIPS_BUILD_SUBJECT = sa.Index(
    "idx_presence_trips_build_subject",
    PRESENCE_TRIPS.c.build_id, PRESENCE_TRIPS.c.subject_id, PRESENCE_TRIPS.c.started_ts,
)
# Registration copies a derived place or corridor per unit and repoints its children by link.
IDX_PRESENCE_STAYS_PLACE = sa.Index("idx_presence_stays_place", PRESENCE_STAYS.c.place_id)
IDX_PRESENCE_TRIPS_CORRIDOR = sa.Index("idx_presence_trips_corridor", PRESENCE_TRIPS.c.corridor_id)
IDX_PRESENCE_DERIVED_PLACES_BUILD_SUBJECT = sa.Index(
    "idx_presence_derived_places_build_subject",
    PRESENCE_DERIVED_PLACES.c.build_id, PRESENCE_DERIVED_PLACES.c.subject_id,
)
IDX_PRESENCE_CORRIDORS_BUILD_SUBJECT = sa.Index(
    "idx_presence_corridors_build_subject",
    PRESENCE_CORRIDORS.c.build_id, PRESENCE_CORRIDORS.c.subject_id,
)

# Retain existing rows without an active writer.
PRESENCE_CORRIDOR_SPEED = sa.Table(
    "presence_corridor_speed",
    METADATA,
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("corridor_id", sa.Integer, primary_key=True),
    sa.Column("hour_of_week", sa.Integer, primary_key=True),
    sa.Column("p50_kmh", sa.Float, nullable=False),
    sa.Column("p90_kmh", sa.Float, nullable=False),
    sa.Column("sample_count", sa.Integer, nullable=False),
    sa.Column("updated_ts", sa.BigInteger, nullable=False),
    sa.CheckConstraint(
        "hour_of_week >= 0 AND hour_of_week < 168",
        name="ck_corridor_speed_how",
    ),
)

# Restore-only through `snapshot_at`. Holds the paired fix and cluster cursors.
ANALYTICS_WATERMARK = sa.Table(
    "analytics_watermark",
    METADATA,
    sa.Column("deriver_name", sa.Text, primary_key=True),
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("last_fix_id", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("last_cluster_id", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
)

# --- the Rollup as versioned builds (migration 0071) -----------------------------

# Identify a rollup build by code and parameters so separate derivations remain distinguishable.
ROLLUP_BUILD = sa.Table(
    "rollup_build",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("code_version", sa.Text, nullable=False),
    sa.Column("params_sha256", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("through_ms", sa.BigInteger, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.Column("switched_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_by", sa.BigInteger, nullable=True),
    sa.Column("detail", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.CheckConstraint(
        "status IN ('building', 'current', 'superseded', 'abandoned')",
        name="ck_rollup_build_status",
    ),
)

UQ_ROLLUP_BUILD_CURRENT = sa.Index(
    "uq_rollup_build_current", ROLLUP_BUILD.c.status,
    unique=True, postgresql_where=ROLLUP_BUILD.c.status == "current",
)

# Resume each person's presence fold independently within its build.
ROLLUP_FOLD_STATE = sa.Table(
    "rollup_fold_state",
    METADATA,
    sa.Column("build_id", sa.BigInteger, primary_key=True),
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("pos_recorded_ms", sa.BigInteger, nullable=False),
    sa.Column("pos_rank", sa.Integer, nullable=False),
    sa.Column("pos_id", sa.BigInteger, nullable=False),
    sa.Column("logical_now_ms", sa.BigInteger, nullable=False),
    sa.Column("frontier_ts", sa.BigInteger, nullable=False),
    sa.Column(
        "window_fix_ids", pg.ARRAY(sa.Integer), nullable=False,
        server_default=sa.text("'{}'::integer[]"),
    ),
    sa.Column("tags_sha256", sa.Text, nullable=True),
    sa.Column("open_stay", pg.JSONB, nullable=True),
    sa.Column("late_fixes", sa.Integer, nullable=False, server_default=sa.text("0")),
    _recorded_at(),
)


def _unit_rollup_columns() -> list[sa.Column[Any]]:
    """Share build, unit, lineage and valid time across unit rollups."""
    return [
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("build_id", sa.BigInteger, nullable=False),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("build_lineage", pg.JSONB, nullable=False),
        sa.Column("valid_from_ms", sa.BigInteger, nullable=False),
        sa.Column("valid_to_ms", sa.BigInteger, nullable=False),
        sa.Column("as_of_ms", sa.BigInteger, nullable=False),
        _recorded_at(),
    ]


# Derive co-location from overlapping stays of unit members.
ROLLUP_COLOCATION = sa.Table(
    "rollup_colocation",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("persons", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("place_label", sa.Text, nullable=True),
    sa.Column("saved_place_id", sa.Text, nullable=True),
    sa.Column(
        "at_home_of", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column(
        "homes_unknown", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("stay_count", sa.Integer, nullable=False),
    sa.Column("open", sa.Integer, nullable=False, server_default=sa.text("0")),
)

#: Outing: a co-location of two or more members away from every
#: member's home, proved (no member's home unknown).
ROLLUP_OUTING = sa.Table(
    "rollup_outing",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("persons", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("place_label", sa.Text, nullable=True),
    sa.Column("saved_place_id", sa.Text, nullable=True),
    sa.Column("open", sa.Integer, nullable=False, server_default=sa.text("0")),
    # Use the centre's areas only without a saved place.
    sa.Column("district", sa.Text, nullable=True),
    sa.Column("city", sa.Text, nullable=True),
)

# Group activity by Hong Kong calendar day within each unit.
ROLLUP_DAYBOOK = sa.Table(
    "rollup_daybook",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("local_date", sa.Text, nullable=False),
    sa.Column("stays", pg.JSONB, nullable=False),
    sa.Column("stay_ms", sa.BigInteger, nullable=False),
    sa.Column("home_ms", sa.BigInteger, nullable=False),
    sa.Column("colocation_ms", sa.BigInteger, nullable=False),
    sa.Column(
        "with_persons", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("outings", sa.Integer, nullable=False),
    sa.Column("rooms", pg.JSONB, nullable=False),
    sa.Column("messages", sa.Integer, nullable=False),
    sa.Column("reactions", sa.Integer, nullable=False),
    sa.Column("items_posted", sa.Integer, nullable=True),
)

#: Tie: how much two members of a unit interacted in one ISO week,
#: each direction apart. `person_a < person_b`.
ROLLUP_TIE = sa.Table(
    "rollup_tie",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("person_a", sa.Text, nullable=False),
    sa.Column("person_b", sa.Text, nullable=False),
    sa.Column("iso_week", sa.Text, nullable=False),
    sa.Column("replies_ab", sa.Integer, nullable=False),
    sa.Column("replies_ba", sa.Integer, nullable=False),
    sa.Column("mentions_ab", sa.Integer, nullable=False),
    sa.Column("mentions_ba", sa.Integer, nullable=False),
    sa.Column("reactions_ab", sa.Integer, nullable=False),
    sa.Column("reactions_ba", sa.Integer, nullable=False),
    sa.Column("colocation_ms", sa.BigInteger, nullable=False),
    sa.CheckConstraint("person_a < person_b", name="ck_rollup_tie_pair_order"),
)

# Key responses by the recorded send so identical messages remain distinguishable.
ROLLUP_RESPONSE = sa.Table(
    "rollup_response",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("message_id", sa.Integer, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("sent_ts", sa.BigInteger, nullable=False),
    sa.Column("replies", sa.Integer, nullable=False),
    sa.Column("reactions", sa.Integer, nullable=False),
    sa.Column("edits", sa.Integer, nullable=False),
    sa.Column("follows", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "responders", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column(
        "named_persons", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("intent", sa.Text, nullable=True),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.CheckConstraint(
        "outcome IN ('open', 'responded', 'silent', 'unanswered', 'unknown')",
        name="ck_rollup_response_outcome",
    ),
)

IDX_ROLLUP_COLOCATION_KEY = sa.Index(
    "idx_rollup_colocation_key",
    ROLLUP_COLOCATION.c.build_id, ROLLUP_COLOCATION.c.unit, ROLLUP_COLOCATION.c.valid_from_ms,
)
IDX_ROLLUP_OUTING_KEY = sa.Index(
    "idx_rollup_outing_key",
    ROLLUP_OUTING.c.build_id, ROLLUP_OUTING.c.unit, ROLLUP_OUTING.c.valid_from_ms,
)
IDX_ROLLUP_DAYBOOK_KEY = sa.Index(
    "idx_rollup_daybook_key",
    ROLLUP_DAYBOOK.c.build_id, ROLLUP_DAYBOOK.c.unit, ROLLUP_DAYBOOK.c.person_id,
    ROLLUP_DAYBOOK.c.local_date,
)
IDX_ROLLUP_TIE_KEY = sa.Index(
    "idx_rollup_tie_key", ROLLUP_TIE.c.build_id, ROLLUP_TIE.c.unit, ROLLUP_TIE.c.iso_week,
)
IDX_ROLLUP_RESPONSE_KEY = sa.Index(
    "idx_rollup_response_key",
    ROLLUP_RESPONSE.c.build_id, ROLLUP_RESPONSE.c.unit, ROLLUP_RESPONSE.c.message_id,
)

# Persist geocoding results across restarts to avoid repeating provider calls. Keyed on the
# ~11 m rounding the in-process cache uses, so a persisted row and a cache hit agree.
GEOCODE_CACHE = sa.Table(
    "geocode_cache",
    METADATA,
    sa.Column("lat_rounded", sa.Float, primary_key=True),
    sa.Column("lng_rounded", sa.Float, primary_key=True),
    sa.Column("address", sa.Text, nullable=False),
    sa.Column(
        "resolved_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    # 0118_place_area: the areas from the same geocode's address components.
    sa.Column("district", sa.Text, nullable=True),
    sa.Column("city", sa.Text, nullable=True),
)


# Mint UUIDs before insertion so the initiating turn can move or cancel its own
# reminder. Retain the full platform target for delivery.
REMINDERS = sa.Table(
    "reminders",
    METADATA,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("requester_person_id", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("conversation_type", sa.Text, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    # timestamptz, not epoch ms: these are compared against an aware clock in SQL.
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
    # Round up to the first eligible minute tick to prevent early delivery.
    sa.Column("due_tick", sa.BigInteger, nullable=False),
    sa.CheckConstraint(
        # `extract(epoch from timestamptz)` is STABLE; the epoch's interval
        # arithmetic is IMMUTABLE, so the same microseconds come through
        # `due_at - epoch` — and CHECK requires only immutability.
        "due_tick IS NOT DISTINCT FROM "
        "((ceil((extract(epoch from (due_at - '1970-01-01 00:00:00+00'::timestamptz)) "
        "* 1000) / 60000))::bigint)",
        name="ck_reminders_due_tick",
    ),
    sa.Column("state", sa.Text, nullable=False),
    # NULL until the row fires, and NULL forever on one that is cancelled.
    sa.Column("fired_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("outcome", sa.Text, nullable=True),
    # Preserve the recurrence rule separately from the next due occurrence.
    sa.Column(
        "recurrence", sa.Text, nullable=False, server_default=sa.text("'none'"),
    ),
    # An IANA zone NAME, never an offset — a recurrence keeps a local wall
    # clock across DST, which an offset cannot express (`RecurrenceRule.tz`).
    sa.Column("recurrence_tz", sa.Text, nullable=True),
    sa.Column("recurrence_count", sa.Integer, nullable=True),
    # An omitted recurrence interval means every unit.
    sa.Column(
        "recurrence_interval", sa.Integer, nullable=False,
        server_default=sa.text("1"),
    ),
    sa.Column("recurrence_until", sa.DateTime(timezone=True), nullable=True),
    # The join key across a series' occurrences, and the namespace their ids are
    # derived from (`uuid5(series_id, occurrence)`).
    sa.Column("series_id", sa.Uuid, nullable=True),
    # The FIRST occurrence's `due_at`. Every later one is computed from this,
    # never from its predecessor, so monthly/yearly clamping cannot compound.
    sa.Column("series_anchor_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "occurrence", sa.Integer, nullable=False, server_default=sa.text("0"),
    ),
    # Separate event kind from scheduling so different payloads can share one queue.
    sa.Column(
        "kind", sa.Text, nullable=False, server_default=sa.text("'reminder'"),
    ),
    sa.Column("payload", pg.JSONB, nullable=True),
    sa.CheckConstraint(
        "state IN ('pending','firing','done','cancelled','failed')",
        name="ck_reminders_state",
    ),
    sa.CheckConstraint(
        "recurrence IN ('none','minutely','hourly','daily','weekly','monthly','yearly')",
        name="ck_reminders_recurrence_kind",
    ),
    # Reject partial recurrence rules because the domain can only construct a complete series.
    sa.CheckConstraint(
        "(recurrence = 'none' AND recurrence_tz IS NULL "
        "AND recurrence_count IS NULL AND recurrence_until IS NULL "
        "AND series_id IS NULL AND series_anchor_at IS NULL AND occurrence = 0) "
        "OR (recurrence <> 'none' AND recurrence_tz IS NOT NULL "
        "AND recurrence_count >= 1 AND series_id IS NOT NULL "
        "AND series_anchor_at IS NOT NULL AND occurrence >= 0 "
        "AND occurrence < recurrence_count)",
        name="ck_reminders_recurrence",
    ),
    sa.CheckConstraint(
        "recurrence_interval >= 1",
        name="ck_reminders_recurrence_interval",
    ),
)

# Preserve due-time order for listing pending reminders.
IDX_REMINDERS_DUE = sa.Index("idx_reminders_due", REMINDERS.c.state, REMINDERS.c.due_at)

# The heartbeat scans a pending prefix by tick. Listings still need exact due-time order.
IDX_REMINDERS_DUE_TICK = sa.Index(
    "idx_reminders_due_tick", REMINDERS.c.state, REMINDERS.c.due_tick
)

# Only pending and firing rows reserve a note. Keep this partial index's payload
# expression aligned with the store's conflict target.
UQ_REMINDERS_PROACTIVE_OPEN_NOTE_WHERE = sa.text(
    "kind = 'proactive' AND state IN ('pending', 'firing')"
)
UQ_REMINDERS_PROACTIVE_OPEN_NOTE = sa.Index(
    "uq_reminders_proactive_open_note",
    REMINDERS.c.payload["note_id"].astext,
    unique=True,
    postgresql_where=UQ_REMINDERS_PROACTIVE_OPEN_NOTE_WHERE,
)

# Reserve a subject, action and destination across processes. Coalesce an omitted
# action because NULLs would evade uniqueness.
UQ_REMINDERS_PROACTIVE_OPEN_SUBJECT_WHERE = UQ_REMINDERS_PROACTIVE_OPEN_NOTE_WHERE
UQ_REMINDERS_PROACTIVE_OPEN_SUBJECT = sa.Index(
    "uq_reminders_proactive_open_subject",
    REMINDERS.c.payload["subject_kind"].astext,
    REMINDERS.c.payload["subject_id"].astext,
    sa.text("COALESCE(payload ->> 'action', '')"),
    REMINDERS.c.platform,
    REMINDERS.c.conversation_id,
    unique=True,
    postgresql_where=UQ_REMINDERS_PROACTIVE_OPEN_SUBJECT_WHERE,
)


# Keep version rows for snapshot restore.
VERSION_ANNOUNCEMENTS = sa.Table(
    "version_announcements",
    METADATA,
    sa.Column("version", sa.Text, primary_key=True),
    sa.Column("platform", sa.Text, primary_key=True),
    sa.Column("conversation_id", sa.Text, primary_key=True),
    sa.Column("announced_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=True),
    sa.CheckConstraint(
        "state IN ('announcing','done','failed')",
        name="ck_version_announcements_state",
    ),
)


# Preserve existing artifact rows without an active writer.
ARTIFACTS = sa.Table(
    "artifacts",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("slug", sa.Text, nullable=False, unique=True),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("media_type", sa.Text, nullable=False),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("expires_at", sa.BigInteger, nullable=True),
)


# `compute_jobs` — the Nora Compute outbox. One row per deferred job from any
# worker (`kind` names it). Nothing writes one currently. No recurrence
# columns — unlike `REMINDERS`, a compute job never repeats.
COMPUTE_JOBS = sa.Table(
    "compute_jobs",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("backend_job_id", sa.Text, nullable=False),
    sa.Column("task", sa.Text, nullable=False),
    sa.Column("artifact_id", sa.Text, nullable=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("conversation_type", sa.Text, nullable=False),
    sa.Column("requester_person_id", sa.Text, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("result_url", sa.Text, nullable=True),
    sa.Column("result_summary", sa.Text, nullable=True),
    sa.Column("error", sa.Text, nullable=True),
    sa.Column("task_sha256", sa.Text, nullable=False, server_default=""),
    sa.Column("context_sha256", sa.Text, nullable=False, server_default=""),
    # Which backend owns the row (`ComputeBackend` is resolved by it); rows from
    # before the column are 'legacy' and terminal. No default: a producer names it.
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("tag_id", sa.Text, nullable=True),
    sa.Column("failure_reason", sa.Text, nullable=True),
    # The typed launch payload in full (a brief re-derivable beyond its hashes), what a finished
    # result carried, and the worker's Langfuse trace when a backend knows it.
    sa.Column("payload", pg.JSONB, nullable=False),
    sa.Column("result_report", sa.Text, nullable=True),
    sa.Column("result_document_ids", pg.JSONB, nullable=True),
    sa.Column("trace_id", sa.Text, nullable=True),
    # A sub-agent job's checkpoint: the worker's four lists plus, written
    # by code, `kept_files`; NULL for every row from before it and for a job that wrote none.
    sa.Column("checkpoint", pg.JSONB, nullable=True),
    sa.Column("checkpoint_at", sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint(
        "state IN ('pending', 'firing', 'done', 'failed', 'cancelled')",
        name="ck_compute_jobs_state",
    ),
)

# Declared after the table, house style. The poller's own `pending()` query
# filters on `state` alone — matching `idx_reminders_due`'s own precedent.
COMPUTE_JOBS_STATE_IDX = sa.Index("idx_compute_jobs_state", COMPUTE_JOBS.c.state)

# `compute_job_lease` — which process owns an open compute job, and until when (Postgres time).
# A table of its own because a renewal on `compute_jobs` would add a history version each time.
# No foreign key: a lease outliving its job expires and is deleted by recovery.
COMPUTE_JOB_LEASE = sa.Table(
    "compute_job_lease", METADATA, sa.Column("job_id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("owner", sa.Text, nullable=False),
    sa.Column("leased_until", sa.DateTime(timezone=True), nullable=False))

# Which acquisition holds a policy room's slot, or a unit's reflection or an operation identity's
# digest, and until when; not history-tracked.
ROOM_HOLD, WORK_HOLD = (sa.Table(
    name, METADATA, sa.Column(key, sa.Text, primary_key=True),
    sa.Column("holder", sa.Text, nullable=False),
    sa.Column("held_until", sa.DateTime(timezone=True), nullable=False))
    for name, key in (("room_hold", "room"), ("work_hold", "work")))


# `tool_call_log` — one row per successful call to a `cacheable=True` tool, scoped to one
# conversation and read back only by `recall_lookups`, itself scoped to the same conversation.
TOOL_CALL_LOG = sa.Table(
    "tool_call_log",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("conversation_type", sa.Text, nullable=False),
    sa.Column("tag_id", sa.Text, nullable=False),
    sa.Column("tool_name", sa.Text, nullable=False),
    sa.Column("tool_input", pg.JSONB, nullable=False),
    sa.Column("tool_result", pg.JSONB, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
)

# The expression index requires columns from the completed table.
IDX_TOOL_CALL_LOG_CONV_TS = sa.Index(
    "idx_tool_call_log_conv_ts", TOOL_CALL_LOG.c.conversation_id,
    sa.text("created_at DESC"),
)


# Scope cached pages to the conversation so another room cannot inherit fetched
# content. A page's words are a stranger's: they never index into memory or documents.
FETCHED_PAGES = sa.Table(
    "fetched_pages",
    METADATA,
    sa.Column("conversation_id", sa.Text, primary_key=True),
    sa.Column("url", sa.Text, primary_key=True),
    sa.Column("blob_key", sa.Text, nullable=False),
    sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "provenance", pg.JSONB, nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    ),
)


# Map native sticker IDs to stored bytes to skip repeat downloads. The raw fetch_token is
# stored: a pack id is not a person identifier, and it never leaves this table.
STICKER_INDEX = sa.Table(
    "sticker_index",
    METADATA,
    sa.Column("platform", sa.Text, primary_key=True),
    sa.Column("fetch_token", sa.Text, primary_key=True),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column("media_type", sa.Text, nullable=False, server_default=""),
    sa.Column("size", sa.Integer, nullable=False, server_default="0"),
    sa.Column(
        "first_seen", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column(
        "last_seen", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("hits", sa.Integer, nullable=False, server_default="0"),
)

# Share content metadata by digest across sources without duplicating bytes.
MEDIA_OBJECTS = sa.Table(
    "media_objects",
    METADATA,
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("media_type", sa.Text, nullable=False, server_default=""),
    sa.Column("size", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("source", sa.Text, nullable=False),
    # Keep title, description and content from one interpretation so different render
    # budgets use consistent evidence.
    sa.Column("title", sa.Text, nullable=False, server_default=""),
    sa.Column("description", sa.Text, nullable=False, server_default=""),
    sa.Column("content", sa.Text, nullable=False, server_default=""),
    sa.Column("describe_model", sa.Text),
    sa.Column("provenance", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("created_at_ms", sa.BigInteger, nullable=False),
)

# Key reusable video readings by bytes and interpretation settings. A question-specific
# answer cannot stand in for a general reading.
VIDEO_READINGS = sa.Table(
    "video_readings",
    METADATA,
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("provider", sa.Text, primary_key=True),
    sa.Column("model", sa.Text, primary_key=True),
    sa.Column("chunk_seconds", sa.Integer, primary_key=True),
    sa.Column("chunk_max", sa.Integer, primary_key=True),
    sa.Column("reading_digest", sa.Text, primary_key=True),
    sa.Column("reading", sa.Text, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
)

# Each consolidator advances independently for each scope.
CONSOLIDATION_WATERMARK = sa.Table(
    "consolidation_watermark",
    METADATA,
    sa.Column("consolidator_name", sa.Text, primary_key=True),
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("last_message_id", sa.BigInteger, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    # Profile source snapshots share the existing progress/settlement seam.
    sa.Column("source_revision", sa.Text),
    sa.Column("source_read_revision", sa.Text),
)

# Restore-only through `snapshot_at`. Timestamps are Unix epoch milliseconds.
DREAM_SCHEDULE_STATE = sa.Table(
    "dream_schedule_state",
    METADATA,
    sa.Column("adaptor_name", sa.Text, primary_key=True),
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("last_fired_at", sa.BigInteger, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
)

# Append evidence so lexicon scores can be recomputed independently of transcript retention.
LANGUAGE_OBSERVATION = sa.Table(
    "language_observation",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("scope_id", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("message_id", sa.Integer, nullable=False),
    sa.Column("person_id", sa.Text),
    sa.Column("surface_form", sa.Text, nullable=False),
    sa.Column("canonical_form", sa.Text, nullable=False),
    sa.Column("sense", sa.Text, nullable=False),
    sa.Column("part_of_speech", sa.Text),
    sa.Column("context", sa.Text, nullable=False),
    # Epoch MILLISECONDS — the MESSAGE's own ts, arriving from a platform wire.
    sa.Column("observed_at", sa.BigInteger, nullable=False),
    sa.Column("extractor_confidence", sa.Float, nullable=False),
    # Preserve the digest of the exact extraction instructions on each observation.
    sa.Column("instruction_sha256", sa.Text),
    # Record the model separately because identical instructions can yield different
    # readings across models.
    sa.Column("model", sa.Text),
    sa.UniqueConstraint("message_id", "canonical_form", "sense"),
    # Validate the digest at storage so malformed provenance cannot pass as a genuine hash.
    sa.CheckConstraint(
        "instruction_sha256 IS NULL OR instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="language_observation_instruction_sha256_check",
    ),
    # Only require a nonempty model name because providers share no naming convention.
    sa.CheckConstraint(
        "model IS NULL OR length(btrim(model)) > 0",
        name="language_observation_model_check",
    ),
)

# Keep each scope's evidence together for rescoring.
IDX_LANGUAGE_OBSERVATION_SCOPE = sa.Index(
    "idx_language_observation_scope", LANGUAGE_OBSERVATION.c.scope_id,
)

# Include sense in the key so learning another meaning cannot overwrite the first.
ROOM_LEXEME = sa.Table(
    "room_lexeme",
    METADATA,
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("canonical_form", sa.Text, primary_key=True),
    sa.Column("sense", sa.Text, primary_key=True),
    sa.Column("first_seen_at", sa.BigInteger, nullable=False),
    sa.Column("last_seen_at", sa.BigInteger, nullable=False),
    sa.Column("occurrence_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("distinct_speakers", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("recognition_score", sa.Float, nullable=False, server_default=sa.text("0")),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'live'")),
    # JSONB, following `tool_call_log`'s precedent rather than `media_json`'s
    # TEXT. Each example carries its OWN message_id and person_id: a bare array
    # of strings has no query path to redact one person's quotes.
    sa.Column("examples", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    # SQL consolidation inherits instruction provenance from evidence.
    sa.Column("instruction_sha256", sa.Text),
    # Inherit the model from the same ranked row as the digest to avoid inventing a pairing.
    sa.Column("model", sa.Text),
    # A single correction can challenge both a lexeme and a fact.
    sa.Column("disputed_at", sa.BigInteger),
    sa.Column("disputed_by", sa.Text),
    sa.Column("disputed_reason", sa.Text),
    sa.Column("disputed_tag_id", sa.Text),
    sa.CheckConstraint("state IN ('live','fading','stale')"),
    sa.CheckConstraint(
        "instruction_sha256 IS NULL OR instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="room_lexeme_instruction_sha256_check",
    ),
    # See `LANGUAGE_OBSERVATION`'s own `model` CHECK for why this refuses
    # only emptiness and nothing about the name's shape.
    sa.CheckConstraint(
        "model IS NULL OR length(btrim(model)) > 0",
        name="room_lexeme_model_check",
    ),
)

# Track exchange evidence separately while sharing the consolidation cursor mechanism.
_EXCHANGE_ACTS = (
    "insult_trade", "banter", "tease", "callback_joke",
    "agreement_ritual", "disagreement_ritual", "compliment_exchange",
)
EXCHANGE_ACTS = _EXCHANGE_ACTS

# Retain the table for existing rows.
EXCHANGE_OBSERVATION = sa.Table(
    "exchange_observation",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("scope_id", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("act", sa.Text, nullable=False),
    sa.Column("message_ids", pg.ARRAY(sa.Integer), nullable=False),
    sa.Column("participants", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("observed_at", sa.BigInteger, nullable=False),
    sa.Column("extractor_confidence", sa.Float, nullable=False),
    # PROVENANCE — see `LANGUAGE_OBSERVATION.instruction_sha256` for the
    # nullable/default argument; identical here.
    sa.Column("instruction_sha256", sa.Text),
    # Keep the model with the evidence it interpreted, independent of other consolidators.
    sa.Column("model", sa.Text),
    sa.UniqueConstraint("scope_id", "act", "message_ids"),
    sa.CheckConstraint(
        "act IN " + str(_EXCHANGE_ACTS), name="exchange_observation_act_check"
    ),
    sa.CheckConstraint(
        "array_length(message_ids, 1) >= 2", name="exchange_observation_message_ids_check"
    ),
    sa.CheckConstraint(
        "array_length(participants, 1) >= 2", name="exchange_observation_participants_check"
    ),
    sa.CheckConstraint(
        "instruction_sha256 IS NULL OR instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="exchange_observation_instruction_sha256_check",
    ),
    sa.CheckConstraint(
        "model IS NULL OR length(btrim(model)) > 0",
        name="exchange_observation_model_check",
    ),
)

IDX_EXCHANGE_OBSERVATION_SCOPE = sa.Index(
    "idx_exchange_observation_scope", EXCHANGE_OBSERVATION.c.scope_id,
)

# Sort participants so the same pair has one key in either order.
ROOM_EXCHANGE = sa.Table(
    "room_exchange",
    METADATA,
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("act", sa.Text, primary_key=True),
    sa.Column("participants", pg.ARRAY(sa.Text), primary_key=True),
    sa.Column("first_seen_at", sa.BigInteger, nullable=False),
    sa.Column("last_seen_at", sa.BigInteger, nullable=False),
    sa.Column("occurrence_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("recognition_score", sa.Float, nullable=False, server_default=sa.text("0")),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'live'")),
    sa.Column("examples", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    # PROVENANCE, INHERITED from the newest `exchange_observation` in the
    # group — see `ROOM_LEXEME.instruction_sha256` for the argument.
    sa.Column("instruction_sha256", sa.Text),
    # INHERITED from the same newest observation the digest comes from — see `ROOM_LEXEME.model`.
    sa.Column("model", sa.Text),
    sa.CheckConstraint(
        "act IN " + str(_EXCHANGE_ACTS), name="room_exchange_act_check"
    ),
    sa.CheckConstraint("state IN ('live','fading','stale')", name="room_exchange_state_check"),
    sa.CheckConstraint(
        "array_length(participants, 1) >= 2", name="room_exchange_participants_check"
    ),
    sa.CheckConstraint(
        "instruction_sha256 IS NULL OR instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="room_exchange_instruction_sha256_check",
    ),
    sa.CheckConstraint(
        "model IS NULL OR length(btrim(model)) > 0",
        name="room_exchange_model_check",
    ),
)

# Replace the scope snapshot as a unit.
ROOM_PORTRAIT = sa.Table(
    "room_portrait",
    METADATA,
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("narrative", sa.Text, nullable=False),
    sa.Column("lexeme_basis", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("exchange_basis", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("synthesized_at", sa.BigInteger, nullable=False),
)

# Match the lag query's conversation equality followed by the row ID range.
IDX_MESSAGES_DREAM_LAG = sa.Index(
    "idx_messages_dream_lag",
    MESSAGES.c.conversation_id,
    MESSAGES.c.id,
    postgresql_where=MESSAGES.c.is_nora == 0,
)

# Resolve the venue once so all participants see the same location. Raw lat/lng and open_now
# are deliberately absent (`nora.domain.gatherings`).
_EVENT_LIFECYCLE = (
    "staged", "proposed", "confirmed", "happened", "cancelled", "lapsed", "evicted",
)

EVENTS = sa.Table(
    "events",
    METADATA,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("created_by", sa.Text, nullable=False),
    sa.Column("when", sa.DateTime(timezone=True), nullable=True),
    sa.Column("venue_text", sa.Text, nullable=True),
    sa.Column("venue_place_id", sa.Text, nullable=True),
    sa.Column("venue_name", sa.Text, nullable=True),
    sa.Column("venue_address", sa.Text, nullable=True),
    sa.Column("venue_rating", sa.Float, nullable=True),
    sa.Column(
        "venue_price_level", sa.Text, nullable=False, server_default=sa.text("''"),
    ),
    sa.Column("venue_maps_url", sa.Text, nullable=True),
    sa.Column("venue_resolved_at", sa.DateTime(timezone=True), nullable=True),
    # 0118_place_area: the areas the venue lies in (`nora.domain.ports.PlaceArea`).
    sa.Column("venue_district", sa.Text, nullable=True),
    sa.Column("venue_city", sa.Text, nullable=True),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("reminder_id", sa.Uuid, nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    # 0074_event_revision: unit-wide, per-field reasoning/confidence/lineage/
    # as_of, and the compare-and-swap cache over `event_revision`.
    sa.Column("unit_id", sa.Text, nullable=False, server_default=sa.text("''")),
    # 0128_event_platform: the other half of the persisted owner. An empty
    # value is an unresolved historical row: quarantined by `event_in_scope`,
    # never attributed through a current `policy.toml` assignment.
    sa.Column("platform", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("end", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "people", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'"),
    ),
    # Row-level (see the module docstring on `nora.domain.gatherings.Gathering`):
    # `reasoning`/`confidence` NULL until a write verb states one, `lineage`
    # an object sectioned by FIELD name (`nora.domain.lineage.Lineage`).
    sa.Column("reasoning", sa.Text, nullable=True),
    sa.Column("confidence", sa.Text, nullable=True),
    sa.Column(
        "lineage", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column("as_of", sa.BigInteger, nullable=True),
    sa.Column(
        "exclude_persons", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'"),
    ),
    # 0086_event_citations: each field's own reasoning/confidence/as_of, keyed
    # by field name, and the withdrawal mark (0075's).
    sa.Column(
        "field_meta", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column(
        # The head and first revision are created together, so a direct foreign key
        # would introduce an insertion cycle.
        "head_revision_id", sa.Uuid, nullable=True,
    ),
    sa.CheckConstraint(
        "status IN (" + ", ".join(f"'{s}'" for s in _EVENT_LIFECYCLE) + ")",
        name="ck_events_status",
    ),
    sa.CheckConstraint(
        "reasoning is null or reasoning in ('told', 'deduced', 'abduced')",
        name="ck_events_reasoning_is_a_mode",
    ),
    sa.CheckConstraint(
        "confidence is null or confidence in ('low', 'medium', 'high')",
        name="ck_events_confidence_is_a_level",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(lineage) = 'object'", name="ck_events_lineage_shape",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(field_meta) = 'object'", name="ck_events_field_meta_shape",
    ),
)

# Restrict the room lookup to proposed events for the open-event prompt.
IDX_EVENTS_CONVERSATION = sa.Index(
    "idx_events_conversation", EVENTS.c.conversation_id, EVENTS.c.status,
)

IDX_EVENTS_UNIT = sa.Index("idx_events_unit", EVENTS.c.unit_id, EVENTS.c.status)

# The append-only chain is authoritative. The mutable event head supports compare-and-swap.
EVENT_REVISION = sa.Table(
    "event_revision",
    METADATA,
    sa.Column(
        "id", pg.UUID(as_uuid=True), primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("event_id", sa.Uuid, sa.ForeignKey("events.id"), nullable=False),
    sa.Column(
        "parent_revision_id", sa.Uuid, sa.ForeignKey("event_revision.id"),
        nullable=True,
    ),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("when", sa.DateTime(timezone=True), nullable=True),
    sa.Column("end", sa.DateTime(timezone=True), nullable=True),
    sa.Column("venue_text", sa.Text, nullable=True),
    sa.Column("venue_place_id", sa.Text, nullable=True),
    sa.Column("venue_name", sa.Text, nullable=True),
    sa.Column("venue_address", sa.Text, nullable=True),
    sa.Column("venue_rating", sa.Float, nullable=True),
    sa.Column(
        "venue_price_level", sa.Text, nullable=False, server_default=sa.text("''"),
    ),
    sa.Column("venue_maps_url", sa.Text, nullable=True),
    sa.Column("venue_district", sa.Text, nullable=True),
    sa.Column("venue_city", sa.Text, nullable=True),
    sa.Column("people", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("reasoning", sa.Text, nullable=True),
    sa.Column("confidence", sa.Text, nullable=True),
    sa.Column("lineage", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("as_of", sa.BigInteger, nullable=True),
    sa.Column("field_meta", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("body", sa.Text, nullable=True),
    sa.Column("written_by", sa.Text, nullable=False, server_default=sa.text("'tag'")),
    sa.Column("written_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    # The citation fold `{part: [refs]}`; NULL on rows written before it.
    sa.Column("citations", pg.JSONB(none_as_null=True), nullable=True),
    sa.CheckConstraint(
        "status IN (" + ", ".join(f"'{s}'" for s in _EVENT_LIFECYCLE) + ")",
        name="ck_event_revision_status",
    ),
    sa.CheckConstraint(
        "reasoning is null or reasoning in ('told', 'deduced', 'abduced')",
        name="ck_event_revision_reasoning_is_a_mode",
    ),
    sa.CheckConstraint(
        "confidence is null or confidence in ('low', 'medium', 'high')",
        name="ck_event_revision_confidence_is_a_level",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(lineage) = 'object'", name="ck_event_revision_lineage_shape",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(field_meta) = 'object'", name="ck_event_revision_field_meta_shape",
    ),
    sa.CheckConstraint(
        "citations is null or jsonb_typeof(citations) = 'object'",
        name="ck_event_revision_citations_shape"),
)

IDX_EVENT_REVISION_EVENT = sa.Index(
    "idx_event_revision_event", EVENT_REVISION.c.event_id, EVENT_REVISION.c.recorded_at,
)

# Append repeat RSVPs so earlier attendance remains reconstructible.
EVENT_RSVPS = sa.Table(
    "event_rsvps",
    METADATA,
    sa.Column(
        "id", pg.UUID(as_uuid=True), primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("event_id", sa.Uuid, sa.ForeignKey("events.id"), nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("response", sa.Text, nullable=False),
    sa.Column("responded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.CheckConstraint(
        "response IN ('yes','no','maybe')", name="ck_event_rsvps_response",
    ),
)

IDX_EVENT_RSVPS_EVENT_PERSON = sa.Index(
    "idx_event_rsvps_event_person",
    EVENT_RSVPS.c.event_id, EVENT_RSVPS.c.person_id, EVENT_RSVPS.c.recorded_at,
)

# Key shared facts by unit because several rooms can refer to the same world.
FACT_ENTITY = sa.Table(
    "fact_entity",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("canonical_name", sa.Text, nullable=False),
    sa.Column("aliases", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    sa.UniqueConstraint("unit", "canonical_name",
                        name="fact_entity_unit_name_key"),
)

# Keep existing candidate rows in the schema.
FACT_CANDIDATE = sa.Table(
    "fact_candidate",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("predicate", sa.Text, nullable=False),
    sa.Column("object", sa.Text, nullable=False),
    sa.Column("first_seen_at", sa.BigInteger, nullable=False),
    sa.Column("last_seen_at", sa.BigInteger, nullable=False),
    sa.Column("occurrence_count", sa.Integer, nullable=False,
              server_default=sa.text("1")),
    sa.Column("observed_in", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("last_adjudicated_at", sa.BigInteger),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("established_by", sa.Text, nullable=False),
    # Require instruction and model provenance even before promotion to a fact.
    sa.Column("instruction_sha256", sa.Text, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    # Preserve the first assertion's author across subsequent sightings.
    sa.Column("asserted_by", sa.Text),
    sa.Column("asserted_at", sa.BigInteger),
    sa.CheckConstraint(
        "status in ('pending', 'adjudicated', 'not_covered')",
        name="fact_candidate_status_check",
    ),
    sa.CheckConstraint(
        "instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="fact_candidate_instruction_sha256_check",
    ),
    sa.CheckConstraint(
        "length(btrim(model)) > 0", name="fact_candidate_model_is_named_check",
    ),
    # Match fact ceilings so promoting a candidate cannot fail on its term lengths.
    sa.CheckConstraint(
        f"length(subject_id) <= {FACT_TERM_CEILING_CHARS} "
        f"and length(object) <= {FACT_TERM_CEILING_CHARS}",
        name="fact_candidate_term_fits_the_ceiling_check",
    ),
    sa.CheckConstraint(
        f"length(predicate) <= {FACT_PREDICATE_CEILING_CHARS}",
        name="fact_candidate_predicate_fits_the_ceiling_check",
    ),
    sa.UniqueConstraint("unit", "subject_id", "predicate", "object",
                        name="fact_candidate_triple_key"),
)

# Preserve stored facts independently of active writers.
FACT = sa.Table(
    "fact",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("predicate", sa.Text, nullable=False),
    # An additive, nullable resolution pointer to `fact_entity` (migration 0039): the FK is what
    # makes it a reference rather than a second free-text column wearing an id's name.
    sa.Column(
        "object_entity_id",
        pg.UUID(as_uuid=False),
        sa.ForeignKey("fact_entity.id", name="fact_object_entity_id_fkey"),
    ),
    # Keep the room's wording even when the object resolves to an entity.
    sa.Column("object_literal", sa.Text, nullable=False),
    # Record the kind of supporting evidence independently of the claim.
    sa.Column("warrant_kind", sa.Text, nullable=False,
              server_default=sa.text("'source'")),
    sa.Column("source_url", sa.Text),
    sa.Column("source_excerpt", sa.Text),
    sa.Column("valid_from", sa.BigInteger, nullable=False),
    sa.Column("valid_to", sa.BigInteger),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    sa.Column("superseded_at", sa.BigInteger),
    sa.Column("superseded_by", pg.UUID(as_uuid=False),
              sa.ForeignKey("fact.id", name="fact_superseded_by_fkey")),
    # A supersession reason and its timestamp must appear together.
    sa.Column("supersede_reason", sa.Text),
    # Store the warrant separately from the successor's row ID.
    sa.Column("supersede_source", sa.Text),
    # NOT NULL: every fact is written with its provenance.
    sa.Column("instruction_sha256", sa.Text, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    sa.Column("established_by", sa.Text, nullable=False),
    # Confidence and currency are independent. A well-supported fact can become
    # obsolete.
    sa.Column("fidelity", sa.Text, nullable=False,
              server_default=sa.text("'tentative'")),
    # Mark disputes without suppressing the underlying evidence.
    sa.Column("disputed_at", sa.BigInteger),
    # The person_id of whoever disputed it. NULLABLE because an unmapped sender has no person_id at
    # ingest and a sentinel would be one that compares equal to nobody.
    sa.Column("disputed_by", sa.Text),
    # What they actually claimed. SCREENED before it is stored: it is
    # model-adjacent free text and this column is rendered.
    sa.Column("disputed_reason", sa.Text),
    sa.Column("disputed_tag_id", sa.Text),
    # Copy attribution from the settling candidate when adjudicating the fact.
    sa.Column("asserted_by", sa.Text),
    sa.Column("asserted_at", sa.BigInteger),
    sa.CheckConstraint(
        "instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="fact_instruction_sha256_check",
    ),
    # Model identifiers lack a stable format beyond being nonempty.
    sa.CheckConstraint(
        "length(btrim(model)) > 0",
        name="fact_model_is_named_check",
    ),
    # Reject both incomplete supersession and successor metadata on standing facts.
    sa.CheckConstraint(
        "(superseded_by is null) = (superseded_at is null)",
        name="fact_supersession_is_timed_check",
    ),
    sa.CheckConstraint(
        "warrant_kind in ('source', 'premises', 'observation', 'stated')",
        name="fact_warrant_kind_check",
    ),
    # Keep hard storage ceilings separate from configurable operating limits.
    sa.CheckConstraint(
        f"length(subject_id) <= {FACT_TERM_CEILING_CHARS} "
        f"and length(object_literal) <= {FACT_TERM_CEILING_CHARS}",
        name="fact_term_fits_the_ceiling_check",
    ),
    sa.CheckConstraint(
        f"length(predicate) <= {FACT_PREDICATE_CEILING_CHARS}",
        name="fact_predicate_fits_the_ceiling_check",
    ),
    # Check each source field independently so a partial pair cannot pass for another warrant kind.
    sa.CheckConstraint(
        "(source_url is not null) = (warrant_kind = 'source')",
        name="fact_source_url_warrant_check",
    ),
    sa.CheckConstraint(
        "(source_excerpt is not null) = (warrant_kind = 'source')",
        name="fact_source_excerpt_warrant_check",
    ),
    sa.CheckConstraint(
        "fidelity in ('tentative', 'proven', 'deprecated')",
        name="fact_fidelity_check",
    ),
    # Biconditional, same shape as fact_supersession_is_timed_check: a
    # reason is recorded at supersession time or not at all.
    sa.CheckConstraint(
        "(supersede_reason is null) = (superseded_at is null)",
        name="fact_supersede_reason_is_timed_check",
    ),
    sa.CheckConstraint(
        "supersede_reason is null or supersede_reason in "
        "('stale', 'wrong', 'merged')",
        name="fact_supersede_reason_check",
    ),
    sa.CheckConstraint(
        "supersede_source is null or superseded_at is not null",
        name="fact_supersede_source_is_timed_check",
    ),
)

# Serves the ONE read on the turn's critical path: the standing facts for a set of subjects in one
# unit. Partial on the standing rows, because a superseded fact is history and is never rendered.
IDX_FACT_STANDING = sa.Index(
    "idx_fact_standing",
    FACT.c.unit,
    FACT.c.subject_id,
    postgresql_where=FACT.c.superseded_at.is_(None),
)

# A junction table supports reverse lookup of claims that depend on a premise.
FACT_PREMISE = sa.Table(
    "fact_premise",
    METADATA,
    # Cascade from either end so rolling back a run leaves no dangling premises.
    sa.Column("fact_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("fact.id", name="fact_premise_fact_id_fkey",
                            ondelete="CASCADE"),
              primary_key=True),
    sa.Column("premise_fact_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("fact.id", name="fact_premise_premise_fact_id_fkey",
                            ondelete="CASCADE"),
              primary_key=True),
    # Row checks can rule out self-reference only. Longer cycles require graph
    # traversal.
    sa.CheckConstraint(
        "fact_id <> premise_fact_id",
        name="fact_premise_no_self_reference_check",
    ),
)

#: The correction loop's read: which rows in this unit are disputed.
#: PARTIAL, because a disputed row is the rare case and a full index would be a
#: majority-class predicate the planner will not choose.
IDX_FACT_DISPUTED = sa.Index(
    "idx_fact_disputed", FACT.c.unit,
    postgresql_where=FACT.c.disputed_at.isnot(None),
)

IDX_FACT_PREMISE_PREMISE_FACT_ID = sa.Index(
    "idx_fact_premise_premise_fact_id", FACT_PREMISE.c.premise_fact_id,
)


# Retain existing rows without an active writer.
RENDERED_CLAIM = sa.Table(
    "rendered_claim",
    METADATA,
    sa.Column("conversation_id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, primary_key=True),
    sa.Column("row_key", sa.Text, primary_key=True),
    # What a later message is matched against — `fact.subject_id` for a fact,
    # `room_lexeme.canonical_form` for a lexeme.
    sa.Column("surface", sa.Text, nullable=False),
    # Facts only. A lexeme is conversation-keyed and has no unit, and a
    # sentinel would be a unit that compares equal to nothing.
    sa.Column("unit", sa.Text),
    sa.Column("last_tag_id", sa.Text, nullable=False),
    sa.Column("last_rendered_at", sa.BigInteger, nullable=False),
    sa.CheckConstraint(
        "kind in ('fact', 'lexeme')", name="rendered_claim_kind_check",
    ),
    sa.CheckConstraint(
        "length(btrim(surface)) > 0",
        name="rendered_claim_surface_is_named_check",
    ),
)

#: The one read this table exists to serve: everything this conversation
#: rendered inside the window, newest first.
IDX_RENDERED_CLAIM_WINDOW = sa.Index(
    "idx_rendered_claim_window",
    RENDERED_CLAIM.c.conversation_id,
    sa.text("last_rendered_at DESC"),
)


# Attribute assertions to speakers independently of the run that established the fact.
FACT_ASSERTER = sa.Table(
    "fact_asserter",
    METADATA,
    sa.Column("fact_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("fact.id", name="fact_asserter_fact_id_fkey",
                            ondelete="CASCADE"),
              primary_key=True),
    # The person_id, independent of platform account: one human with two
    # accounts is one asserter, and a per-account grain would read as two
    # people corroborating each other.
    sa.Column("person_id", sa.Text, primary_key=True),
    # `messages.id` is `sa.Integer` (INT4 Identity), so this matches it rather
    # than widening — a mismatch here is a silent cast in every join.
    sa.Column("message_id", sa.Integer, primary_key=True),
    sa.Column("asserted_at", sa.BigInteger, nullable=False),
    sa.CheckConstraint(
        "length(btrim(person_id)) > 0",
        name="fact_asserter_person_is_named_check",
    ),
)

# No person-first lookup needs a reverse index.


# Keep the note head separate from its revision history.

NOTE = sa.Table(
    "note",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    # The injected index entry. Capped in `nora.domain.notes` AND here: the
    # block goes into EVERY tag, so an over-long description is prompt budget
    # spent forever. Truncating at render would be silent loss.
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("description", sa.Text, nullable=False),
    sa.Column("uncertainty", sa.Text, nullable=False),
    # The discriminator: a thing nothing would resolve is a fact or ignorance,
    # never a tracked uncertainty. Retirement, promotion-readiness and a
    # revisit's success criterion are all read off this one column.
    sa.Column("closing_condition", sa.Text, nullable=False),
    # Require a date or entity for lookup and retirement. Use YYYYMMDD because matching
    # and expiry compare calendar days.
    sa.Column("anchor_date", sa.Integer),
    sa.Column("anchor_entity_ids", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    # The curated source-object pointers (docs/design/platform/observations.md's
    # retained lane): [{platform, conversation_id, thread, handle}] — the
    # objects this matter still concerns, resolved fresh at every assembly.
    sa.Column("object_refs", pg.JSONB, nullable=False,
              server_default=sa.text("'[]'::jsonb")),
    # A ROUTING key, never a filter: the unit is already the
    # disclosure boundary. This decides where a promoted `Event` lands, since
    # `Event` is conversation-scoped and a note is not.
    sa.Column("established_in", sa.Text, nullable=False),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    # Store the current revision on the head for atomic compare-and-swap.
    sa.Column("head_revision_id", pg.UUID(as_uuid=False), nullable=False),
    sa.Column("retired_at", sa.BigInteger),
    # Notes can expire without a successor, so retirement does not require a
    # replacement.
    sa.Column("replaced_by", pg.UUID(as_uuid=False),
              sa.ForeignKey("note.id", name="note_replaced_by_fkey")),
    sa.Column("retire_reason", sa.Text),
    # The self-loop's state. `strikes` counts consecutive revisits that found
    # the head unchanged; it resets ONLY on a tag-path revision, which is what
    # keeps the breaker from resetting on the revisitor's own writes.
    sa.Column("revisit_at", sa.BigInteger),
    sa.Column("strikes", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("last_wake_revision_id", pg.UUID(as_uuid=False)),
    # The correlation, as explicit nullable columns rather than a polymorphic
    # link table — following `events.reminder_id`, which is this exact
    # relationship already spelled out as one column.
    sa.Column("event_id", pg.UUID(as_uuid=False)),
    sa.Column("reminder_id", pg.UUID(as_uuid=False)),
    sa.CheckConstraint(
        "anchor_date is not null or cardinality(anchor_entity_ids) > 0",
        name="note_has_an_anchor_check",
    ),
    sa.CheckConstraint(
        "length(btrim(closing_condition)) > 0",
        name="note_has_a_closing_condition_check",
    ),
    sa.CheckConstraint(
        "length(btrim(title)) > 0 and length(title) <= 60",
        name="note_title_fits_the_index_check",
    ),
    sa.CheckConstraint(
        "length(btrim(description)) > 0 and length(description) <= 200",
        name="note_description_fits_the_index_check",
    ),
    sa.CheckConstraint(
        "replaced_by is null or retired_at is not null",
        name="note_replacement_implies_retirement_check",
    ),
    sa.CheckConstraint("strikes >= 0", name="note_strikes_are_not_negative_check"),
    # The union of its revisions' lineage (`0073_lineage`): the index line
    # this row renders rests on everything its body has ever cited.
    *_derived("note", per_row=True),
)

NOTE_REVISION = sa.Table(
    "note_revision",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("note_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("note.id", name="note_revision_note_id_fkey"),
              nullable=False),
    sa.Column("body", sa.Text, nullable=False),
    # The head this revision was written against — what makes the CAS
    # possible. NULL is the first revision and nothing else.
    sa.Column("parent_revision_id", pg.UUID(as_uuid=False)),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    # Load-bearing beyond provenance: the strike reset distinguishes a
    # TAG-PATH revision from the revisitor's own, and cannot without this.
    sa.Column("established_by", sa.Text, nullable=False),
    # Attribute each revision independently because its writer may differ from the note
    # creator.
    sa.Column("instruction_sha256", sa.Text),
    sa.Column("model", sa.Text),
    # Store cited IDs and rollup keys with the exact text they support.
    sa.Column("citations", pg.ARRAY(sa.Text), nullable=False),
    _recorded_at(),
    sa.CheckConstraint(
        "instruction_sha256 is null or instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="note_revision_instruction_sha256_check",
    ),
    sa.CheckConstraint(
        "model is null or length(btrim(model)) > 0",
        name="note_revision_model_is_named_check",
    ),
    # Allow four times the operating body limit at the database boundary. length(), not
    # octet_length(): the cap counts characters, and Cantonese differs threefold.
    sa.CheckConstraint(
        f"length(body) <= {NOTE_BODY_CEILING_CHARS}",
        name="note_revision_body_fits_the_ceiling_check",
    ),
    sa.CheckConstraint("length(btrim(body)) > 0", name="note_revision_has_a_body_check"),
    sa.CheckConstraint(
        "length(btrim(established_by)) > 0",
        name="note_revision_names_its_writer_check",
    ),
    *_derived("note_revision", per_row=True),
)

# Retain the table for existing rows.
NOTE_ENTITY = sa.Table(
    "note_entity",
    METADATA,
    sa.Column("note_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("note.id", name="note_entity_note_id_fkey"),
              primary_key=True),
    sa.Column("entity_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("fact_entity.id", name="note_entity_entity_id_fkey"),
              primary_key=True),
)

# Restore-only through `snapshot_at`. Holds both miss and create candidates.
NOTE_CANDIDATE = sa.Table(
    "note_candidate",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    # A miss has a probe. A create candidate has a proposed note body.
    sa.Column("kind", sa.Text, nullable=False, server_default=sa.text("'miss'")),
    sa.Column("probe", sa.Text),
    # Reused for `kind='create'` rows as THAT candidate's own sighting
    # window (first/last time this occasion was proposed).
    sa.Column("first_seen_at", sa.BigInteger),
    sa.Column("last_seen_at", sa.BigInteger),
    sa.Column("occurrence_count", sa.Integer, nullable=False,
              server_default=sa.text("1")),
    sa.Column("observed_in", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    # --- kind='create' only ---------------------------------------------------
    # A full note proposal, in the same shape `NoteCreationProposal` requires
    # — staged here because there is no note yet to attach a revision to.
    sa.Column("title", sa.Text),
    sa.Column("description", sa.Text),
    sa.Column("body", sa.Text),
    sa.Column("closing_condition", sa.Text),
    sa.Column("anchor_date", sa.Integer),
    # Preserve raw anchor text before entity resolution.
    sa.Column("anchor_entity_ids", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    # Retain source message IDs so the proposal can be traced to its evidence.
    sa.Column("message_ids", pg.ARRAY(sa.Integer), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("status", sa.Text),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.UniqueConstraint("unit", "probe", name="note_candidate_probe_key"),
    sa.CheckConstraint(
        "kind in ('miss', 'create')", name="note_candidate_kind_check",
    ),
    sa.CheckConstraint(
        "kind <> 'miss' or (probe is not null and first_seen_at is not null "
        "and last_seen_at is not null)",
        name="note_candidate_miss_fields_check",
    ),
    sa.CheckConstraint(
        "kind <> 'create' or (title is not null and description is not null "
        "and body is not null and closing_condition is not null and "
        "anchor_date is not null and status is not null)",
        name="note_candidate_create_fields_check",
    ),
    sa.CheckConstraint(
        "status is null or status in ('pending', 'created', 'refused')",
        name="note_candidate_status_check",
    ),
    sa.CheckConstraint(
        "title is null or (length(btrim(title)) > 0 and length(title) <= 60)",
        name="note_candidate_title_fits_the_index_check",
    ),
    sa.CheckConstraint(
        "description is null or (length(btrim(description)) > 0 and "
        "length(description) <= 200)",
        name="note_candidate_description_fits_the_index_check",
    ),
    sa.CheckConstraint(
        "closing_condition is null or length(btrim(closing_condition)) > 0",
        name="note_candidate_closing_condition_check",
    ),
    sa.CheckConstraint(
        "body is null or length(btrim(body)) > 0",
        name="note_candidate_body_has_content_check",
    ),
    sa.CheckConstraint(
        f"body is null or length(body) <= {NOTE_BODY_CEILING_CHARS}",
        name="note_candidate_body_fits_the_ceiling_check",
    ),
)

# Include normalized title in the staging key because the same people can have multiple
# plans on one day. Deduplicating sightings does not establish note identity.
IDX_NOTE_CANDIDATE_CREATE_ANCHOR_KEY = sa.Index(
    "note_candidate_create_anchor_key",
    NOTE_CANDIDATE.c.unit, NOTE_CANDIDATE.c.anchor_date,
    NOTE_CANDIDATE.c.anchor_entity_ids,
    sa.text("lower(btrim(title))"),
    unique=True, postgresql_where=sa.text("kind = 'create'"),
)

# Restrict the prompt lookup to standing notes within the caller's unit.
IDX_NOTE_STANDING = sa.Index(
    "idx_note_standing", NOTE.c.unit,
    postgresql_where=sa.text("retired_at is null"),
)

#: Merge detection is a GROUP BY over the anchor, so it reads this
#: rather than every body — candidate detection costs zero tokens.
IDX_NOTE_ANCHOR = sa.Index(
    "idx_note_anchor", NOTE.c.unit, NOTE.c.anchor_date,
    postgresql_where=sa.text("retired_at is null"),
)

IDX_NOTE_REVISION_NOTE_ID = sa.Index("idx_note_revision_note_id", NOTE_REVISION.c.note_id)

# Trigram GIN supports substring search without a language-specific tokenizer.
IDX_NOTE_REVISION_BODY_TRGM = sa.Index(
    "idx_note_revision_body_trgm", NOTE_REVISION.c.body,
    postgresql_using="gin", postgresql_ops={"body": "gin_trgm_ops"},
)

# Archive the complete tag turn independently of message retention.
TAG_TRACE = sa.Table(
    "tag_trace",
    METADATA,
    sa.Column("turn_id", sa.BigInteger, sa.Identity(), nullable=False, unique=True),
    sa.Column("started_at", sa.BigInteger),
    sa.Column("occasion", sa.Text, nullable=False, server_default="tag"),
    sa.Column("platform", sa.Text, nullable=False, server_default=""),
    sa.Column("unit", sa.Text),
    sa.Column("bound_rooms", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("requirements", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("sent_message_ids", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("tag_id", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("messages", pg.JSONB, nullable=False),
    sa.Column("transcript", pg.JSONB, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    sa.CheckConstraint(
        "outcome in ('send_reply','recovered','silent','vetoed','timeout',"
        "'llm_error')",
        name="tag_trace_outcome_check",
    ),
)

# Order traces newest first for bounded recent reads.
IDX_TAG_TRACE_CONVERSATION_CREATED = sa.Index(
    "idx_tag_trace_conversation_created",
    TAG_TRACE.c.conversation_id, TAG_TRACE.c.created_at,
)
IDX_TAG_TRACE_SENT_MESSAGES = sa.Index(
    "idx_tag_trace_sent_messages", TAG_TRACE.c.sent_message_ids, postgresql_using="gin",
)

# Preserve playback order across process restarts.
MUSIC_QUEUE = sa.Table(
    "music_queue",
    METADATA,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("guild_id", sa.Text, nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    # Keep source names open so new resolvers do not require schema changes.
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("url", sa.Text, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("added_by_person_id", sa.Text, nullable=False),
    sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("position >= 0", name="ck_music_queue_position_non_negative"),
    # Concurrent enqueues can compute the same next position. Enforce uniqueness so
    # neither silently takes the other's slot.
    sa.UniqueConstraint("guild_id", "position", name="uq_music_queue_guild_position"),
)

# Persist the guild player's current snapshot independently of the upcoming queue.
MUSIC_SESSION = sa.Table(
    "music_session",
    METADATA,
    sa.Column("guild_id", sa.Text, primary_key=True),
    sa.Column("voice_channel_id", sa.Text, nullable=False),
    sa.Column("notify_channel_id", sa.Text, nullable=False),
    # All three NULL together means nothing is currently playing (queue
    # empty, waiting on the idle timer) -- the row still exists because the
    # voice connection itself is still live.
    sa.Column("now_playing_source", sa.Text, nullable=True),
    sa.Column("now_playing_locator", sa.Text, nullable=True),
    sa.Column("now_playing_title", sa.Text, nullable=True),
    # Resume autoplay from the last track that actually started, even if the queue is
    # empty. All three NULL means no track started this session; none is fabricated.
    sa.Column("last_played_source", sa.Text, nullable=True),
    sa.Column("last_played_locator", sa.Text, nullable=True),
    sa.Column("last_played_title", sa.Text, nullable=True),
    sa.Column("paused", sa.Boolean, nullable=False),
    sa.Column("volume", sa.Float, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("volume >= 0.0 AND volume <= 2.0", name="ck_music_session_volume_range"),
)

# Keep one current position per platform conversation.
STANDING = sa.Table(
    "standing",
    METADATA,
    sa.Column("platform", sa.Text, primary_key=True),
    sa.Column("conversation_id", sa.Text, primary_key=True),
    sa.Column("body", sa.Text, nullable=False),
    # A plain count of folds written onto this row; nothing resets it. On the
    # row rather than counted from `tag_trace`, which is retained for a
    # bounded window and prunes out from under it.
    sa.Column("fold_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_at", sa.BigInteger, nullable=False),
    # Preserve the consumed verdict ID on existing standing rows.
    sa.Column("consumed_verdict_tag", sa.Text, nullable=True),
    # NULL is the only never-folded state: a sentinel could equal a real row id.
    sa.Column("last_folded_row_id", sa.BigInteger, nullable=True),
    # Track undelivered findings separately from the room's prose summary.
    sa.Column(
        "working_set", pg.JSONB, nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    ),
    sa.CheckConstraint(
        f"length(btrim(body)) > 0 and length(body) <= {STANDING_BODY_CEILING_CHARS}",
        name="standing_body_fits_the_ceiling_check",
    ),
    sa.CheckConstraint("fold_count >= 0", name="standing_fold_count_is_not_negative_check"),
    # Hard item and byte limits protect readers independently of writer budgets.
    sa.CheckConstraint(
        f"jsonb_array_length(working_set) <= {WORKING_SET_CEILING_ITEMS} "
        f"and octet_length(working_set::text) <= {WORKING_SET_CEILING_BYTES}",
        name="standing_working_set_fits_the_ceiling_check",
    ),
    # Sections `body` and `working_set` (`0073_lineage`).
    *_derived("standing", per_row=False),
    # Separate open matters from obligations so each section can carry its own
    # provenance.
    sa.Column("hold_open", sa.Text, nullable=True),
    sa.Column("i_owe", sa.Text, nullable=True),
    sa.CheckConstraint(
        "(hold_open is null or length(btrim(hold_open)) > 0) "
        "and (i_owe is null or length(btrim(i_owe)) > 0)",
        name="standing_sections_are_not_blank_when_given_check",
    ),
)

# Keep each fold's position for historical reads independently of the current head.
STANDING_REVISION = sa.Table(
    "standing_revision",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("body", sa.Text, nullable=False),
    sa.Column("fold_count", sa.Integer, nullable=False),
    sa.Column("updated_at", sa.BigInteger, nullable=False),
    # Snapshot nullable watermarks with each revision so replay never borrows current
    # progress.
    sa.Column("consumed_verdict_tag", sa.Text, nullable=True),
    sa.Column("last_folded_row_id", sa.BigInteger, nullable=True),
    # Distinguish operator changes from automatic folds.
    sa.Column(
        "source", sa.Text, nullable=False, server_default=sa.text("'fold'")
    ),
    # Apply the head's ceiling because every revision must be representable as current
    # state.
    sa.Column(
        "working_set", pg.JSONB, nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    ),
    _recorded_at(),
    # Match the head's bound so restoring a revision cannot exceed it.
    sa.CheckConstraint(
        f"length(btrim(body)) > 0 and length(body) <= {STANDING_BODY_CEILING_CHARS}",
        name="standing_revision_body_fits_the_ceiling_check",
    ),
    sa.CheckConstraint(
        "fold_count >= 0",
        name="standing_revision_fold_count_is_not_negative_check",
    ),
    sa.CheckConstraint(
        "source IN ('fold', 'operator', 'cognition')",
        name="standing_revision_source_check",
    ),
    sa.CheckConstraint(
        f"jsonb_array_length(working_set) <= {WORKING_SET_CEILING_ITEMS} "
        f"and octet_length(working_set::text) <= {WORKING_SET_CEILING_BYTES}",
        name="standing_revision_working_set_fits_the_ceiling_check",
    ),
    *_derived("standing_revision", per_row=False),
    # THE SAME two sections the head carries (migration
    # `0076_standing_sections`) — a revision holds a value the head held.
    sa.Column("hold_open", sa.Text, nullable=True),
    sa.Column("i_owe", sa.Text, nullable=True),
    sa.CheckConstraint(
        "(hold_open is null or length(btrim(hold_open)) > 0) "
        "and (i_owe is null or length(btrim(i_owe)) > 0)",
        name="standing_revision_sections_are_not_blank_when_given_check",
    ),
)

# Read room revisions by descending update time to find the position at a cutoff. The read's
# tie-break is updated_at, fold_count, id: a random uuid says nothing about order.
IDX_STANDING_REVISION_ROOM_UPDATED = sa.Index(
    "idx_standing_revision_room_updated",
    STANDING_REVISION.c.platform, STANDING_REVISION.c.conversation_id,
    sa.text("updated_at DESC"), sa.text("id DESC"),
)

# Preserve existing turn verdicts without requiring a writer.
TURN_VERDICT = sa.Table(
    "turn_verdict",
    METADATA,
    sa.Column("tag_id", sa.Text, primary_key=True),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("grounded", sa.Boolean, nullable=False),
    # Model-authored, and capped in BOTH places like every other injected or
    # re-read model text in this schema: the domain type refuses before the
    # sink, the CHECK refuses whatever bypasses the type.
    sa.Column("unsupported", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    # The contradiction the domain type also refuses: a turn cannot be both
    # grounded and carrying unsupported claims. Enforced here too so a
    # self-contradictory row cannot be stored for any later reader.
    sa.CheckConstraint(
        "not (grounded and cardinality(unsupported) > 0)",
        name="turn_verdict_grounded_has_no_unsupported_check",
    ),
    sa.CheckConstraint(
        "cardinality(unsupported) <= 10",
        name="turn_verdict_unsupported_fits_the_list_check",
    ),
)

# Index only ungrounded turns for the newest-first conversation lookup.
IDX_TURN_VERDICT_UNGROUNDED = sa.Index(
    "idx_turn_verdict_ungrounded",
    TURN_VERDICT.c.conversation_id, TURN_VERDICT.c.created_at,
    # Match the partial index's equality predicate exactly. PostgreSQL distinguishes it
    # from IS FALSE during predicate matching.
    postgresql_where=TURN_VERDICT.c.grounded == sa.false(),
)


def _in_list(values: tuple[str, ...]) -> str:
    """Derive the SQL list from the closed domain vocabulary."""
    return ", ".join(f"'{value}'" for value in values)


# Share decisions across loops.
DECISION_LOG = sa.Table(
    "decision_log",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("writer", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    # Preserve an empty unit as evidence of missing policy wiring.
    sa.Column("unit", sa.Text, nullable=False, server_default=""),
    # NULLable, and the only nullable column here: solely the proactive decide
    # turn decides ABOUT a note; every other writer decides about a room.
    sa.Column("note_id", sa.Text, nullable=True),
    sa.Column("verdict", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False, server_default=""),
    sa.Column("ts", sa.BigInteger, nullable=False),
    _recorded_at(),
    # Enforce both vocabularies even for writes that bypass domain validation.
    sa.CheckConstraint(
        # Preserve the database vocabulary for historical rows.
        f"writer in ({_in_list(('participation', *WRITERS))})",
        name="decision_log_writer_is_known_check",
    ),
    sa.CheckConstraint(
        f"verdict in ({_in_list(VERDICTS)})",
        name="decision_log_verdict_is_known_check",
    ),
    # The prompt can carry up to 20 reasons.
    sa.CheckConstraint(
        f"length(reason) <= {REASON_MAX_CHARS}",
        name="decision_log_reason_fits_the_block_check",
    ),
)

# Support bounded newest-first reads within a room.
IDX_DECISION_LOG_CONV_TS = sa.Index(
    "idx_decision_log_conv_ts",
    DECISION_LOG.c.conversation_id, sa.text("ts DESC"), sa.text("id DESC"),
)

# Unit reads cross room boundaries and need their own leading key.
IDX_DECISION_LOG_UNIT_TS = sa.Index(
    "idx_decision_log_unit_ts",
    DECISION_LOG.c.unit, sa.text("ts DESC"), sa.text("id DESC"),
)


# Record considered note pairs so the merge pass can avoid repeating work.
NOTE_MERGE_DECISION = sa.Table(
    "note_merge_decision",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("survivor_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("note.id", name="note_merge_decision_survivor_fkey"),
              nullable=False),
    sa.Column("duplicate_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("note.id", name="note_merge_decision_duplicate_fkey"),
              nullable=False),
    sa.Column("survivor_title", sa.Text, nullable=False),
    sa.Column("duplicate_title", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False, server_default=""),
    sa.Column("established_by", sa.Text, nullable=False),
    sa.Column("ts", sa.BigInteger, nullable=False),
    _recorded_at(),
    sa.CheckConstraint(
        f"mode in ({_in_list(NOTE_MERGE_MODES)})",
        name="note_merge_decision_mode_is_known_check",
    ),
    sa.CheckConstraint(
        f"outcome in ({_in_list(NOTE_MERGE_OUTCOMES)})",
        name="note_merge_decision_outcome_is_known_check",
    ),
    sa.CheckConstraint(
        f"length(reason) <= {MERGE_REASON_MAX_CHARS}",
        name="note_merge_decision_reason_is_a_sentence_check",
    ),
)

#: The operator's read: one unit's rows, newest first.
IDX_NOTE_MERGE_DECISION_UNIT_TS = sa.Index(
    "idx_note_merge_decision_unit_ts",
    NOTE_MERGE_DECISION.c.unit, NOTE_MERGE_DECISION.c.ts,
)


# --- the culture tier ------------------------------------------------------

# Bound culture bodies in characters independently of writer budgets.
CULTURE_BODY_CEILING_CHARS = 32_000

# Match the scheduler's primary conversation ID. A platform and thread key can silently
# miss every watermark.
CULTURE = sa.Table(
    "culture",
    METADATA,
    sa.Column("key", sa.Text, primary_key=True),
    # A culture head exists only after its first revision.
    sa.Column("head_revision_id", pg.UUID(as_uuid=False),
              sa.ForeignKey("culture_revision.id",
                            name="culture_head_revision_id_fkey"),
              nullable=False),
    sa.Column("updated_at", sa.BigInteger, nullable=False),
    sa.CheckConstraint("length(btrim(key)) > 0", name="culture_has_a_key_check"),
)

# Retain the whole prose account with its predecessor.
CULTURE_REVISION = sa.Table(
    "culture_revision",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    # NO foreign key to `culture.key`, deliberately: the revision is written
    # FIRST and the head is moved to it, so a constraint in that direction
    # fails on every room's first fold. See `CULTURE.head_revision_id`.
    sa.Column("culture_key", sa.Text, nullable=False),
    sa.Column("body", sa.Text, nullable=False),
    # NULL is the FIRST revision of a key and nothing else — the same meaning
    # `note_revision.parent_revision_id` carries, and the same CAS it makes
    # possible.
    sa.Column("parent_revision_id", pg.UUID(as_uuid=False)),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    # The runtime owns provenance because it knows which instructions and model
    # actually ran.
    sa.Column("established_by", sa.Text, nullable=False),
    sa.Column("instruction_sha256", sa.Text),
    sa.Column("model", sa.Text),
    # What the revision rests on, as `character_revise` checked it (migration
    # `0098_culture_citations`): Record message ids and `response:<id>`
    # episodes.
    sa.Column(
        "citations", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    _recorded_at(),
    sa.CheckConstraint(
        "instruction_sha256 is null or instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="culture_revision_instruction_sha256_check",
    ),
    sa.CheckConstraint(
        "model is null or length(btrim(model)) > 0",
        name="culture_revision_model_is_named_check",
    ),
    sa.CheckConstraint(
        f"length(body) <= {CULTURE_BODY_CEILING_CHARS}",
        name="culture_revision_body_fits_the_ceiling_check",
    ),
    sa.CheckConstraint(
        "length(btrim(body)) > 0", name="culture_revision_has_a_body_check",
    ),
    sa.CheckConstraint(
        "length(btrim(established_by)) > 0",
        name="culture_revision_names_its_writer_check",
    ),
    # A revision may not be its own parent. Cheap, and it makes the one cycle
    # a single bad write can create unrepresentable rather than unlikely.
    sa.CheckConstraint(
        "parent_revision_id is null or parent_revision_id <> id",
        name="culture_revision_parent_is_not_self_check",
    ),
    # Section `body` (`0073_lineage`). The `culture` head gains none: it is a
    # pointer to this row.
    *_derived("culture_revision", per_row=False),
)

#: The chain read: one key's revisions, newest first. The head is
#: `culture.head_revision_id`; this index serves walking BACK from it, which is
#: the only other read this tier has.
IDX_CULTURE_REVISION_KEY_WRITTEN = sa.Index(
    "idx_culture_revision_key_written",
    CULTURE_REVISION.c.culture_key, sa.text("written_at DESC"), sa.text("id DESC"),
)

# Persist debounce state so restarting cannot reset the rate limit.
TAG_DEBOUNCE_STATE = sa.Table(
    "tag_debounce_state",
    METADATA,
    sa.Column("platform", sa.Text, primary_key=True),
    sa.Column("conversation_id", sa.Text, primary_key=True),
    sa.Column("last_allowed_at", sa.BigInteger, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
)

# One row per multi-turn invocation, carrying its own denominator: continuation_calls could be
# stripped and strip_calls were. A count without the denominator answers nothing.
REASONING_STRIP_LOG = sa.Table(
    "reasoning_strip_log",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("path", sa.Text, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    sa.Column("reasoning_effort", sa.Text, nullable=False),
    sa.Column("tag_id", sa.Text),
    sa.Column("model_calls", sa.Integer, nullable=False),
    sa.Column("continuation_calls", sa.Integer, nullable=False),
    sa.Column("strip_calls", sa.Integer, nullable=False),
    sa.Column("stripped_blocks", sa.Integer, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    # Reject inconsistent counts at storage so downstream totals remain reconcilable.
    sa.CheckConstraint(
        "continuation_calls >= 1 "
        "AND continuation_calls <= model_calls "
        "AND strip_calls >= 0 "
        "AND strip_calls <= continuation_calls "
        "AND stripped_blocks >= 0 "
        "AND ((strip_calls = 0) = (stripped_blocks = 0))",
        name="ck_reasoning_strip_log_counts",
    ),
    # NULL is the answer for a Dreamer run; "" is a writer that lost the tag
    # and did not say so.
    sa.CheckConstraint(
        "tag_id IS NULL OR tag_id <> ''",
        name="ck_reasoning_strip_log_tag_id_not_empty",
    ),
)

# The read this table exists for is «the rate on one path over one window», so
# the index is (path, created_at) rather than created_at alone.
IDX_REASONING_STRIP_LOG_PATH_TS = sa.Index(
    "idx_reasoning_strip_log_path_ts",
    REASONING_STRIP_LOG.c.path, REASONING_STRIP_LOG.c.created_at,
)


# Deduplicate public summons by comment mention. A row is claimed before the model runs, so
# two claims on one comment cannot both win.
INSTAGRAM_SUMMONS = sa.Table(
    "instagram_summons",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    # The claim key since 0067: the summons card's DM message id.
    sa.Column("message_id", sa.Text, nullable=False, unique=True),
    # Bound once the summoner's comment is found on the post; NULL before
    # that and forever on an unresolved / stale / ignored row. Still UNIQUE
    # (NULLs are distinct): one comment, one reply.
    sa.Column("comment_id", sa.Text, nullable=True, unique=True),
    sa.Column("media_id", sa.Text, nullable=False),
    sa.Column("shortcode", sa.Text, nullable=False),
    sa.Column("author_igid", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=True),
    sa.Column("mention_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "seen_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("reply_text", sa.Text, nullable=True),
    sa.Column("reply_comment_id", sa.Text, nullable=True),
    sa.Column("bridge_code", sa.Text, nullable=True),
    sa.Column("trace_id", sa.Text, nullable=True),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.CheckConstraint(
        "state IN ('claimed', 'unresolved', 'ignored_summoner', 'stale', "
        "'unreadable', 'silent', 'staged', 'flushing', 'published', 'refused', "
        "'capped', 'duplicate', 'ambiguous', 'failed')",
        name="ck_instagram_summons_state",
    ),
    sa.CheckConstraint(
        "mode IN ('dry_run', 'live')",
        name="ck_instagram_summons_mode",
    ),
)

# The reads that scan: the sweep (`state IN ('claimed', 'flushing')`) and the
# too_soon retry (`state = 'staged' AND mode = 'live'`).
IDX_INSTAGRAM_SUMMONS_STATE = sa.Index(
    "idx_instagram_summons_state",
    INSTAGRAM_SUMMONS.c.state, INSTAGRAM_SUMMONS.c.mode,
)


# Keep incoming stimuli distinct from the wakes that claim them.
STIMULUS = sa.Table(
    "stimulus",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("item", sa.Text, nullable=False),
    sa.Column("ref", sa.Text, nullable=False),
    sa.Column("platform", sa.Text),
    sa.Column("conversation_id", sa.Text),
    sa.Column("person_id", sa.Text),
    sa.Column(
        "cues", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("waits", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("at_ms", sa.BigInteger, nullable=False),
    sa.Column("due_ms", sa.BigInteger),
    # Round due milliseconds up to minute ticks so scheduling cannot fire early. Spelled with
    # mod: integer division truncates toward zero, wrong for a pre-epoch due_ms.
    sa.Column("due_tick", sa.BigInteger),
    sa.CheckConstraint(
        "due_tick IS NOT DISTINCT FROM (CASE WHEN due_ms IS NULL THEN NULL "
        "ELSE (due_ms / 60000) + CASE WHEN mod(due_ms, 60000) > 0 THEN 1 ELSE 0 END END)",
        name="ck_stimulus_due_tick",
    ),
    # System time (`_recorded_at`). The stimulus store states it
    # from the same clock the wake arithmetic runs on; the default covers a
    # writer that does not.
    _recorded_at(),
    # Written out, not read from `nora.domain.stimuli.STIMULUS_KINDS`: the
    # migration hardcodes it, and the parity gate ties the two.
    sa.CheckConstraint(
        "kind IN ('message', 'social', 'play', 'rollup', 'time', 'self', "
        "'observation')",
        name="ck_stimulus_kind",
    ),
)

#: The tick's read: one unit's stimuli past its watermark, in id order.
IDX_STIMULUS_UNIT_ID = sa.Index("idx_stimulus_unit_id", STIMULUS.c.unit, STIMULUS.c.id)

#: The pending read's two time branches, and last activity (`SqlStimulusStore.
#: view`): a stimulus due after the watermark's time bound; an undated one
#: recorded after it; a unit's newest person-authored item.
IDX_STIMULUS_UNIT_DUE = sa.Index(
    "idx_stimulus_unit_due", STIMULUS.c.unit, STIMULUS.c.due_tick,
    postgresql_where=STIMULUS.c.due_tick.isnot(None),
)
IDX_STIMULUS_UNIT_UNDATED_RECORDED = sa.Index(
    "idx_stimulus_unit_undated_recorded", STIMULUS.c.unit, STIMULUS.c.recorded_at,
    postgresql_where=STIMULUS.c.due_ms.is_(None),
)
IDX_STIMULUS_UNIT_MESSAGE_RECORDED = sa.Index(
    "idx_stimulus_unit_message_recorded", STIMULUS.c.unit, STIMULUS.c.recorded_at,
    postgresql_where=STIMULUS.c.kind == "message",
)

#: A `time` stimulus is raised once per occasion: the evaluator raises the
#: day's floors on every tick and relies on this to write each one once.
UQ_STIMULUS_TIME_REF = sa.Index(
    "uq_stimulus_time_ref", STIMULUS.c.unit, STIMULUS.c.ref,
    unique=True, postgresql_where=STIMULUS.c.kind == "time",
)

#: A Rollup stimulus is raised once per row it names: a later
#: run, or a rebuild recomputing the same row, finds it on record.
UQ_STIMULUS_ROLLUP_REF = sa.Index(
    "uq_stimulus_rollup_ref", STIMULUS.c.unit, STIMULUS.c.ref,
    unique=True, postgresql_where=STIMULUS.c.kind == "rollup",
)

#: A `social` stimulus is raised once per read it announces (0108): a pass
#: that finds the same read again writes nothing.
UQ_STIMULUS_SOCIAL_REF = sa.Index(
    "uq_stimulus_social_ref", STIMULUS.c.unit, STIMULUS.c.ref,
    unique=True, postgresql_where=STIMULUS.c.kind == "social",
)

#: The `self` stimuli standing for one self-wake (`item` is its `wake_ref`):
#: what `SqlStimulusStore.retract_self` takes back.
IDX_STIMULUS_UNIT_SELF_ITEM = sa.Index(
    "idx_stimulus_unit_self_item", STIMULUS.c.unit, STIMULUS.c.item,
    postgresql_where=STIMULUS.c.kind == "self",
)

# Preserve the evaluator's reason and stimulus range for every wake.
COGNITION_WAKE = sa.Table(
    "cognition_wake",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    # The watermark it read at its start (exclusive) and the one it would
    # leave (inclusive): the consumed range, for the operator's read-back.
    sa.Column("from_stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("through_stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("stimulus_count", sa.Integer, nullable=False),
    sa.Column("eligible_count", sa.Integer, nullable=False),
    sa.Column("oldest_pending_ms", sa.BigInteger),
    sa.Column("cut_cooldown", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("detail", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("at_ms", sa.BigInteger, nullable=False),
    _recorded_at(),
    # Only wakes created with a session hook await an outcome.
    sa.Column("tracked", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.CheckConstraint("mode IN ('live')", name="ck_cognition_wake_mode"),
    sa.CheckConstraint(
        "reason IN ('settled', 'strong_cue', 'rollup', 'batch', 'max_age', "
        "'time', 'self')",
        name="ck_cognition_wake_reason",
    ),
)

#: The watermark read: a unit's newest wake in a mode.
IDX_COGNITION_WAKE_UNIT_MODE_ID = sa.Index(
    "idx_cognition_wake_unit_mode_id",
    COGNITION_WAKE.c.unit, COGNITION_WAKE.c.mode, COGNITION_WAKE.c.id,
)

# Retain failures as well as successful polls to distinguish silence from an
# unavailable source.
COGNITION_SESSION = sa.Table(
    "cognition_session",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    # Wake IDs are provenance. A foreign key would block independent truncation of wake
    # history.
    sa.Column("wake_id", sa.BigInteger),
    sa.Column("started_at_ms", sa.BigInteger, nullable=False),
    sa.Column("from_stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("through_stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("situation", pg.JSONB, nullable=False),
    sa.Column("agenda", pg.JSONB, nullable=False),
    sa.Column("doctrine_sha256", sa.Text),
    sa.Column(
        "skill_versions", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column("config_revision_id", sa.BigInteger),
    sa.Column("model_id", sa.Text),
    sa.Column("model_route", sa.Text),
    _recorded_at(),
    sa.CheckConstraint("mode IN ('live')", name="ck_cognition_session_mode"),
)

IDX_COGNITION_SESSION_UNIT_ID = sa.Index(
    "idx_cognition_session_unit_id", COGNITION_SESSION.c.unit, COGNITION_SESSION.c.id,
)

# Legacy per-item close rows, retained for schema history and snapshots.
# Session outcomes no longer write this table.
COGNITION_SESSION_CLOSE = sa.Table(
    "cognition_session_close",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    # A close can be recorded without a session, so the session link is optional.
    sa.Column(
        "session_id", sa.BigInteger, sa.ForeignKey("cognition_session.id"), nullable=True,
    ),
    sa.Column("item_index", sa.Integer, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("strike", sa.Integer, nullable=False, server_default=sa.text("0")),
    _recorded_at(),
    sa.CheckConstraint(
        "reason IN ('written', 'no_change', 'waiting', 'covered', 'struck')",
        name="ck_cognition_session_close_reason",
    ),
)

IDX_COGNITION_SESSION_CLOSE_SESSION = sa.Index(
    "idx_cognition_session_close_session", COGNITION_SESSION_CLOSE.c.session_id,
)

# Append scheduling actions so moves and cancellations preserve the original intent.
COGNITION_SELF_WAKE = sa.Table(
    "cognition_self_wake",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column(
        "session_id", sa.BigInteger,
        sa.ForeignKey("cognition_session.id"), nullable=True,
    ),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("verb", sa.Text, nullable=False),
    sa.Column("wake_ref", sa.Text, nullable=True),
    sa.Column("transition", sa.Text, nullable=False),
    sa.Column("subject_rows", pg.JSONB, nullable=False),
    sa.Column("why", sa.Text, nullable=False),
    sa.Column("at_ms", sa.BigInteger, nullable=True),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("refusal_reason", sa.Text),
    sa.Column("refusal_detail", sa.Text),
    sa.Column("stimulus_id", sa.BigInteger),
    sa.Column("supersedes", sa.Text),
    _recorded_at(),
    sa.CheckConstraint(
        "verb IN ('wake_at', 'wake_move', 'wake_cancel', 'wake_fire')",
        name="ck_cognition_self_wake_verb",
    ),
    sa.CheckConstraint(
        "transition IN ('created', 'moved', 'cancelled', 'fired')",
        name="ck_cognition_self_wake_transition",
    ),
    sa.CheckConstraint(
        "outcome IN ('recorded', 'refused')", name="ck_cognition_self_wake_outcome",
    ),
    sa.CheckConstraint(
        "(outcome = 'recorded') OR (refusal_reason IS NOT NULL)",
        name="ck_cognition_self_wake_outcome_shape",
    ),
)

IDX_COGNITION_SELF_WAKE_UNIT_REF = sa.Index(
    "idx_cognition_self_wake_unit_ref",
    COGNITION_SELF_WAKE.c.unit, COGNITION_SELF_WAKE.c.wake_ref,
)

#: The bounded pending read and the per-day count: a unit's transitions since
#: an instant.
IDX_COGNITION_SELF_WAKE_UNIT_RECORDED = sa.Index(
    "idx_cognition_self_wake_unit_recorded",
    COGNITION_SELF_WAKE.c.unit, COGNITION_SELF_WAKE.c.recorded_at,
)

# Keep lifecycle outcomes and handoffs append-only for replay.
COGNITION_WAKE_OUTCOME = sa.Table(
    "cognition_wake_outcome",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("wake_id", sa.BigInteger, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("session_id", sa.BigInteger),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("detail", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("at_ms", sa.BigInteger, nullable=False),
    # Infrastructure failures back off the unit without striking human stimuli.
    sa.Column("cause", sa.Text, nullable=False, server_default=sa.text("'infra'")),
    _recorded_at(),
    sa.CheckConstraint(
        "outcome IN ('closed', 'failed', 'timeout', 'cancelled')",
        name="ck_cognition_wake_outcome_outcome",
    ),
    sa.CheckConstraint(
        "cause IN ('infra', 'agenda', 'none')", name="ck_cognition_wake_outcome_cause",
    ),
)

UQ_COGNITION_WAKE_OUTCOME_WAKE = sa.Index(
    "uq_cognition_wake_outcome_wake", COGNITION_WAKE_OUTCOME.c.wake_id, unique=True,
)

# Keep returned stimuli distinct from new arrivals on the next agenda.
COGNITION_CARRY = sa.Table(
    "cognition_carry",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("strike", sa.Integer, nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("waits", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("wake_id", sa.BigInteger, nullable=False),
    sa.Column("session_id", sa.BigInteger),
    _recorded_at(),
    sa.CheckConstraint(
        "state IN ('carried', 'released', 'struck')", name="ck_cognition_carry_state",
    ),
)

IDX_COGNITION_CARRY_UNIT_STIMULUS = sa.Index(
    "idx_cognition_carry_unit_stimulus",
    COGNITION_CARRY.c.unit, COGNITION_CARRY.c.stimulus_id, COGNITION_CARRY.c.id,
)

# Record withdrawal separately so moving or cancelling a self-wake preserves history.
STIMULUS_RETRACTION = sa.Table(
    "stimulus_retraction",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    _recorded_at(),
)

UQ_STIMULUS_RETRACTION_STIMULUS = sa.Index(
    "uq_stimulus_retraction_stimulus", STIMULUS_RETRACTION.c.stimulus_id, unique=True,
)

# Claim individual stimuli because a wake can skip items within its range.
STIMULUS_CLAIM = sa.Table(
    "stimulus_claim",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("stimulus_id", sa.BigInteger, nullable=False),
    sa.Column("wake_id", sa.BigInteger, nullable=False),
    _recorded_at(),
)

IDX_STIMULUS_CLAIM_STIMULUS = sa.Index("idx_stimulus_claim_stimulus", STIMULUS_CLAIM.c.stimulus_id)

IDX_STIMULUS_CLAIM_WAKE = sa.Index("idx_stimulus_claim_wake", STIMULUS_CLAIM.c.wake_id)

# Materialize stimuli still eligible for processing so pending reads avoid consumed
# history. A stimulus_id of 0 marks the seed, so a consumed mode does not re-seed.
STIMULUS_PENDING = sa.Table(
    "stimulus_pending",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("stimulus_id", sa.BigInteger, nullable=False),
    _recorded_at(),
)

UQ_STIMULUS_PENDING = sa.Index(
    "uq_stimulus_pending", STIMULUS_PENDING.c.unit, STIMULUS_PENDING.c.mode,
    STIMULUS_PENDING.c.stimulus_id, unique=True,
)

SOURCE_HEALTH = sa.Table(
    "source_health",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("scope", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("event", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("detail", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("at_ms", sa.BigInteger, nullable=False),
    _recorded_at(),
    # Units admitted when it was read; NULL for a row stored before any were recorded.
    sa.Column("units", pg.ARRAY(sa.Text)),
    sa.Column("revoked", sa.Boolean, nullable=False, server_default=sa.text("false")),
    sa.Column("registrations", pg.JSONB),  # Each unit's retired graph id, for older denials.
    sa.CheckConstraint("event IN ('poll', 'transition')", name="ck_source_health_event"),
    # «was this source healthy over [a, b]» reads one scope of a source by time.
    sa.Index("idx_source_health_scope_at", "source", "scope", "at_ms", "id"),
)

# --- system time -----------------------------------------------------------
# System time records when Nora held each version, independently of when the event
# occurred.
ROW_HISTORY = sa.Table(
    "row_history",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("table_name", sa.Text, nullable=False),
    sa.Column("row_key", pg.JSONB, nullable=False),
    sa.Column("op", sa.Text, nullable=False),
    sa.Column("image", pg.JSONB, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_by", sa.BigInteger, nullable=True),
    sa.CheckConstraint(
        "op IN ('backfill', 'insert', 'update', 'delete')",
        name="row_history_op_is_known_check",
    ),
    sa.CheckConstraint(
        "(superseded_at IS NULL) = (superseded_by IS NULL)",
        name="row_history_supersession_is_whole_check",
    ),
)

#: At most ONE open version per row: the trigger closes the previous version
#: before it inserts the next, and this is what makes a second open version a
#: constraint violation rather than an as-of read that returns two heads.
IDX_ROW_HISTORY_OPEN = sa.Index(
    "uq_row_history_open",
    ROW_HISTORY.c.table_name, ROW_HISTORY.c.row_key,
    unique=True,
    postgresql_where=ROW_HISTORY.c.superseded_at.is_(None),
)

#: One row's chain, oldest first: the trigger's close and a chain read.
IDX_ROW_HISTORY_KEY = sa.Index(
    "idx_row_history_key",
    ROW_HISTORY.c.table_name, ROW_HISTORY.c.row_key, ROW_HISTORY.c.recorded_at,
)

#: The as-of read: every version of one table recorded at or before T.
IDX_ROW_HISTORY_TABLE_RECORDED = sa.Index(
    "idx_row_history_table_recorded",
    ROW_HISTORY.c.table_name, ROW_HISTORY.c.recorded_at,
)

# Share identical instruction and config text across revisions by digest.
REVISION_BLOB = sa.Table(
    "revision_blob",
    METADATA,
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("content", sa.Text, nullable=False),
    _recorded_at(),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="revision_blob_sha256_check"),
)

# Record each process load so repeated use of identical instructions is observable.
DOCTRINE_REVISION = sa.Table(
    "doctrine_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("corpus", sa.Text, nullable=False),
    sa.Column("content_sha256", sa.Text, nullable=False),
    sa.Column("assembled_sha256", sa.Text, nullable=True),
    sa.Column("files", pg.JSONB, nullable=False),
    sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""),
    _recorded_at(),
    sa.CheckConstraint(
        "corpus IN ('doctrine', 'dreamer')", name="doctrine_revision_corpus_check",
    ),
)

IDX_DOCTRINE_REVISION_CORPUS_LOADED = sa.Index(
    "idx_doctrine_revision_corpus_loaded",
    DOCTRINE_REVISION.c.corpus, DOCTRINE_REVISION.c.loaded_at,
)

#: One row per config file per load (at start, and each accepted `policy.toml`/`identity.toml`
#: reload that changed it), keyed to `revision_blob` by content hash. File `circles` is the
#: managed circles' membership, one row per change (`nora.app.audience.RecordingCircles`).
CONFIG_REVISION = sa.Table(
    "config_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("file", sa.Text, nullable=False),
    sa.Column("path", sa.Text, nullable=False),
    sa.Column("content_sha256", sa.Text, nullable=False),
    sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""),
    _recorded_at(),
    sa.CheckConstraint(
        "file IN ('config.toml', 'policy.toml', 'identity.toml', 'circles')",
        name="config_revision_file_check",
    ),
)

IDX_CONFIG_REVISION_FILE_LOADED = sa.Index(
    "idx_config_revision_file_loaded",
    CONFIG_REVISION.c.file, CONFIG_REVISION.c.loaded_at,
)

# Bind each process start to its code version, including packaged skills.
DEPLOY_REVISION = sa.Table(
    "deploy_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("manifest_status", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=True),
    sa.Column("git_sha", sa.Text, nullable=True),
    sa.Column("built_at", sa.Text, nullable=True),
    sa.Column("image_id", sa.Text, nullable=True),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""),
    _recorded_at(),
    sa.CheckConstraint(
        "manifest_status IN ('ok', 'absent', 'unreadable')",
        name="deploy_revision_manifest_status_check",
    ),
)

# Assessment reports and metrics stay separate from memory.
ASSESS_REPORT = sa.Table(
    "assess_report",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("run_at_ms", sa.BigInteger, nullable=False),
    sa.Column(
        "results", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"),
    ),
    _recorded_at(),
    sa.CheckConstraint(
        "kind IN ('nightly_dq')", name="ck_assess_report_kind",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(results) = 'array'", name="ck_assess_report_results_shape",
    ),
)

IDX_ASSESS_REPORT_KIND_RUN = sa.Index(
    "idx_assess_report_kind_run", ASSESS_REPORT.c.kind, ASSESS_REPORT.c.run_at_ms,
)


# Nora records start and finish under one operation ID so interrupted calls remain
# visible. Database triggers protect the append-only audit beyond metadata constraints.
COMPUTER_EVENTS = sa.Table(
    "computer_events",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("operation_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("phase", sa.Text, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("requester_person_id", sa.Text, nullable=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("conversation_type", sa.Text, nullable=False),
    sa.Column("tag_id", sa.Text, nullable=False),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("tool", sa.Text, nullable=False),
    sa.Column("path", sa.Text, nullable=False),
    sa.Column("trace_id", sa.Text, nullable=False),
    sa.Column("span_id", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column(
        "request", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column(
        "result", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column(
        "output_ref", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"),
    ),
    # Keep the session reference optional so calls outside sessions remain auditable.
    sa.Column("session_id", pg.UUID(as_uuid=True), nullable=True),
    # Both vocabularies read from `nora.domain.computer_events`, never
    # restated.
    sa.CheckConstraint(
        f"actor IN ({', '.join(repr(a) for a in sorted(COMPUTER_ACTORS))}) "
        f"OR (starts_with(actor, '{DREAMER_ACTOR_PREFIX}') "
        f"AND length(actor) > {len(DREAMER_ACTOR_PREFIX)})",
        name="ck_computer_events_actor",
    ),
    sa.CheckConstraint(
        f"path IN ({', '.join(repr(p) for p in sorted(COMPUTER_CALL_PATHS))})",
        name="ck_computer_events_path",
    ),
    sa.CheckConstraint(
        f"phase IN ({', '.join(repr(p) for p in sorted(COMPUTER_PHASES))})",
        name="ck_computer_events_phase",
    ),
    sa.CheckConstraint(
        "(phase = 'started' AND finished_at IS NULL) OR "
        "(phase = 'finished' AND finished_at IS NOT NULL "
        "AND finished_at >= started_at)",
        name="ck_computer_events_phase_times",
    ),
    sa.UniqueConstraint(
        "operation_id", "phase", name="uq_computer_events_operation_phase",
    ),
)

# PostgreSQL can scan this ascending composite backwards.
IDX_COMPUTER_EVENTS_CONV_TS = sa.Index(
    "idx_computer_events_conv_ts",
    COMPUTER_EVENTS.c.conversation_id, COMPUTER_EVENTS.c.created_at,
)

# A session's rows, for its derived progress (`for_session`).
IDX_COMPUTER_EVENTS_SESSION_TS = sa.Index(
    "idx_computer_events_session_ts",
    COMPUTER_EVENTS.c.session_id, COMPUTER_EVENTS.c.created_at,
)


# Derive task ownership in code within the room so model output cannot choose another
# room's session.
COMPUTER_SESSIONS = sa.Table(
    "computer_sessions",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("objective", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column(
        "stopped_at_detail", pg.JSONB, nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("expired_reason", sa.Text, nullable=True),
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("created_by_tag", sa.Text, nullable=False),
    sa.CheckConstraint(
        f"status IN ({', '.join(repr(x) for x in sorted(COMPUTER_SESSION_STATUSES))})",
        name="ck_computer_sessions_status",
    ),
    sa.CheckConstraint(
        "(status = 'open' AND expired_at IS NULL AND expired_reason IS NULL) OR "
        "(status = 'expired' AND expired_at IS NOT NULL AND expired_reason IS NOT NULL)",
        name="ck_computer_sessions_expiry",
    ),
    sa.CheckConstraint(
        "expired_reason IS NULL OR expired_reason IN "
        f"({', '.join(repr(x) for x in sorted(COMPUTER_EXPIRY_REASONS))})",
        name="ck_computer_sessions_expired_reason",
    ),
    sa.CheckConstraint(
        f"actor IN ({', '.join(repr(a) for a in sorted(COMPUTER_ACTORS))}) "
        f"OR (starts_with(actor, '{DREAMER_ACTOR_PREFIX}') "
        f"AND length(actor) > {len(DREAMER_ACTOR_PREFIX)})",
        name="ck_computer_sessions_actor",
    ),
)

# ONE open session per room: what makes «a call in a room with no open
# session opens exactly one» hold under two concurrent calls.
UQ_COMPUTER_SESSIONS_OPEN_SCOPE = sa.Index(
    "uq_computer_sessions_open_scope", COMPUTER_SESSIONS.c.scope,
    unique=True, postgresql_where=sa.text("status = 'open'"),
)

IDX_COMPUTER_SESSIONS_ROOM = sa.Index(
    "idx_computer_sessions_room",
    COMPUTER_SESSIONS.c.conversation_id, COMPUTER_SESSIONS.c.last_activity_at,
)


# Preserve custody evidence for each file exported from the computer.
COMPUTER_EXPORTS = sa.Table(
    "computer_exports",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("path", sa.Text, nullable=False),
    sa.Column("destination", sa.Text, nullable=False),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    sa.Column("media_type", sa.Text, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("tag_id", sa.Text, nullable=False),
    sa.Column("operation_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("artifact_id", sa.Text, nullable=True),
    sa.Column("url", sa.Text, nullable=True),
    sa.Column("revised", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("blob_key", sa.Text, nullable=True),
    sa.Column("session_id", pg.UUID(as_uuid=True), nullable=True),
    sa.CheckConstraint(
        f"destination IN ({', '.join(repr(d) for d in sorted(COMPUTER_EXPORT_DESTINATIONS))})",
        name="ck_computer_exports_destination",
    ),
    sa.CheckConstraint(
        "(destination = 'link' AND artifact_id IS NOT NULL AND url IS NOT NULL) OR "
        "(destination <> 'link' AND artifact_id IS NULL AND NOT revised "
        "AND blob_key IS NOT NULL)",
        name="ck_computer_exports_target",
    ),
)

# The ownership read (`for_artifact`: the first row of an artifact).
IDX_COMPUTER_EXPORTS_ARTIFACT = sa.Index(
    "idx_computer_exports_artifact",
    COMPUTER_EXPORTS.c.artifact_id, COMPUTER_EXPORTS.c.created_at,
)


# Persist execution intent before queueing to recover per-scope order after
# interruption.
COMPUTER_TASKS = sa.Table(
    "computer_tasks",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("payload", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("origin", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("result", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("parent", pg.UUID(as_uuid=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint(
        f"status IN ({', '.join(repr(x) for x in sorted(COMPUTER_TASK_STATUSES))})",
        name="ck_computer_tasks_status",
    ),
    sa.CheckConstraint(
        f"kind IN ({', '.join(repr(x) for x in sorted(COMPUTER_TASK_KINDS))})",
        name="ck_computer_tasks_kind",
    ),
)

IDX_COMPUTER_TASKS_OPEN = sa.Index(
    "idx_computer_tasks_scope_open",
    COMPUTER_TASKS.c.scope, COMPUTER_TASKS.c.created_at,
    postgresql_where=sa.text("status IN ('queued','running')"),
)


# `browser_tasks` — which task owns which CDP target on which VM instance
# (`nora.domain.browser_tasks`, migration `0147`): continuation binding, the
# population the four-target cap counts, and stale-instance expiry.
BROWSER_TASKS = sa.Table(
    "browser_tasks",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("task_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("instance", sa.Text, nullable=False),
    sa.Column("target_id", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("via", sa.Text, nullable=False, server_default="task"),
    sa.Column("last_url", sa.Text, nullable=False, server_default=""),
    sa.Column("last_title", sa.Text, nullable=False, server_default=""),
    sa.Column("detail", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(
        f"status IN ({', '.join(repr(x) for x in sorted(BROWSER_TAB_STATUSES))})",
        name="ck_browser_tasks_status",
    ),
    sa.UniqueConstraint("scope", "instance", "target_id", name="uq_browser_tasks_target"),
)

IDX_BROWSER_TASKS_OPEN = sa.Index(
    "idx_browser_tasks_scope_open",
    BROWSER_TASKS.c.scope, BROWSER_TASKS.c.instance,
    postgresql_where=sa.text("status = 'open'"),
)

IDX_COMPUTER_EXPORTS_ROOM = sa.Index(
    "idx_computer_exports_room",
    COMPUTER_EXPORTS.c.conversation_id, COMPUTER_EXPORTS.c.created_at,
)

# Keep code challenges separate from verification attempts so unsuccessful attempts
# remain countable. The code is never stored: code_hash is an HMAC-SHA256 under a server
# secret, so these rows cannot be turned back into a code.
OTP_CHALLENGE = sa.Table(
    "otp_challenge",
    METADATA,
    sa.Column("challenge_id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("purpose", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_proof", pg.JSONB(none_as_null=True)),
    sa.Column("code_hash", sa.Text, nullable=False),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    _recorded_at(),
    sa.CheckConstraint("purpose IN ('sign_in', 'adopt')", name="ck_otp_challenge_purpose"),
    sa.CheckConstraint(
        "platform IN ('signal', 'whatsapp')", name="ck_otp_challenge_platform",
    ),
    sa.CheckConstraint("code_hash ~ '^[0-9a-f]{64}$'", name="ck_otp_challenge_code_hash"),
    sa.CheckConstraint("expires_at > issued_at", name="ck_otp_challenge_expiry"),
)
IDX_OTP_CHALLENGE_PERSON = sa.Index(
    "idx_otp_challenge_person",
    OTP_CHALLENGE.c.person_id, OTP_CHALLENGE.c.purpose, OTP_CHALLENGE.c.issued_at,
)

OTP_ATTEMPT = sa.Table(
    "otp_attempt",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    # No foreign key, for the reason `documents` gives: a restore copies the
    # append-only tables in no particular order.
    sa.Column("challenge_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("ok", sa.Boolean, nullable=False),
    sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
    _recorded_at(),
)
# One successful attempt per challenge, decided by Postgres: two requests carrying
# the right code at the same moment cannot both sign in.
UQ_OTP_ATTEMPT_OK = sa.Index(
    "uq_otp_attempt_ok", OTP_ATTEMPT.c.challenge_id,
    unique=True, postgresql_where=OTP_ATTEMPT.c.ok,
)

# Preserve the outcomes behind each revision of a learned practice.
LESSON = sa.Table(
    "lesson",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    _recorded_at(),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_lesson_has_a_unit"),
)
IDX_LESSON_UNIT = sa.Index("idx_lesson_unit", LESSON.c.unit)

#: The database ceiling on a lesson body, above the writer's cap
#: (`nora.domain.lessons.LESSON_BODY_MAX_CHARS`) the way `CULTURE_BODY_CEILING_CHARS`
#: is above `BODY_MAX_CHARS`: this number says "the row is corrupt".
LESSON_BODY_CEILING_CHARS = 2_000

LESSON_REVISION = sa.Table(
    "lesson_revision",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("lesson_id", pg.UUID(as_uuid=False), nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("body", sa.Text, nullable=False),
    sa.Column("citations", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("retired_by", sa.Text),
    sa.Column("relearn_after", sa.BigInteger),
    sa.Column("note", sa.Text),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    sa.Column("established_by", sa.Text, nullable=False),
    sa.Column("instruction_sha256", sa.Text),
    sa.Column("model", sa.Text),
    _recorded_at(),
    sa.CheckConstraint("seq >= 1", name="ck_lesson_revision_seq"),
    sa.CheckConstraint("length(btrim(body)) > 0", name="ck_lesson_revision_has_a_body"),
    sa.CheckConstraint(
        f"length(body) <= {LESSON_BODY_CEILING_CHARS}", name="ck_lesson_revision_body_ceiling",
    ),
    sa.CheckConstraint(
        "cardinality(citations) >= 1", name="ck_lesson_revision_cites_something",
    ),
    sa.CheckConstraint("state IN ('active', 'retired')", name="ck_lesson_revision_state"),
    sa.CheckConstraint(
        "(state = 'retired') = (retired_by IS NOT NULL)", name="ck_lesson_revision_retired_by",
    ),
    sa.CheckConstraint(
        "retired_by IS NULL OR retired_by IN ('session', 'operator')",
        name="ck_lesson_revision_retired_by_who",
    ),
    sa.CheckConstraint(
        "(retired_by = 'operator') = (relearn_after IS NOT NULL)",
        name="ck_lesson_revision_relearn_after",
    ),
    sa.CheckConstraint(
        "length(btrim(established_by)) > 0", name="ck_lesson_revision_names_its_writer",
    ),
    sa.CheckConstraint(
        "instruction_sha256 IS NULL OR instruction_sha256 ~ '^[0-9a-f]{64}$'",
        name="ck_lesson_revision_instruction_sha256",
    ),
)
# One revision per (lesson, seq), decided by Postgres: two writers appending to one
# lesson at the same moment cannot both take the next `seq`.
UQ_LESSON_REVISION_SEQ = sa.Index(
    "uq_lesson_revision_seq", LESSON_REVISION.c.lesson_id, LESSON_REVISION.c.seq, unique=True,
)

# `0101_self_tension`: a lesson the doctrine check
# refused because it would loosen or contradict a LAW rule, with the rule quoted.
# OPERATOR-ONLY: no read tool returns a row and no block renders one.
SELF_TENSION = sa.Table(
    "self_tension",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("doctrine_file", sa.Text, nullable=False),
    sa.Column("doctrine_line", sa.Integer, nullable=False),
    sa.Column("doctrine_text", sa.Text, nullable=False),
    sa.Column("would_have_said", sa.Text, nullable=False),
    sa.Column("citations", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("why", sa.Text, nullable=False),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    sa.Column("established_by", sa.Text, nullable=False),
    sa.Column("instruction_sha256", sa.Text),
    sa.Column("model", sa.Text),
    sa.Column("check_model", sa.Text),
    _recorded_at(),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_self_tension_has_a_unit"),
    sa.CheckConstraint("source IN ('lesson', 'skill')", name="ck_self_tension_source"),
    sa.CheckConstraint(
        "length(btrim(doctrine_text)) > 0", name="ck_self_tension_quotes_the_law",
    ),
    sa.CheckConstraint(
        "length(btrim(would_have_said)) > 0", name="ck_self_tension_says_what_it_would",
    ),
    sa.CheckConstraint(
        "length(btrim(established_by)) > 0", name="ck_self_tension_names_its_writer",
    ),
)
IDX_SELF_TENSION_UNIT = sa.Index(
    "idx_self_tension_unit", SELF_TENSION.c.unit, SELF_TENSION.c.written_at,
)

# Keep settled unit knowledge with its revision history.
MEMO = sa.Table(
    "memo",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("created_at", sa.BigInteger, nullable=False),
    _recorded_at(),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_memo_has_a_unit"),
)
IDX_MEMO_UNIT = sa.Index("idx_memo_unit", MEMO.c.unit)

# Allow storage headroom above memo writer limits.
MEMO_TITLE_CEILING_CHARS = 200
MEMO_BODY_CEILING_CHARS = 4_000

MEMO_REVISION = sa.Table(
    "memo_revision",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("memo_id", pg.UUID(as_uuid=False), nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("body", sa.Text, nullable=False),
    sa.Column("citations", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    sa.Column("established_by", sa.Text, nullable=False),
    sa.Column("model", sa.Text),
    _recorded_at(),
    sa.CheckConstraint("seq >= 1", name="ck_memo_revision_seq"),
    sa.CheckConstraint("length(btrim(title)) > 0", name="ck_memo_revision_has_a_title"),
    sa.CheckConstraint(
        f"length(title) <= {MEMO_TITLE_CEILING_CHARS}", name="ck_memo_revision_title_ceiling",
    ),
    sa.CheckConstraint("length(btrim(body)) > 0", name="ck_memo_revision_has_a_body"),
    sa.CheckConstraint(
        f"length(body) <= {MEMO_BODY_CEILING_CHARS}", name="ck_memo_revision_body_ceiling",
    ),
    sa.CheckConstraint(
        "cardinality(citations) >= 1", name="ck_memo_revision_cites_something",
    ),
    sa.CheckConstraint(
        "mode IN ('told', 'deduced', 'abduced')", name="ck_memo_revision_mode",
    ),
    sa.CheckConstraint("state IN ('kept', 'withdrawn')", name="ck_memo_revision_state"),
    sa.CheckConstraint(
        "length(btrim(established_by)) > 0", name="ck_memo_revision_names_its_writer",
    ),
)
# One revision per (memo, seq), decided by Postgres: two writers appending to one
# memo at the same moment cannot both take the next `seq`.
UQ_MEMO_REVISION_SEQ = sa.Index(
    "uq_memo_revision_seq", MEMO_REVISION.c.memo_id, MEMO_REVISION.c.seq, unique=True,
)

# The index is a rebuildable projection. Source stores remain authoritative.
MEMORY_NODE = sa.Table(
    "memory_node",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("source_id", sa.Text, nullable=False),
    sa.Column("unit", sa.Text),
    sa.Column("origin_room", sa.Text),
    sa.Column("persons", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'::text[]")),
    sa.Column("exclude_persons", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'::text[]")),
    sa.Column("lineage", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("sha256", sa.Text),
    sa.Column("text", sa.Text, nullable=False, server_default=sa.text("''")),
    sa.Column("at_ms", sa.BigInteger),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'live'")),
    sa.Column(
        "projected_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    # Retain the time a vector became due unless the embedding input changes.
    sa.Column(
        "owed_since", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    # Clear stale vector metadata together so the node itself identifies outstanding
    # embedding work.
    sa.Column("embedding", HALFVEC(EMBEDDING_DIMENSIONS)),
    sa.Column("embedding_model", sa.Text),
    sa.Column("embedded_at", sa.BigInteger),
    sa.Column("embed_attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("embed_error", sa.Text),
    sa.Column("embed_input", sa.Text),
    sa.UniqueConstraint("kind", "source_id", name="uq_memory_node_kind_source"),
    sa.CheckConstraint(f"kind IN ({_in_list(MEMORY_NODE_KINDS)})", name="ck_memory_node_kind"),
    sa.CheckConstraint(
        f"state IN ({_in_list(MEMORY_NODE_STATES)})", name="ck_memory_node_state",
    ),
    # A node that is not an entity carries a scope, or no read could ever place
    # it and it would be either invisible or visible everywhere.
    sa.CheckConstraint(
        f"kind IN ({_in_list(MEMORY_HUB_KINDS)}) "
        "OR unit IS NOT NULL OR origin_room IS NOT NULL "
        "OR cardinality(persons) > 0",
        name="ck_memory_node_has_a_scope",
    ),
    sa.CheckConstraint(
        f"embed_input IS NULL OR embed_input IN ({_in_list(MEMORY_EMBED_INPUTS)})",
        name="ck_memory_node_embed_input",
    ),
)
IDX_MEMORY_NODE_UNIT = sa.Index("idx_memory_node_unit", MEMORY_NODE.c.unit)
IDX_MEMORY_NODE_ORIGIN_ROOM = sa.Index("idx_memory_node_origin_room", MEMORY_NODE.c.origin_room)
#: `reproject_media`'s seek: a reading lands by `sha256`, and every attachment
#: of those bytes takes it.
IDX_MEMORY_NODE_SHA256 = sa.Index("idx_memory_node_sha256", MEMORY_NODE.c.sha256)
#: The lexical seed, for `idx_messages_body_trgm`'s reason.
IDX_MEMORY_NODE_TEXT_TRGM = sa.Index(
    "idx_memory_node_text_trgm", MEMORY_NODE.c.text,
    postgresql_using="gin", postgresql_ops={"text": "gin_trgm_ops"},
)
# Search the leading 256 dimensions with HNSW and rescore on all 2048. Alembic cannot
# compare this expression index.
IDX_MEMORY_NODE_EMBEDDING_256 = sa.Index(
    "idx_memory_node_embedding_256",
    sa.cast(
        sa.func.subvector(MEMORY_NODE.c.embedding, 1, EMBEDDING_INDEXED_DIMENSIONS),
        HALFVEC(EMBEDDING_INDEXED_DIMENSIONS),
    ).label("embedding_256"),
    postgresql_using="hnsw",
    postgresql_ops={"embedding_256": "halfvec_cosine_ops"},
)
#: The embedding worker's pick (`nora.infra.sql.memory_index.embed_pick`): the
#: Live, unembedded nodes in pick order. Keep the same literals in generic plans
#: and in the index (whose DESC order is checked by `EXPECTED_DESC_INDEXES`).
MEMORY_NODE_EMBEDDABLE = sa.and_(
    MEMORY_NODE.c.state == sa.literal("live", literal_execute=True),
    MEMORY_NODE.c.kind.in_([sa.literal(k, literal_execute=True) for k in MEMORY_EMBEDDED_KINDS]),
)
IDX_MEMORY_NODE_UNEMBEDDED = sa.Index(
    "idx_memory_node_unembedded", MEMORY_NODE.c.embed_attempts, sa.text("id DESC"),
    postgresql_where=sa.and_(MEMORY_NODE.c.embedding.is_(None), MEMORY_NODE_EMBEDDABLE),
)

#: Ends named by `(kind, source_id)`, so an edge outlives a rebuild that
#: renumbers nodes; no foreign key, because every hop joins `memory_node` and an
#: edge whose end is gone drops itself.
MEMORY_EDGE = sa.Table(
    "memory_edge",
    METADATA,
    sa.Column("src_kind", sa.Text, nullable=False),
    sa.Column("src_id", sa.Text, nullable=False),
    sa.Column("rel", sa.Text, nullable=False),
    sa.Column("dst_kind", sa.Text, nullable=False),
    sa.Column("dst_id", sa.Text, nullable=False),
    sa.Column("provenance", sa.Text, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.PrimaryKeyConstraint(
        "src_kind", "src_id", "rel", "dst_kind", "dst_id", name="memory_edge_pkey",
    ),
    sa.CheckConstraint(f"rel IN ({_in_list(MEMORY_RELATIONS)})", name="ck_memory_edge_rel"),
)
IDX_MEMORY_EDGE_DST = sa.Index(
    "idx_memory_edge_dst", MEMORY_EDGE.c.dst_kind, MEMORY_EDGE.c.dst_id,
)

#: A projection that failed inside its store's write: the write stood,
#: and the source waits here for the next pass.
MEMORY_PROJECTION_QUEUE = sa.Table(
    "memory_projection_queue",
    METADATA,
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("source_id", sa.Text, nullable=False),
    sa.Column(
        "first_failed_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("1")),
    sa.Column("last_error", sa.Text, nullable=False),
    sa.PrimaryKeyConstraint("kind", "source_id", name="memory_projection_queue_pkey"),
)

#: One row (`id` is a true-only key), seeded `never` by the migration.
MEMORY_INDEX_STATE = sa.Table(
    "memory_index_state",
    METADATA,
    sa.Column("id", sa.Boolean, primary_key=True, server_default=sa.text("true")),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True)),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Column("unprojected", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.CheckConstraint("id", name="ck_memory_index_state_one_row"),
    sa.CheckConstraint(
        "status IN ('never', 'building', 'complete')", name="ck_memory_index_state_status",
    ),
)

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
    _recorded_at(),
    # The read that recorded it (0108): the `social` stimulus a read raises
    # waits for that read's items alone. NULL on a row recorded before it.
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
    _recorded_at(),
    # 0111: a back-fill page's next cursor (null: the walk ended there).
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
    _recorded_at(),
    # A NULL place on a place change means removal. Other change kinds never carry a
    # place.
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
    _recorded_at(),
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
    _recorded_at(),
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
    _recorded_at(),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_blob_tombstone_sha256"),
    sa.CheckConstraint("kind IN ('story_frame')", name="ck_blob_tombstone_kind"),
    sa.CheckConstraint(
        "reason IN ('embedded', 'hard_limit')", name="ck_blob_tombstone_reason",
    ),
)
IDX_BLOB_TOMBSTONE_SHA = sa.Index(
    "idx_blob_tombstone_sha", BLOB_TOMBSTONE.c.sha256, BLOB_TOMBSTONE.c.recorded_at,
)


# Keep profile lines independently attributable within each profile.
PROFILE = sa.Table(
    "profile",
    METADATA,
    sa.Column("key", sa.Text, primary_key=True),
    sa.Column("entity_kind", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("revision", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_at", sa.BigInteger, nullable=False),
    # When the account's own session last settled it (`apply_decay`): a
    # turn's `told` line written after it is pending (0120).
    sa.Column("settled_at", sa.BigInteger),
    sa.CheckConstraint("length(btrim(key)) > 0", name="ck_profile_has_a_key"),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_profile_has_a_unit"),
    sa.CheckConstraint(
        "entity_kind IN ('human', 'nora', 'agent', 'room', 'unit')",
        name="ck_profile_entity_kind",
    ),
    sa.CheckConstraint("revision >= 0", name="ck_profile_revision"),
)

PROFILE_LINE = sa.Table(
    "profile_line",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True),
    sa.Column("profile_key", sa.Text, nullable=False),
    sa.Column("part", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("content", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("location", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("source_medium", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("strength", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("mode", sa.Text, nullable=False),
    sa.Column("citations", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("draws_on", pg.ARRAY(pg.UUID(as_uuid=False)), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("told_by", sa.Text),
    sa.Column("prediction", sa.Text),
    sa.Column("prediction_observable", sa.Text),
    sa.Column("prediction_window_end", sa.BigInteger),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("verdict", sa.Text),
    sa.Column("verdict_by", sa.Text),
    sa.Column("verdict_at", sa.BigInteger),
    sa.Column("supersedes", pg.UUID(as_uuid=False)),
    sa.Column("support_count", sa.Integer, nullable=False),
    sa.Column("last_supported_at", sa.BigInteger),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("exclude_persons", pg.ARRAY(sa.Text), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("as_of", sa.BigInteger),
    sa.Column("fact_key", sa.Text),
    sa.Column("fact_value", pg.JSONB),
    sa.Column("valid_from", sa.BigInteger),
    sa.Column("valid_until", sa.BigInteger),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    sa.Column("written_by_session", sa.Text, nullable=False),
    _recorded_at(),
    sa.CheckConstraint(
        "part IN ('facts', 'traits', 'guesses')", name="ck_profile_line_part",
    ),
    sa.CheckConstraint(
        "(part = 'facts' AND kind IN ('name', 'role', 'relationship', 'attribute', "
        "'instruction', 'purpose', 'norm')) OR (part = 'traits' AND kind IN "
        "('trait', 'topic', 'habit', 'skill', 'preference', 'disposition', 'style', "
        "'value', 'social', 'goal')) "
        "OR (part = 'guesses' AND kind = 'explanation')",
        name="ck_profile_line_kind_part",
    ),
    sa.CheckConstraint(
        "(part = 'facts' AND mode IN ('told', 'deduced')) "
        "OR (part = 'traits' AND mode IN ('deduced', 'induced')) "
        "OR (part = 'guesses' AND mode = 'abduced')",
        name="ck_profile_line_mode_part",
    ),
    sa.CheckConstraint(
        "length(btrim(text)) > 0 AND length(text) <= 300", name="ck_profile_line_text",
    ),
    sa.CheckConstraint("cardinality(citations) >= 1", name="ck_profile_line_cites"),
    sa.CheckConstraint(
        "(mode = 'told') = (told_by IS NOT NULL)", name="ck_profile_line_told_by",
    ),
    sa.CheckConstraint(
        "CASE WHEN mode = 'abduced' THEN prediction IS NOT NULL "
        "AND prediction_observable IS NOT NULL AND prediction_window_end IS NOT NULL "
        "ELSE prediction IS NULL AND prediction_observable IS NULL "
        "AND prediction_window_end IS NULL END",
        name="ck_profile_line_prediction",
    ),
    sa.CheckConstraint(
        "mode IN ('deduced', 'abduced') OR cardinality(draws_on) = 0",
        name="ck_profile_line_draws_on",
    ),
    sa.CheckConstraint(
        "mode <> 'deduced' OR cardinality(citations) + cardinality(draws_on) >= 2",
        name="ck_profile_line_deduced_premises",
    ),
    sa.CheckConstraint(
        "mode <> 'abduced' OR cardinality(draws_on) >= 1",
        name="ck_profile_line_abduced_explains",
    ),
    sa.CheckConstraint(
        "state IN ('current', 'disputed', 'outranked', 'hidden', 'superseded', "
        "'retired', 'refuted')",
        name="ck_profile_line_state",
    ),
    sa.CheckConstraint(
        "(part = 'guesses') = (verdict IS NOT NULL)", name="ck_profile_line_verdict_part",
    ),
    sa.CheckConstraint(
        "verdict IS NULL OR verdict IN ('open', 'confirmed', 'refuted', 'expired', 'unknown')",
        name="ck_profile_line_verdict",
    ),
    sa.CheckConstraint(
        "(verdict_by IS NULL) = (verdict_at IS NULL)", name="ck_profile_line_verdict_by",
    ),
    sa.CheckConstraint(
        "supersedes IS NULL OR supersedes <> id", name="ck_profile_line_not_self",
    ),
    sa.CheckConstraint("support_count >= 1", name="ck_profile_line_support_count"),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_profile_line_has_a_unit"),
    sa.CheckConstraint(
        "length(btrim(written_by_session)) > 0", name="ck_profile_line_names_its_writer",
    ),
)
IDX_PROFILE_LINE_KEY = sa.Index(
    "idx_profile_line_key", PROFILE_LINE.c.profile_key, PROFILE_LINE.c.written_at,
)
# A line is superseded at most once: two writers replacing the same line at
# the same moment cannot both land, the loser raises (a forked chain is
# unrepresentable rather than unlikely).
UQ_PROFILE_LINE_SUPERSEDES = sa.Index(
    "uq_profile_line_supersedes", PROFILE_LINE.c.supersedes, unique=True,
    postgresql_where=PROFILE_LINE.c.supersedes.isnot(None),
)

# Record disputes without overwriting the challenged profile evidence.
PROFILE_DISPUTE = sa.Table(
    "profile_dispute",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True),
    sa.Column("profile_key", sa.Text, nullable=False),
    sa.Column("line_id", pg.UUID(as_uuid=False)),
    sa.Column("disputed_by", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("claim", sa.Text, nullable=False),
    sa.Column("message_id", sa.BigInteger, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    _recorded_at(),
    sa.CheckConstraint("kind IN ('dispute', 'forget')", name="ck_profile_dispute_kind"),
    sa.CheckConstraint(
        "length(btrim(claim)) > 0 AND length(claim) <= 300",
        name="ck_profile_dispute_claim",
    ),
    sa.CheckConstraint(
        "length(btrim(disputed_by)) > 0", name="ck_profile_dispute_who",
    ),
    sa.CheckConstraint(
        "length(btrim(profile_key)) > 0", name="ck_profile_dispute_has_a_key",
    ),
    sa.CheckConstraint(
        "length(btrim(unit)) > 0", name="ck_profile_dispute_has_a_unit",
    ),
)
IDX_PROFILE_DISPUTE_KEY = sa.Index(
    "idx_profile_dispute_key", PROFILE_DISPUTE.c.profile_key, PROFILE_DISPUTE.c.written_at,
)


# Record extraction. Deliberately absent from memory_node and every read surface.
EXTRACTION = sa.Table(
    "extraction", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("origin_room", sa.Text, nullable=False),
    sa.Column("source_ids", pg.ARRAY(sa.Integer), nullable=False),
    sa.Column("context_ids", pg.ARRAY(sa.Integer), nullable=False),
    sa.Column("snapshot", pg.JSONB, nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'pending'")),
    sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("due_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("built_at", sa.DateTime(timezone=True)),
    sa.Column("retired_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "state IN ('pending', 'done', 'retired', 'failed')", name="ck_extraction_state",
    ),
)

# ponytail: nothing writes this table; drop it in a later migration.
EXTRACTION_QUEUE = sa.Table(
    "extraction_queue", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="SET NULL")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("origin_room", sa.Text, nullable=False),
    sa.Column("source_key", sa.Text, nullable=False),
    sa.Column("is_source", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("extraction_id", sa.BigInteger, sa.ForeignKey("extraction.id")),
    sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("historical", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.UniqueConstraint("platform", "origin_room", "source_key", name="uq_extraction_arrival"),
    sa.UniqueConstraint("message_id", name="uq_extraction_queue_message"),
)

EXTRACTION_CLAIM = sa.Table(
    "extraction_claim", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("extraction_id", sa.BigInteger, sa.ForeignKey("extraction.id"), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("origin_room", sa.Text, nullable=False),
    sa.Column("source_ids", pg.ARRAY(sa.Integer), nullable=False),
    sa.Column("content", pg.JSONB, nullable=False),
    sa.Column("built_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("retired_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("extraction_id", "ordinal", name="uq_extraction_claim"),
)

# Restore-only through `snapshot_at`. Holds the extraction's attempt history.
EXTRACTION_ATTEMPT = sa.Table(
    "extraction_attempt", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("extraction_id", sa.BigInteger, sa.ForeignKey("extraction.id"), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    sa.Column("provider_model", sa.Text),
    sa.Column("trace_id", sa.Text),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Column("input_tokens", sa.BigInteger),
    sa.Column("output_tokens", sa.BigInteger),
    sa.Column("outcome", sa.Text, nullable=False, server_default=sa.text("'started'")),
    sa.Column("failure_stage", sa.Text),
    sa.Column("dropped_claims", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.UniqueConstraint("extraction_id", "attempt", name="uq_extraction_attempt"),
)
sa.Index("idx_extraction_due", EXTRACTION.c.state, EXTRACTION.c.due_at)
sa.Index("idx_extraction_queue_pending", EXTRACTION_QUEUE.c.extraction_id,
         EXTRACTION_QUEUE.c.queued_at)


def _ledger_table(name: str, kind: str, *, history: bool = False) -> sa.Table:
    columns: list[Any] = [
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False, primary_key=history),
        sa.Column("parent_revision", sa.Integer),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("platform", sa.Text, nullable=False),
        sa.Column("conversation_id", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("topic" if kind == "thread" else "subject", sa.Text, nullable=False),
        sa.Column("made_at" if kind == "commitment" else "opened_at",
                  sa.BigInteger, nullable=False),
        sa.Column("last_revised_at", sa.BigInteger, nullable=False),
        sa.Column("closed_at", sa.BigInteger),

    ]
    if history:
        columns.append(sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                                 server_default=sa.text("clock_timestamp()")))
    if kind != "thread":
        columns.append(sa.Column("body", sa.Text, nullable=False))
    if kind == "decision":
        columns.append(sa.Column("note_id", sa.Text))
    elif kind == "commitment":
        columns.extend([
            sa.Column("owed_to", pg.ARRAY(sa.Text), nullable=False),
            sa.Column("due_at", sa.BigInteger),
        ])
    else:
        columns.extend([
            sa.Column("note_ids", pg.ARRAY(sa.Text), nullable=False),
            sa.Column("decision_ids", pg.ARRAY(sa.Text), nullable=False),
            sa.Column("message_ids", pg.ARRAY(sa.Integer), nullable=False),
            sa.Column("spans", pg.JSONB, nullable=False),
            sa.Column("last_moved_at", sa.BigInteger),
        ])
    statuses = {"decision": "'open', 'closed', 'dropped'",
                "commitment": "'open', 'done', 'released'", "thread": "'open'"}[kind]
    table = sa.Table(
        name, METADATA, *columns, *_derived(name, per_row=True),
        sa.CheckConstraint("scope in ('room', 'unit')", name=f"{name}_scope_check"),
        sa.CheckConstraint(f"status in ({statuses})", name=f"{name}_status_check"),
        sa.CheckConstraint("revision > 0", name=f"{name}_revision_check"),
        sa.CheckConstraint(f"length(btrim({'topic' if kind == 'thread' else 'subject'})) > 0 AND "
            f"position(chr(10) in {'topic' if kind == 'thread' else 'subject'}) = 0",
                           name=f"{name}_subject_check"),
        sa.CheckConstraint("length(btrim(unit)) > 0", name=f"{name}_unit_check"),
        sa.CheckConstraint("(revision = 1 AND parent_revision IS NULL) OR "
                           "(revision > 1 AND parent_revision = revision - 1)",
                           name=f"{name}_parent_check"),
    )
    sa.Index(f"idx_{name}_scope", table.c.unit, table.c.scope,
             table.c.platform, table.c.conversation_id)
    return table


LEDGER_DECISION = _ledger_table("standing_decision", "decision")
LEDGER_COMMITMENT = _ledger_table("standing_commitment", "commitment")
LEDGER_THREAD = _ledger_table("standing_thread", "thread")
LEDGER_DECISION_REVISION = _ledger_table("standing_decision_revision", "decision", history=True)
LEDGER_COMMITMENT_REVISION = _ledger_table(
    "standing_commitment_revision", "commitment", history=True,
)
LEDGER_THREAD_REVISION = _ledger_table("standing_thread_revision", "thread", history=True)

# Legacy generic memory graph stores (design/unified-memory/graph.md), renamed at graph cutover.
LEGACY_ENTITY = sa.Table(
    "legacy_entity",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("aliases", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
    # ponytail: JSONB attributes; promote one to a column only when a query plan needs it
    sa.Column("attributes", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("state", sa.Text, nullable=False, server_default="live"),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("merged_into", sa.Text, sa.ForeignKey("legacy_entity.id")),
)
# pg_trgm is installed by 0026; array aliases need a separate search
# representation for trigram indexing, deferred to the SQL candidate query.
sa.Index("idx_entity_name_trgm", LEGACY_ENTITY.c.name,
         postgresql_using="gin", postgresql_ops={"name": "gin_trgm_ops"})
LEGACY_RELATION = sa.Table(
    "legacy_relation",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("src_kind", sa.Text, nullable=False),
    sa.Column("src_id", sa.Text, nullable=False),
    sa.Column("rel", sa.Text, nullable=False),
    sa.Column("dst_kind", sa.Text, nullable=False),
    sa.Column("dst_id", sa.Text, nullable=False),
    sa.Column("layer", sa.Text, nullable=False),
    sa.Column("valid_from", sa.DateTime(timezone=True)),
    sa.Column("valid_to", sa.DateTime(timezone=True)),
    sa.Column("asserted_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default="current"),
    sa.Column("written_by", sa.Text, nullable=False),
    sa.Column("superseded_by", sa.Text, sa.ForeignKey("legacy_relation.id")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("persons", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.CheckConstraint("layer IN ('record', 'rollup', 'notebook')", name="relation_layer_check"),
    sa.CheckConstraint(
        "status IN ('current', 'superseded', 'disputed', 'retired')", name="relation_status_check"
    ),
)
sa.Index(
    "idx_relation_src_walk",
    LEGACY_RELATION.c.src_kind,
    LEGACY_RELATION.c.src_id,
    LEGACY_RELATION.c.rel,
    postgresql_include=["unit"],
)
sa.Index(
    "idx_relation_dst_walk",
    LEGACY_RELATION.c.dst_kind,
    LEGACY_RELATION.c.dst_id,
    LEGACY_RELATION.c.rel,
    postgresql_include=["unit"],
)
LEGACY_RELATION_EVIDENCE = sa.Table(
    "legacy_relation_evidence",
    METADATA,
    sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
    sa.Column("relation_id", sa.Text, sa.ForeignKey("legacy_relation.id")),
    sa.Column("entity_id", sa.Text, sa.ForeignKey("legacy_entity.id")),
    sa.Column("attribute", sa.Text),
    sa.Column("source_kind", sa.Text, nullable=False),
    sa.Column("source_id", sa.Text, nullable=False),
    sa.Column("role", sa.Text, nullable=False),
    sa.Column("span", sa.Text),
    sa.CheckConstraint(
        "(relation_id IS NOT NULL AND entity_id IS NULL AND attribute IS NULL) OR "
        "(relation_id IS NULL AND entity_id IS NOT NULL AND attribute IS NOT NULL)",
        name="relation_evidence_target_check",
    ),
    sa.CheckConstraint("role IN ('supports', 'contradicts')", name="relation_evidence_role_check"),
)
sa.Index("idx_relation_evidence_relation", LEGACY_RELATION_EVIDENCE.c.relation_id)
sa.Index(
    "idx_relation_evidence_entity",
    LEGACY_RELATION_EVIDENCE.c.entity_id, LEGACY_RELATION_EVIDENCE.c.attribute)
LEGACY_MEMORY_WORK_ITEM = sa.Table(
    "legacy_memory_work_item",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("source_kind", sa.Text, nullable=False),
    sa.Column("source_id", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("input_hash", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_error", sa.Text),
    sa.Column("historical", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("due_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("settled_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint(
        "source_kind", "source_id", "unit", "input_hash", name="memory_work_item_input_key"
    ),
    sa.CheckConstraint(
        "state IN ('pending', 'running', 'settled', 'failed')", name="memory_work_item_state_check"
    ),
    sa.CheckConstraint("attempts BETWEEN 0 AND 5", name="memory_work_item_attempts_check"),
)
sa.Index(
    "idx_memory_work_item_claim",
    LEGACY_MEMORY_WORK_ITEM.c.historical,
    LEGACY_MEMORY_WORK_ITEM.c.state,
    LEGACY_MEMORY_WORK_ITEM.c.due_at,
    LEGACY_MEMORY_WORK_ITEM.c.as_of,
)

LEGACY_MEMORY_GRAPH_REFUSAL = sa.Table(
    "legacy_graph_refusal", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("part_id", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
)

LEGACY_MEMORY_GRAPH_ARRIVAL = sa.Table(
    "legacy_graph_arrival", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("message_id", sa.BigInteger, primary_key=True),
    sa.Column("revision", sa.Text, primary_key=True),
    sa.Column("room", sa.Text, nullable=False),
    sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("batched", sa.Boolean, nullable=False, server_default=sa.false()),
)
sa.Index("idx_graph_arrival_pending", LEGACY_MEMORY_GRAPH_ARRIVAL.c.unit,
         LEGACY_MEMORY_GRAPH_ARRIVAL.c.room, LEGACY_MEMORY_GRAPH_ARRIVAL.c.queued_at,
         postgresql_where=LEGACY_MEMORY_GRAPH_ARRIVAL.c.batched.is_(False))

# Cognition step one Record pages and step two SHADOW would-writes.
COMPREHEND_WEB_PAGE = sa.Table(
    "comprehend_web_page", METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("session_id", sa.BigInteger, nullable=False),
    sa.Column("url", sa.Text, nullable=False),
    sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.clock_timestamp()),
    sa.Column("content_hash", sa.Text, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("tool_call", pg.JSONB, nullable=False),
)
COMPREHEND_RESULT = sa.Table(
    "comprehend_result", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("work_id", sa.Text, nullable=False),
    sa.Column("input_hash", sa.Text, nullable=False),
    sa.Column("session_id", sa.BigInteger, nullable=False),
    sa.Column("part", sa.Text, nullable=False),
    sa.Column("payload", pg.JSONB, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
)
sa.Index("idx_comprehend_result_work", COMPREHEND_RESULT.c.work_id, COMPREHEND_RESULT.c.input_hash)

NOTEBOOK_ENTRY = sa.Table(
    "notebook_entry",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    # Store-written casefolded subject and live flag; the index is the atomic rule.
    sa.Column("subject", sa.Text, nullable=False, server_default=""),
    sa.Column("retired", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.CheckConstraint("kind = 'topic'", name="ck_entry_kind"),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_entry_unit"),
)
sa.Index("idx_notebook_entry_unit", NOTEBOOK_ENTRY.c.unit)
sa.Index("uq_entry_live_subject", NOTEBOOK_ENTRY.c.unit, NOTEBOOK_ENTRY.c.subject,
         unique=True, postgresql_where=sa.text("NOT retired"))
NOTEBOOK_ENTRY_REVISION = sa.Table(
    "notebook_entry_revision",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("entry_id", sa.Text, sa.ForeignKey("notebook_entry.id"), nullable=False),
    sa.Column("base_revision_id", sa.Text, sa.ForeignKey("notebook_entry_revision.id")),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("content", pg.JSONB, nullable=False),
    sa.Column("lineage", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.CheckConstraint("seq >= 1", name="ck_entry_revision_seq"),
    sa.CheckConstraint("(seq = 1) = (base_revision_id IS NULL)", name="ck_entry_revision_base"),
)
sa.Index("uq_entry_revision_seq", NOTEBOOK_ENTRY_REVISION.c.entry_id,
         NOTEBOOK_ENTRY_REVISION.c.seq, unique=True)

# Persist inbound bridge traffic before acknowledging it.

BRIDGE_EVENT = sa.Table(
    "bridge_event", METADATA,
    # PK is the first-seen event_id alias; later HMAC versions land in
    # bridge_event_alias and resolve to this row.
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_key", sa.Text, nullable=False),
    # Canonical un-keyed source tuple (private) and its digest; uniqueness is
    # on the digest so rotating HMAC key versions cannot duplicate an event.
    sa.Column("source_key", sa.Text, nullable=False),
    sa.Column("source_digest", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("stream", sa.Text, nullable=False),
    sa.Column("stream_id", sa.Text, nullable=False),
    sa.Column("seq", sa.BigInteger, sa.Identity(always=False), nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("conversation_type", sa.Text, nullable=False),
    sa.Column("sender_id", sa.Text, nullable=False),
    sa.Column("received_ms", sa.BigInteger, nullable=False),
    sa.Column("queued_ms", sa.BigInteger, nullable=False),
    sa.Column("time_quality", sa.Text, nullable=False),
    # message snapshot + attachments + trace; the audit/ingest snapshot.
    sa.Column("payload", pg.JSONB, nullable=False),
    sa.Column("admission_rev", sa.BigInteger),
    sa.Column("admission", pg.JSONB),
    sa.Column("tag_id", sa.Text),
    sa.Column("state", sa.Text, nullable=False, server_default="open"),
    sa.Column("outcome_reason", sa.Text),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.UniqueConstraint("platform", "account_key", "source_digest",
                        name="uq_bridge_event_source"),
    sa.CheckConstraint(
        "state IN ('open','done','intentional_skip','failed_retained','uncertain')",
        name="ck_bridge_event_state"),
)
BRIDGE_EVENT_ALIAS = sa.Table(
    "bridge_event_alias", METADATA,
    sa.Column("event_id", sa.Text, primary_key=True),
    sa.Column("event_ref", sa.Text, sa.ForeignKey("bridge_event.id"), nullable=False),
)
sa.Index("idx_bridge_event_conv", BRIDGE_EVENT.c.platform,
         BRIDGE_EVENT.c.account_key, BRIDGE_EVENT.c.conversation_id,
         BRIDGE_EVENT.c.seq)
sa.Index("idx_bridge_event_stream", BRIDGE_EVENT.c.stream, BRIDGE_EVENT.c.stream_id, unique=True)

BRIDGE_WORK = sa.Table(
    "bridge_work", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    # Event-scoped work always carries its source event.
    sa.Column("event_id", sa.Text, sa.ForeignKey("bridge_event.id")),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_key", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("due_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("generation", sa.Integer, nullable=False, server_default="0"),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("payload", pg.JSONB, nullable=False),
    sa.Column("result", pg.JSONB),
    sa.Column("lease_owner", sa.Text),
    sa.Column("leased_until", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("event_id", "kind", "ordinal", name="uq_bridge_work_obligation"),
    sa.CheckConstraint(
        "state IN ('pending','running','done','intentional_skip',"
        "'retryable_failure','failed_retained','uncertain','cancelled')",
        name="ck_bridge_work_state"),
)
sa.Index("idx_bridge_work_claim", BRIDGE_WORK.c.state, BRIDGE_WORK.c.due_at)
sa.Index("idx_bridge_work_conv", BRIDGE_WORK.c.platform, BRIDGE_WORK.c.account_key,
         BRIDGE_WORK.c.conversation_id, BRIDGE_WORK.c.ordinal)

BRIDGE_ACTION = sa.Table(
    "bridge_action", METADATA,
    sa.Column("action_id", sa.Text, primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_key", sa.Text, nullable=False),
    sa.Column("owner_kind", sa.Text, nullable=False),
    sa.Column("owner_id", sa.Text, nullable=False),
    sa.Column("owner_generation", sa.Integer),
    sa.Column("op", sa.Text, nullable=False),
    sa.Column("request", pg.JSONB, nullable=False),
    sa.Column("request_hash", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="prepared"),
    sa.Column("platform_ref", sa.Text),
    # Every confirmed native ref a multi-post action produced; the single
    # `platform_ref` stays the one-handle compat form.
    sa.Column("platform_refs", pg.JSONB),
    sa.Column("platform_ms", sa.BigInteger),
    sa.Column("error", pg.JSONB),
    # The pending outbound `messages` row a live invocation links against.
    sa.Column("message_id", sa.BigInteger, sa.ForeignKey("messages.id")),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("started_at", sa.DateTime(timezone=True)),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "state IN ('prepared','started','confirmed','rejected','uncertain')",
        name="ck_bridge_action_state"),
    sa.CheckConstraint(
        "owner_kind IN ('work','event_receipt','otp_challenge','live_invocation')",
        name="ck_bridge_action_owner"),
)
sa.Index("idx_bridge_action_owner", BRIDGE_ACTION.c.owner_kind,
         BRIDGE_ACTION.c.owner_id)


# Keep typed observation history separate from the latest folded object state.

PLATFORM_OBSERVATION = sa.Table(
    "platform_observation", METADATA,
    # Arrival order; the fold's honest fallback when no comparable source
    # position exists (`nora.domain.observations.fold_observation`).
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("contract", sa.Integer, nullable=False),
    sa.Column("source_kind", sa.Text, nullable=False),
    # Source provenance by value — the bridge's public event alias and the
    # key-version-independent source digest (the replay/dedupe identity).
    sa.Column("event_id", sa.Text, nullable=False),
    sa.Column("source_digest", sa.Text, nullable=False),
    # Source scope: platform/account/room (+ thread span where the source
    # scopes one).
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_key", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("thread", sa.Text, nullable=False, server_default=""),
    # OBJECT identity — stable across the revisions that observe it.
    sa.Column("object_ref", sa.Text, nullable=False),
    sa.Column("operation", sa.Text, nullable=False),
    # Preserve a canonical target key so an observation can link to a message that
    # arrives later.
    sa.Column("target_key", sa.Text),
    sa.Column("target_author_id", sa.Text),
    sa.Column("target_message_id", sa.BigInteger,
              sa.ForeignKey("messages.id",
                            name="platform_observation_target_fkey",
                            ondelete="SET NULL")),
    # Actor/subject, per the source — '' / NULL are 'not supplied', never
    # invented.
    sa.Column("delivered_message_id", sa.BigInteger,
              sa.ForeignKey("messages.id",
                            name="platform_observation_delivered_fkey",
                            ondelete="SET NULL")),
    sa.Column("actor_id", sa.Text),
    sa.Column("actor_status", sa.Text, nullable=False),
    sa.Column("subject_ref", sa.Text),
    sa.Column("occurred_ms", sa.BigInteger),
    sa.Column("received_ms", sa.BigInteger, nullable=False),
    sa.Column("time_quality", sa.Text, nullable=False),
    # Order the source proved, only inside the declared scope — both NULL
    # where upstream orders nothing (arrival order is then `id`).
    sa.Column("source_revision", sa.Text),
    sa.Column("source_position", sa.BigInteger),
    sa.Column("revision_scope", sa.Text),
    # The validated typed variant body and the observation's own coverage
    # claim (partial/complete + named gaps) — never an inferred whole.
    sa.Column("payload", pg.JSONB, nullable=False),
    sa.Column("coverage", pg.JSONB, nullable=False),
    _recorded_at(),
    sa.UniqueConstraint("platform", "account_key", "source_digest",
                        name="uq_platform_observation_source"),
    sa.CheckConstraint(
        "source_kind IN ('reaction','message_metadata','poll','room','membership',"
        "'pin','artifact')",
        name="ck_platform_observation_kind"),
    sa.CheckConstraint(
        "operation IN ('create','revise','withdraw','add','remove','clear',"
        "'snapshot')",
        name="ck_platform_observation_op"),
    sa.CheckConstraint(
        "actor_status IN ('known','anonymous','not_supplied','not_applicable')",
        name="ck_platform_observation_actor"),
    sa.CheckConstraint(
        "time_quality IN ('upstream','bridge_local','unknown')",
        name="ck_platform_observation_timeq"),
)

IDX_PLATFORM_OBSERVATION_OBJECT = sa.Index(
    "idx_platform_observation_object",
    PLATFORM_OBSERVATION.c.platform, PLATFORM_OBSERVATION.c.account_key,
    PLATFORM_OBSERVATION.c.conversation_id, PLATFORM_OBSERVATION.c.source_kind,
    PLATFORM_OBSERVATION.c.object_ref, PLATFORM_OBSERVATION.c.id,
)

IDX_PLATFORM_OBSERVATION_UNRESOLVED = sa.Index(
    "idx_platform_observation_unresolved",
    PLATFORM_OBSERVATION.c.platform, PLATFORM_OBSERVATION.c.account_key,
    PLATFORM_OBSERVATION.c.conversation_id, PLATFORM_OBSERVATION.c.target_key,
    postgresql_where=sa.text("target_message_id IS NULL"),
)

# The transcript-annotation union read: reaction rows against a bounded
# `target_message_id IN (...)` window (`audit.reaction_states`).
IDX_PLATFORM_OBSERVATION_TARGET = sa.Index(
    "idx_platform_observation_target",
    PLATFORM_OBSERVATION.c.source_kind, PLATFORM_OBSERVATION.c.target_message_id,
)

PLATFORM_OBJECT_STATE = sa.Table(
    "platform_object_state", METADATA,
    # The fold's current head per object — a compare-and-swap cache
    # re-derivable from `platform_observation`; `row_history` keeps what it
    # was at T.
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_key", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("thread", sa.Text, nullable=False, server_default=""),
    sa.Column("source_kind", sa.Text, nullable=False),
    sa.Column("object_ref", sa.Text, nullable=False),
    # Folded state (kind-specific JSON shape from the domain fold),
    # the newest applied observation, and the fold's own flags.
    sa.Column("source_state", pg.JSONB, nullable=False),
    sa.Column("applied", sa.Integer, nullable=False, server_default="0"),
    sa.Column("head_observation_id", sa.BigInteger),
    sa.Column("source_position", sa.BigInteger),
    sa.Column("revision_scope", sa.Text),
    sa.Column("observed_ms", sa.BigInteger),
    sa.Column("ordering", sa.Text, nullable=False,
              server_default="arrival"),
    sa.Column("coverage", pg.JSONB, nullable=False,
              server_default=sa.text("'{}'::jsonb")),
    sa.Column("projection_rev", sa.Integer, nullable=False,
              server_default="1"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.CheckConstraint("ordering IN ('ordered','arrival','gap')",
                       name="ck_platform_object_state_ordering"),
)

IDX_PLATFORM_OBJECT_STATE_ROOM = sa.Index(
    "idx_platform_object_state_room",
    PLATFORM_OBJECT_STATE.c.platform, PLATFORM_OBJECT_STATE.c.account_key,
    PLATFORM_OBJECT_STATE.c.conversation_id, PLATFORM_OBJECT_STATE.c.source_kind,
)
