"""Runtime job, hold, cache, trace, music, decision, debounce, strip-log, and summons tables."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.domain.decision_log import REASON_MAX_CHARS, VERDICTS, WRITERS
from nora.infra.sql.metadata import METADATA
from nora.infra.sql.schema_helpers import in_list, recorded_at

# Deferred job outbox from any worker (`kind` names it). No recurrence columns:
# a compute job never repeats.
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
    # Which backend owns the row; older rows carry 'legacy' and are terminal.
    # No default: a producer names it.
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("tag_id", sa.Text, nullable=True),
    sa.Column("failure_reason", sa.Text, nullable=True),
    # The typed launch payload in full (a brief re-derivable beyond its hashes), what a finished
    # result carried, and the worker's Langfuse trace when a backend knows it.
    sa.Column("payload", pg.JSONB, nullable=False),
    sa.Column("result_report", sa.Text, nullable=True),
    sa.Column("result_document_ids", pg.JSONB, nullable=True),
    sa.Column("trace_id", sa.Text, nullable=True),
    # A sub-agent job's checkpoint: the worker's four lists plus `kept_files` written
    # by code; NULL when no checkpoint was written.
    sa.Column("checkpoint", pg.JSONB, nullable=True),
    sa.Column("checkpoint_at", sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint(
        "state IN ('pending', 'firing', 'done', 'failed', 'cancelled')",
        name="ck_compute_jobs_state",
    ),
)

# Declared after the table so the poller's pending() index binds its column.
COMPUTE_JOBS_STATE_IDX = sa.Index("idx_compute_jobs_state", COMPUTE_JOBS.c.state)
#: When a job ended; for one that is not finished, or says no end, when it was made.
JOB_ENDED_AT = sa.func.coalesce(COMPUTE_JOBS.c.completed_at, COMPUTE_JOBS.c.created_at)
COMPUTE_JOBS_ENDED_IDX = sa.Index("idx_compute_jobs_ended", JOB_ENDED_AT)

# Lease ownership for an open compute job, kept separate from `compute_jobs` so
# renewals do not append history versions. No FK: expired leases are deleted on recovery.
COMPUTE_JOB_LEASE = sa.Table(
    "compute_job_lease",
    METADATA,
    sa.Column("job_id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("owner", sa.Text, nullable=False),
    sa.Column("leased_until", sa.DateTime(timezone=True), nullable=False),
)

# The acquisition holding a policy room's slot, until when; not history-tracked.
ROOM_HOLD = sa.Table(
    "room_hold", METADATA, sa.Column("room", sa.Text, primary_key=True),
    sa.Column("holder", sa.Text, nullable=False),
    sa.Column("held_until", sa.DateTime(timezone=True), nullable=False))

# The same for a unit's reflection, or the digest of an operation's identity.
WORK_HOLD = sa.Table(
    "work_hold", METADATA, sa.Column("work", sa.Text, primary_key=True),
    sa.Column("holder", sa.Text, nullable=False),
    sa.Column("held_until", sa.DateTime(timezone=True), nullable=False))

# One row per successful call to a `cacheable=True` tool, scoped to one
# conversation and read back only by `recall_lookups` in the same conversation.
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
    # All three NULL together means nothing is currently playing; the row
    # stays because the voice connection itself is still live.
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
    # Nullable solely for writers that decide about a room rather than a note.
    sa.Column("note_id", sa.Text, nullable=True),
    sa.Column("verdict", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False, server_default=""),
    sa.Column("ts", sa.BigInteger, nullable=False),
    recorded_at(),
    # Enforce both vocabularies even for writes that bypass domain validation.
    sa.CheckConstraint(
        # Preserve the database vocabulary for historical rows.
        f"writer in ({in_list(('participation', *WRITERS))})",
        name="decision_log_writer_is_known_check",
    ),
    sa.CheckConstraint(
        f"verdict in ({in_list(VERDICTS)})",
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

# One row per multi-turn invocation with its own denominator so strip rates remain reconcilable.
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

# Lead with path because reads aggregate the rate on one path over one window.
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
    # The claim key is the summons card's DM message id.
    sa.Column("message_id", sa.Text, nullable=False, unique=True),
    # Bound once the summoner's comment is found on the post; NULL stays distinct
    # under UNIQUE so unresolved rows do not collide.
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

# Covers the sweep over claimed/flushing rows and live staged retries.
IDX_INSTAGRAM_SUMMONS_STATE = sa.Index(
    "idx_instagram_summons_state",
    INSTAGRAM_SUMMONS.c.state, INSTAGRAM_SUMMONS.c.mode,
)
