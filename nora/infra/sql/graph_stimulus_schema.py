"""The Cognitive Graph stimulus queue."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from nora.domain.graph_stimuli import STIMULUS_KINDS


def graph_stimulus_table(metadata: sa.MetaData) -> sa.Table:
    return sa.Table(
        "graph_stimulus", metadata,
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("graph_id", sa.Text, nullable=False),
        sa.Column("occurrence", sa.Text, nullable=False, server_default=""),
        sa.Column("eligible_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(),
        ),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("room", sa.Text),
        sa.Column("identity", sa.Text),
        sa.Column("cues", ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("revision_id", sa.Text),
        sa.Column("dependents", ARRAY(sa.Text), nullable=False, server_default="{}"),
        # What an absence tested (`CoverageReference`); NULL for every other kind.
        sa.Column("coverage", JSONB(none_as_null=True)),
        sa.Column("platform", sa.Text),
        sa.Column("event_kind", sa.Text),
        sa.PrimaryKeyConstraint("unit", "kind", "graph_id", "occurrence", name="pk_graph_stimulus"),
        sa.CheckConstraint(f"kind IN {STIMULUS_KINDS!s}", name="ck_graph_stimulus_kind"),
        sa.ForeignKeyConstraint(
            ("graph_id", "unit"), ("registry.id", "registry.unit"), name="fk_graph_stimulus_row",
        ),
        sa.ForeignKeyConstraint(
            ("revision_id", "unit"), ("registry.id", "registry.unit"),
            name="fk_graph_stimulus_revision",
        ),
        sa.Index("uq_leftovers_pass", "unit", "occurrence", unique=True,
                 postgresql_where=sa.text("kind = 'leftovers'")),
        sa.Index("idx_graph_stimulus_eligible", "unit", "eligible_at"),
    )


def graph_stimulus_claim_table(metadata: sa.MetaData) -> sa.Table:
    key = ("unit", "kind", "graph_id", "occurrence")
    return sa.Table(
        "graph_stimulus_claim", metadata,
        *(sa.Column(name, sa.Text, nullable=False) for name in key),
        sa.Column("claimant", sa.Text, nullable=False),
        sa.Column("pass_id", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("claimed", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        # The source rule that started the claim's wake, and the direct room it spends in.
        sa.Column("trigger_rule", sa.Text),
        sa.Column("trigger_room", sa.Text),
        # Why it closed without being shown; NULL for every other claim.
        sa.Column("close_reason", sa.Text),
        # Tries that ended because access could not be read: they lengthen its pause, never park.
        sa.Column("deferred", sa.Integer, nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint(*key, "claimant", name="pk_graph_stimulus_claim"),
        sa.ForeignKeyConstraint(key, tuple(f"graph_stimulus.{name}" for name in key),
                                name="fk_graph_stimulus_claim_stimulus"),
        sa.CheckConstraint("state IN ('claimed', 'closed', 'released', 'parked')",
                           name="ck_graph_stimulus_claim_state"),
        sa.CheckConstraint("(state = 'claimed') = (settled IS NULL)",
                           name="ck_graph_stimulus_claim_settled"),
        sa.CheckConstraint("close_reason IS NULL OR state = 'closed'",
                           name="ck_graph_stimulus_claim_close_reason"),
        sa.Index("idx_graph_stimulus_claim_pass", "pass_id"),
        sa.Index("idx_graph_stimulus_claim_trigger", "unit", "trigger_rule", "settled",
                 postgresql_where=sa.text("trigger_rule IS NOT NULL AND state = 'closed'")),
    )


def pending_pass_stimulus_table(metadata: sa.MetaData) -> sa.Table:
    """Unsettled calls and failed queue writes retain a key to their original items."""
    return sa.Table(
        "pending_pass_stimulus", metadata,
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("pass_id", sa.Text, primary_key=True),
        sa.Column("proactive", sa.Boolean, nullable=False),
        sa.Column("eligible_at", sa.DateTime(timezone=True), nullable=False),
        # Tool records the pass lost but could not mark, with the room and intention it ran
        # for: recovery marks them before folding, so the deed keeps its cause.
        sa.Column("lost_tools", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lost_room", sa.Text),
        sa.Column("lost_intention", sa.Text),
    )
