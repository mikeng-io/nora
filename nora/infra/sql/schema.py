"""PostgreSQL table metadata. Epoch milliseconds overflow INT4, so timestamps need
INT8 even when row IDs fit INT4. BY DEFAULT identity permits explicit IDs on bulk
load. Reseed the sequence above the imported maximum. Cast now() to text for text
columns. Keep expression indexes and triggers aligned with migrations because
Alembic cannot compare them all."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

# SQL checks use the domain's closed vocabularies, so writers and storage refuse the same values.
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
from nora.domain.lineage import CONFIDENCES, REASONING_MODES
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
from nora.infra.sql.schema_drafts import DRAFTS as DRAFTS
from nora.infra.sql.schema_file_uploads import FILE_UPLOADS as FILE_UPLOADS
from nora.infra.sql.schema_gallery import SMALL_COPY as SMALL_COPY
from nora.infra.sql.schema_group_music import MUSIC_LISTS as MUSIC_LISTS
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
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE as NOTIFIED_DEVICE
from nora.infra.sql.schema_notified_devices import (
    NOTIFIED_DEVICE_OPERATION as NOTIFIED_DEVICE_OPERATION,
)
from nora.infra.sql.schema_notified_devices import PORTAL_OPEN as PORTAL_OPEN
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_OBJECT as IDX_PLATFORM_OBSERVATION_OBJECT,
)
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_PICK as IDX_PLATFORM_OBSERVATION_PICK,
)
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_TARGET as IDX_PLATFORM_OBSERVATION_TARGET,
)
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_UNRESOLVED as IDX_PLATFORM_OBSERVATION_UNRESOLVED,
)
from nora.infra.sql.schema_observation import (
    PLATFORM_OBSERVATION as PLATFORM_OBSERVATION,
)
from nora.infra.sql.schema_otp import (
    IDX_OTP_CHALLENGE_PERSON as IDX_OTP_CHALLENGE_PERSON,
)
from nora.infra.sql.schema_otp import (
    IDX_OTP_CHALLENGE_WAITING as IDX_OTP_CHALLENGE_WAITING,
)
from nora.infra.sql.schema_otp import (
    OTP_ATTEMPT as OTP_ATTEMPT,
)
from nora.infra.sql.schema_otp import (
    OTP_CHALLENGE as OTP_CHALLENGE,
)
from nora.infra.sql.schema_otp import (
    OTP_CLAIM as OTP_CLAIM,
)
from nora.infra.sql.schema_otp import (
    UQ_OTP_ATTEMPT_OK as UQ_OTP_ATTEMPT_OK,
)
from nora.infra.sql.schema_recognition import FACE_OPERATION as FACE_OPERATION
from nora.infra.sql.schema_recognition import FACE_REFERENCE as FACE_REFERENCE
from nora.infra.sql.schema_recognition import FACE_REFUSAL as FACE_REFUSAL
from nora.infra.sql.schema_recognition import FACE_WEIGHED as FACE_WEIGHED
from nora.infra.sql.schema_recognition import PERSON_CONSENT as PERSON_CONSENT
from nora.infra.sql.schema_registry import RESOURCE as RESOURCE
from nora.infra.sql.schema_source_health import SOURCE_HEALTH as SOURCE_HEALTH
from nora.infra.sql.schema_unit_place import PLACE_OPERATION as PLACE_OPERATION
from nora.infra.sql.schema_unit_place import UNIT_PLACE as UNIT_PLACE
from nora.infra.sql.schema_usage import MODEL_CALL as MODEL_CALL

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
    # Epoch MILLISECONDS: when Life360 says the member came to where this position is.
    sa.Column("arrived_ms", sa.BigInteger),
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

# A person's fixes from every circle: beside an instant, and as they were recorded.
IDX_PRESENCE_PERSON_TS = sa.Index(
    "idx_presence_person_ts", PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.ts,
)
IDX_PRESENCE_PERSON_RECORDED = sa.Index(
    "idx_presence_person_recorded",
    PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.recorded_at, PRESENCE_FIXES.c.id,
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


# Only pending and firing rows reserve a note. Keep this partial index's payload
# expression aligned with the store's conflict target.
UQ_REMINDERS_PROACTIVE_OPEN_NOTE_WHERE = sa.text(
    "kind = 'proactive' AND state IN ('pending', 'firing')"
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
    "compute_job_lease",
    METADATA,
    sa.Column("job_id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("owner", sa.Text, nullable=False),
    sa.Column("leased_until", sa.DateTime(timezone=True), nullable=False),
)

# `room_hold`: the acquisition holding a policy room's slot, until when; not history-tracked.
ROOM_HOLD = sa.Table(
    "room_hold", METADATA, sa.Column("room", sa.Text, primary_key=True),
    sa.Column("holder", sa.Text, nullable=False),
    sa.Column("held_until", sa.DateTime(timezone=True), nullable=False))

# `work_hold`: the same for a unit's reflection, or the digest of an operation's identity.
WORK_HOLD = sa.Table(
    "work_hold", METADATA, sa.Column("work", sa.Text, primary_key=True),
    sa.Column("holder", sa.Text, nullable=False),
    sa.Column("held_until", sa.DateTime(timezone=True), nullable=False))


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


# Track exchange evidence separately while sharing the consolidation cursor mechanism.
_EXCHANGE_ACTS = (
    "insult_trade", "banter", "tease", "callback_joke",
    "agreement_ritual", "disagreement_ritual", "compliment_exchange",
)


# Match the lag query's conversation equality followed by the row ID range.
IDX_MESSAGES_DREAM_LAG = sa.Index(
    "idx_messages_dream_lag",
    MESSAGES.c.conversation_id,
    MESSAGES.c.id,
    postgresql_where=MESSAGES.c.is_nora == 0,
)


# No person-first lookup needs a reverse index.


# Keep the note head separate from its revision history.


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


# --- the culture tier ------------------------------------------------------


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

# Bind each process start to its code version, including packaged skills, and to the declared
# settings it ran with, by name: NULL where it did not say.
DEPLOY_REVISION = sa.Table(
    "deploy_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("manifest_status", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=True),
    sa.Column("git_sha", sa.Text, nullable=True), sa.Column("built_at", sa.Text, nullable=True),
    sa.Column("image_id", sa.Text, nullable=True),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""), _recorded_at(),
    sa.Column("settings", pg.JSONB(none_as_null=True), nullable=True),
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
