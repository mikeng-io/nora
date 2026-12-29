"""Versioned rollup build state and unit rollup tables."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA
from nora.infra.sql.schema_helpers import recorded_at

# Identify a rollup build by code and parameters so separate derivations remain distinguishable.
ROLLUP_BUILD = sa.Table(
    "rollup_build",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("code_version", sa.Text, nullable=False),
    sa.Column("params_sha256", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("through_ms", sa.BigInteger, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.Column("switched_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_by", sa.BigInteger, nullable=True),
    sa.Column("detail", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.CheckConstraint(
        "status IN ('building', 'current', 'superseded', 'abandoned')",
        name="ck_rollup_build_status",
    ),
)

UQ_ROLLUP_BUILD_CURRENT = sa.Index(
    "uq_rollup_build_current", ROLLUP_BUILD.c.status,
    unique=True, postgresql_where=ROLLUP_BUILD.c.status == "current",
)

# Resume each person's presence fold independently within its build.
ROLLUP_FOLD_STATE = sa.Table(
    "rollup_fold_state",
    METADATA,
    sa.Column("build_id", sa.BigInteger, primary_key=True),
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("pos_recorded_ms", sa.BigInteger, nullable=False),
    sa.Column("pos_rank", sa.Integer, nullable=False),
    sa.Column("pos_id", sa.BigInteger, nullable=False),
    sa.Column("logical_now_ms", sa.BigInteger, nullable=False),
    sa.Column("frontier_ts", sa.BigInteger, nullable=False),
    sa.Column(
        "window_fix_ids", pg.ARRAY(sa.Integer), nullable=False,
        server_default=sa.text("'{}'::integer[]"),
    ),
    sa.Column("tags_sha256", sa.Text, nullable=True),
    sa.Column("open_stay", pg.JSONB, nullable=True),
    sa.Column("late_fixes", sa.Integer, nullable=False, server_default=sa.text("0")),
    recorded_at(),
)


def _unit_rollup_columns() -> list[sa.Column[Any]]:
    """Share build, unit, lineage and valid time across unit rollups."""
    return [
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("build_id", sa.BigInteger, nullable=False),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("build_lineage", pg.JSONB, nullable=False),
        sa.Column("valid_from_ms", sa.BigInteger, nullable=False),
        sa.Column("valid_to_ms", sa.BigInteger, nullable=False),
        sa.Column("as_of_ms", sa.BigInteger, nullable=False),
        recorded_at(),
    ]


# Derive co-location from overlapping stays of unit members.
ROLLUP_COLOCATION = sa.Table(
    "rollup_colocation",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("persons", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("place_label", sa.Text, nullable=True),
    sa.Column("saved_place_id", sa.Text, nullable=True),
    sa.Column(
        "at_home_of", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column(
        "homes_unknown", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("stay_count", sa.Integer, nullable=False),
    sa.Column("open", sa.Integer, nullable=False, server_default=sa.text("0")),
)

#: Outing: a co-location of two or more members away from every
#: member's home, proved (no member's home unknown).
ROLLUP_OUTING = sa.Table(
    "rollup_outing",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("persons", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("place_label", sa.Text, nullable=True),
    sa.Column("saved_place_id", sa.Text, nullable=True),
    sa.Column("open", sa.Integer, nullable=False, server_default=sa.text("0")),
    # Use the centre's areas only without a saved place.
    sa.Column("district", sa.Text, nullable=True),
    sa.Column("city", sa.Text, nullable=True),
)

# Group activity by Hong Kong calendar day within each unit.
ROLLUP_DAYBOOK = sa.Table(
    "rollup_daybook",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("local_date", sa.Text, nullable=False),
    sa.Column("stays", pg.JSONB, nullable=False),
    sa.Column("stay_ms", sa.BigInteger, nullable=False),
    sa.Column("home_ms", sa.BigInteger, nullable=False),
    sa.Column("colocation_ms", sa.BigInteger, nullable=False),
    sa.Column(
        "with_persons", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("outings", sa.Integer, nullable=False),
    sa.Column("rooms", pg.JSONB, nullable=False),
    sa.Column("messages", sa.Integer, nullable=False),
    sa.Column("reactions", sa.Integer, nullable=False),
    sa.Column("items_posted", sa.Integer, nullable=True),
)

#: Tie: how much two members of a unit interacted in one ISO week,
#: each direction apart. `person_a < person_b`.
ROLLUP_TIE = sa.Table(
    "rollup_tie",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("person_a", sa.Text, nullable=False),
    sa.Column("person_b", sa.Text, nullable=False),
    sa.Column("iso_week", sa.Text, nullable=False),
    sa.Column("replies_ab", sa.Integer, nullable=False),
    sa.Column("replies_ba", sa.Integer, nullable=False),
    sa.Column("mentions_ab", sa.Integer, nullable=False),
    sa.Column("mentions_ba", sa.Integer, nullable=False),
    sa.Column("reactions_ab", sa.Integer, nullable=False),
    sa.Column("reactions_ba", sa.Integer, nullable=False),
    sa.Column("colocation_ms", sa.BigInteger, nullable=False),
    sa.CheckConstraint("person_a < person_b", name="ck_rollup_tie_pair_order"),
)

# Key responses by the recorded send so identical messages remain distinguishable.
ROLLUP_RESPONSE = sa.Table(
    "rollup_response",
    METADATA,
    *_unit_rollup_columns(),
    sa.Column("message_id", sa.Integer, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("sent_ts", sa.BigInteger, nullable=False),
    sa.Column("replies", sa.Integer, nullable=False),
    sa.Column("reactions", sa.Integer, nullable=False),
    sa.Column("edits", sa.Integer, nullable=False),
    sa.Column("follows", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "responders", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column(
        "named_persons", pg.ARRAY(sa.Text), nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("intent", sa.Text, nullable=True),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.CheckConstraint(
        "outcome IN ('open', 'responded', 'silent', 'unanswered', 'unknown')",
        name="ck_rollup_response_outcome",
    ),
)

IDX_ROLLUP_COLOCATION_KEY = sa.Index(
    "idx_rollup_colocation_key",
    ROLLUP_COLOCATION.c.build_id, ROLLUP_COLOCATION.c.unit, ROLLUP_COLOCATION.c.valid_from_ms,
)
IDX_ROLLUP_OUTING_KEY = sa.Index(
    "idx_rollup_outing_key",
    ROLLUP_OUTING.c.build_id, ROLLUP_OUTING.c.unit, ROLLUP_OUTING.c.valid_from_ms,
)
IDX_ROLLUP_DAYBOOK_KEY = sa.Index(
    "idx_rollup_daybook_key",
    ROLLUP_DAYBOOK.c.build_id, ROLLUP_DAYBOOK.c.unit, ROLLUP_DAYBOOK.c.person_id,
    ROLLUP_DAYBOOK.c.local_date,
)
IDX_ROLLUP_TIE_KEY = sa.Index(
    "idx_rollup_tie_key", ROLLUP_TIE.c.build_id, ROLLUP_TIE.c.unit, ROLLUP_TIE.c.iso_week,
)
IDX_ROLLUP_RESPONSE_KEY = sa.Index(
    "idx_rollup_response_key",
    ROLLUP_RESPONSE.c.build_id, ROLLUP_RESPONSE.c.unit, ROLLUP_RESPONSE.c.message_id,
)
