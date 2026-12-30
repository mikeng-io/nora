"""Computer audit events, sessions, exports, tasks, and browser tab ownership tables."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.domain.browser_tasks import TAB_STATUSES as BROWSER_TAB_STATUSES
from nora.domain.computer_events import ACTORS as COMPUTER_ACTORS
from nora.domain.computer_events import CALL_PATHS as COMPUTER_CALL_PATHS
from nora.domain.computer_events import DREAMER_ACTOR_PREFIX
from nora.domain.computer_events import PHASES as COMPUTER_PHASES
from nora.domain.computer_exports import DESTINATIONS as COMPUTER_EXPORT_DESTINATIONS
from nora.domain.computer_sessions import EXPIRY_REASONS as COMPUTER_EXPIRY_REASONS
from nora.domain.computer_sessions import STORED_STATUSES as COMPUTER_SESSION_STATUSES
from nora.domain.computer_tasks import TASK_KINDS as COMPUTER_TASK_KINDS
from nora.domain.computer_tasks import TASK_STATUSES as COMPUTER_TASK_STATUSES
from nora.infra.sql.metadata import METADATA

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
    # Both vocabularies read from `nora.domain.computer_events`, never restated.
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

# One open session per room on its computer: concurrent calls open at most one, and no room's
# work goes on in another's.
UQ_COMPUTER_SESSIONS_OPEN_ROOM = sa.Index(
    "uq_computer_sessions_open_room", COMPUTER_SESSIONS.c.scope,
    COMPUTER_SESSIONS.c.platform, COMPUTER_SESSIONS.c.conversation_id,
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

IDX_COMPUTER_EXPORTS_ROOM = sa.Index(
    "idx_computer_exports_room",
    COMPUTER_EXPORTS.c.conversation_id, COMPUTER_EXPORTS.c.created_at,
)

# Persist execution intent before queueing to recover per-scope order after interruption.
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

# Which task owns which CDP target on which VM instance: continuation binding,
# the population the four-target cap counts, and stale-instance expiry.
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
