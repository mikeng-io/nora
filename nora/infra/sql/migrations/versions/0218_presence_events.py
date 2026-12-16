"""Presence event items, and the collector's per-member sharing coverage they are proved on."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0218_presence_events"
down_revision = "0217_replay_unknown_input"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "presence_event",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("person_id", sa.Text(), nullable=False),
        sa.Column("circle_id", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("episode_ts", sa.BigInteger(), nullable=False),
        sa.Column("at_ts", sa.BigInteger(), nullable=False),
        sa.Column("source_healthy", sa.Boolean(), nullable=False),
        sa.Column("proof_from_ts", sa.BigInteger(), nullable=False),
        sa.Column("proof_to_ts", sa.BigInteger(), nullable=False),
        sa.Column("graph_id", sa.Text()),
        sa.Column("unit", sa.Text()),
        sa.Column("kind", sa.Text(), nullable=False, server_default="item"),
        sa.Column("basis", sa.Text(), nullable=False, server_default="observed"),
        sa.Column("state", sa.Text(), nullable=False, server_default="live"),
        sa.Column("exposure", sa.Text(), nullable=False, server_default="internal"),
        sa.Column("writer", sa.Text(), nullable=False, server_default="SqlMobilityStore"),
        sa.Column("origin_room", sa.Text()),
        sa.Column("identities", pg.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("excluded_identities", pg.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("lineage", pg.JSONB(), nullable=False, server_default="{}"),
        sa.Column("occurred_at", sa.DateTime(timezone=True)),
        sa.Column("asserted_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("valid_from", sa.DateTime(timezone=True)),
        sa.Column("valid_to", sa.DateTime(timezone=True)),
        sa.Column("replaces", sa.Text()),
        *(sa.Column(name, sa.Text()) for name in (
            "reasoning", "confidence", "occasion", "pass", "trace", "model",
            "rev_code", "rev_instruction", "rev_skill", "rev_config", "rev_identity",
            "rev_policy",
        )),
        sa.ForeignKeyConstraint(
            ["graph_id", "unit", "kind"], ["registry.id", "registry.unit", "registry.kind"],
            name="fk_presence_event_graph_registry",
        ),
        sa.ForeignKeyConstraint(
            ["replaces", "unit", "kind"], ["registry.id", "registry.unit", "registry.kind"],
            name="fk_presence_event_graph_replaces",
        ),
        sa.UniqueConstraint("replaces", name="uq_presence_event_graph_replaces"),
        sa.CheckConstraint(
            "event IN ('stay_began', 'stay_ended', 'trip_began', 'trip_ended')",
            name="ck_presence_event_kind",
        ),
        sa.CheckConstraint("kind = 'item'", name="ck_presence_event_graph_kind"),
        sa.CheckConstraint("basis = 'observed'", name="ck_presence_event_graph_basis"),
        sa.CheckConstraint("state IN ('live', 'tombstoned')",
                           name="ck_presence_event_graph_state"),
        sa.CheckConstraint("exposure IN ('external', 'internal', 'operator')",
                           name="ck_presence_event_graph_exposure"),
        sa.CheckConstraint(
            "reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')",
            name="ck_presence_event_graph_reasoning",
        ),
        sa.CheckConstraint("confidence IS NULL OR confidence IN ('low', 'medium', 'high')",
                           name="ck_presence_event_graph_confidence"),
        sa.CheckConstraint(
            "(basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)",
            name="ck_presence_event_graph_inferred_detail",
        ),
    )
    op.execute("""
        ALTER TABLE presence_event ADD CONSTRAINT ck_presence_event_graph_pair
        CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID
    """)
    op.create_index(
        "uq_presence_event_key", "presence_event", ["unit", "subject_id", "event", "episode_ts"],
        unique=True, postgresql_nulls_not_distinct=True,
    )
    op.create_index("idx_q_presence_event_graph", "presence_event", ["unit", "graph_id"])
    op.execute("""
        CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE
        ON presence_event FOR EACH ROW EXECUTE FUNCTION nora_row_history('id')
    """)
    op.execute("""
        CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON presence_event
        FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()
    """)


    op.create_table(
        "presence_member_state",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("circle_id", sa.Text(), nullable=False),
        sa.Column("person_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("at_ms", sa.BigInteger(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
    )
    op.create_index(
        "idx_presence_member_state_at", "presence_member_state",
        ["circle_id", "person_id", "at_ms"],
    )


def downgrade() -> None:
    op.drop_table("presence_member_state")
    op.drop_table("presence_event")
