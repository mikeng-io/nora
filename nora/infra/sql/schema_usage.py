"""What each call of a model took, and what a model cost from when."""

from __future__ import annotations

import sqlalchemy as sa

from nora.infra.sql.metadata import METADATA

MODEL_CALL = sa.Table(
    "model_call",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
    sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    # Empty for a call of a private room, and for one of which nothing says whose it is.
    sa.Column("unit_key", sa.Text),
    sa.Column("job", sa.Text, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    # The one that answered, by the provider's own word. Empty where it did not say.
    sa.Column("served_model", sa.Text),
    # Empty where the provider did not tell, never zero. The cached ones are among the input.
    sa.Column("input_tokens", sa.BigInteger),
    sa.Column("cached_tokens", sa.BigInteger),
    sa.Column("output_tokens", sa.BigInteger),
    sa.Column("duration_ms", sa.Integer, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("pass_id", sa.Text),
    # What woke her for that pass.
    sa.Column("occasion", sa.Text),
    sa.Column("trace_id", sa.Text),
    sa.Column("error_type", sa.Text),
    sa.Column("wake_key", sa.Text),
    sa.Column("wake_kinds", sa.ARRAY(sa.Text)),
    sa.CheckConstraint("pass_id IS NOT NULL OR (wake_key IS NULL AND wake_kinds IS NULL)",
                       name="ck_model_call_inputs"),
    sa.Index("model_call_wake", "unit_key", "wake_key", "at",
             postgresql_where=sa.text("wake_key IS NOT NULL")),
    sa.CheckConstraint("input_tokens >= 0", name="ck_model_call_input"),
    sa.CheckConstraint("cached_tokens >= 0 AND cached_tokens <= input_tokens",
                       name="ck_model_call_cached"),
    sa.CheckConstraint("output_tokens >= 0", name="ck_model_call_output"),
    sa.CheckConstraint("duration_ms >= 0", name="ck_model_call_duration"),
    sa.CheckConstraint("outcome IN ('ok', 'failed', 'timeout')", name="ck_model_call_outcome"),
    # Nothing leads from a call of nobody's to the pass or the trace it was made in.
    sa.CheckConstraint("unit_key IS NOT NULL OR (pass_id IS NULL AND trace_id IS NULL "
                       "AND occasion IS NULL)",
                       name="ck_model_call_private"),
    sa.Index("model_call_at", "at"),
    sa.Index("model_call_pass", "pass_id", "at", "id",
             postgresql_where=sa.text("pass_id IS NOT NULL")),
)

MODEL_PRICE = sa.Table(
    "model_price",
    METADATA,
    sa.Column("model", sa.Text, primary_key=True),
    # `listed` is the maker's price, from a release; `set` is the operator's, which wins.
    sa.Column("source", sa.Text, primary_key=True),
    sa.Column("valid_from", sa.DateTime(timezone=True), primary_key=True),
    sa.Column("currency", sa.Text, nullable=False),
    sa.Column("input_per_million", sa.Numeric, nullable=False),
    sa.Column("cached_per_million", sa.Numeric, nullable=False),
    sa.Column("output_per_million", sa.Numeric, nullable=False),
    # Which change set it. Empty where none was recorded, as of a list price. No foreign key: the
    # price holds as long as it stands, whatever becomes of the record of who set it.
    sa.Column("operation_id", sa.Text),
    sa.CheckConstraint("source IN ('listed', 'set')", name="ck_model_price_source"),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_model_price_currency"),
    sa.CheckConstraint(
        "input_per_million >= 0 AND cached_per_million >= 0 AND output_per_million >= 0",
        name="ck_model_price_amounts"),
)
