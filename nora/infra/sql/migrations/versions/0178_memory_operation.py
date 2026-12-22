"""Add append-only `memory_operation`, one record per person's `intake` dispute or forget,
and `nora_graph_claim_forgotten`, whether any revision of a claim was forgotten or restored away."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0178_memory_operation"
down_revision = "0177_learned_skills"
branch_labels = None
depends_on = None

# A restored revocation does not say whether a dispute or a forget made it: it counts as one.
# `nora_graph_revoked` looks at a restored revocation for one id only; this looks at the family.
_FORGOTTEN = """
CREATE FUNCTION nora_graph_claim_forgotten(p_unit text, p_id text) RETURNS boolean
        LANGUAGE sql STABLE STRICT AS $$
            WITH family AS (
                SELECT array_agg(member.graph_id) AS ids
                  FROM nora_graph_claim_family(p_unit, p_id) AS member(graph_id)
            )
            SELECT EXISTS (
                SELECT FROM forget_request f, family
                 WHERE f.unit = p_unit AND f.state = 'live' AND f.targets && family.ids
            ) OR EXISTS (
                SELECT FROM graph_restore_revocation o, family
                 WHERE o.unit = p_unit AND o.key_kind = 'graph' AND o.key_value = ANY(family.ids)
            )
        $$
"""


def upgrade() -> None:
    op.create_table(
        "memory_operation",
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("digest", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("actor", "id", name="pk_memory_operation"),
        sa.CheckConstraint(
            "length(actor) > 0 AND length(unit) > 0 AND length(subject) > 0",
            name="ck_memory_operation_ids",
        ),
        sa.CheckConstraint(
            "kind IN ('dispute', 'forget')", name="ck_memory_operation_kind",
        ),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_memory_operation_digest"),
        sa.CheckConstraint(
            "outcome IN ('complete', 'rejected')", name="ck_memory_operation_outcome",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason = 'no_such_claim'",
            name="ck_memory_operation_reason",
        ),
        sa.CheckConstraint(
            "(outcome = 'complete' AND reason IS NULL) "
            "OR (outcome = 'rejected' AND reason IS NOT NULL)",
            name="ck_memory_operation_outcome_reason",
        ),
    )
    op.execute(_FORGOTTEN)


def downgrade() -> None:
    op.execute("DROP FUNCTION nora_graph_claim_forgotten(text, text)")
    op.drop_table("memory_operation")
