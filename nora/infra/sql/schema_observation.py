"""What the platforms showed, one row per typed observation, and its indexes."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

# Keep typed observation history separate from the latest folded object state.

PLATFORM_OBSERVATION = sa.Table(
    "platform_observation", METADATA,
    # Arrival order; the fold's honest fallback when no comparable source
    # position exists (`nora.domain.observation_fold.fold_observation`).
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
    # Insert time, because now() is fixed at transaction start.
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.UniqueConstraint("platform", "account_key", "source_digest",
                        name="uq_platform_observation_source"),
    sa.CheckConstraint(
        "source_kind IN ('reaction','message_metadata','poll','room','membership',"
        "'pin','artifact','offer')",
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

# A pick is read back by the operation that made it.
IDX_PLATFORM_OBSERVATION_PICK = sa.Index(
    "idx_platform_observation_pick", PLATFORM_OBSERVATION.c.event_id,
    postgresql_where=sa.text("source_kind = 'offer'"),
)
