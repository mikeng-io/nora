"""What each call of a model took, and what a model cost from when."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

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
    # Why it failed. A call that went well has one only where its process ended right after it and
    # so cut off the pass.
    sa.Column("error_type", sa.Text),
    # What new things its pass took up: how many of each kind.
    sa.Column("woken_by", pg.JSONB(none_as_null=True)),
    # The later pass that took up what this one had left undone.
    sa.Column("taken_up_by", sa.Text),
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
    sa.CheckConstraint("pass_id IS NOT NULL OR (woken_by IS NULL AND taken_up_by IS NULL)",
                       name="ck_model_call_of_a_pass"),
    sa.Index("model_call_at", "at"),
    sa.Index("model_call_pass", "pass_id", "at", "id",
             postgresql_where=sa.text("pass_id IS NOT NULL")),
    sa.Index("model_call_taken_up_by", "taken_up_by",
             postgresql_where=sa.text("taken_up_by IS NOT NULL")),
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
