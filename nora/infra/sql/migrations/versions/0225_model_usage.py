"""Add `model_call`, what each call of a model took, and `model_price`, what a model cost from when.

Both start empty: calls made before are not known here, and a model without a price is not priced.
The index on the claims finds a reflection's by its pass, for the read of passes.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0225_model_usage"
down_revision = "0224_source_health_stretch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_call",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unit_key", sa.Text),
        sa.Column("job", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("served_model", sa.Text),
        sa.Column("input_tokens", sa.BigInteger),
        sa.Column("cached_tokens", sa.BigInteger),
        sa.Column("output_tokens", sa.BigInteger),
        sa.Column("duration_ms", sa.Integer, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("pass_id", sa.Text),
        sa.Column("occasion", sa.Text),
        sa.Column("trace_id", sa.Text),
        sa.CheckConstraint("input_tokens >= 0", name="ck_model_call_input"),
        sa.CheckConstraint("cached_tokens >= 0 AND cached_tokens <= input_tokens",
                           name="ck_model_call_cached"),
        sa.CheckConstraint("output_tokens >= 0", name="ck_model_call_output"),
        sa.CheckConstraint("duration_ms >= 0", name="ck_model_call_duration"),
        sa.CheckConstraint("outcome IN ('ok', 'failed', 'timeout')", name="ck_model_call_outcome"),
        sa.CheckConstraint("unit_key IS NOT NULL OR (pass_id IS NULL AND trace_id IS NULL "
                           "AND occasion IS NULL)",
                           name="ck_model_call_private"),
    )
    op.create_index("model_call_at", "model_call", ["at"])
    op.create_index("model_call_pass", "model_call", ["pass_id", "at", "id"],
                    postgresql_where=sa.text("pass_id IS NOT NULL"))
    op.create_table(
        "model_price",
        sa.Column("model", sa.Text, primary_key=True),
        sa.Column("source", sa.Text, primary_key=True),
        sa.Column("valid_from", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("currency", sa.Text, nullable=False),
        sa.Column("input_per_million", sa.Numeric, nullable=False),
        sa.Column("cached_per_million", sa.Numeric, nullable=False),
        sa.Column("output_per_million", sa.Numeric, nullable=False),
        sa.CheckConstraint("source IN ('listed', 'set')", name="ck_model_price_source"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_model_price_currency"),
        sa.CheckConstraint(
            "input_per_million >= 0 AND cached_per_million >= 0 AND output_per_million >= 0",
            name="ck_model_price_amounts"),
    )
    # The running Nora writes claims: give up and be tried again rather than hold it up.
    timeout = op.get_bind().exec_driver_sql("SHOW lock_timeout").scalar_one()
    op.execute("SET LOCAL lock_timeout = '750ms'")
    op.create_index("idx_graph_stimulus_claim_pass", "graph_stimulus_claim", ["pass_id"])
    op.get_bind().exec_driver_sql("SELECT set_config('lock_timeout', %s, true)", (timeout,))


def downgrade() -> None:
    op.drop_index("idx_graph_stimulus_claim_pass", "graph_stimulus_claim")
    op.drop_table("model_price")
    op.drop_table("model_call")
