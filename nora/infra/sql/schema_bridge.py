"""Bridge ingress queue, outbound actions, and folded platform object state tables."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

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
    # Message snapshot, attachments, and trace: the audit/ingest snapshot.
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
    # re-derivable from `platform_observation`; `row_history` keeps what it was at T.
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
