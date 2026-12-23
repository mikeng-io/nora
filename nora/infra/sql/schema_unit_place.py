"""The places people save for their unit, and location's append-only record of each place saved,
renamed or removed, keyed per actor. A record names a place by its id and keeps none of its words.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

# The vocabularies of `nora.location.domain.saved_places`, which this module may not import.
_KINDS = ("save_place", "rename_place", "remove_place")
_REASONS = ("no_such_unit", "no_such_place", "name_taken", "not_yours", "stale_revision")


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


UNIT_PLACE = sa.Table(
    "unit_place",
    METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    # What the place is looked up by, so a unit never holds two places under one name.
    sa.Column("name_key", sa.Text, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("note", sa.Text),
    sa.Column("saved_by", sa.Text, nullable=False),
    sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
    sa.UniqueConstraint("unit", "name_key", name="uq_unit_place_name"),
    sa.CheckConstraint("length(unit) > 0 AND length(name_key) > 0 AND length(saved_by) > 0",
                       name="ck_unit_place_named"),
)

PLACE_OPERATION = sa.Table(
    "place_operation",
    METADATA,
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("subject", sa.Text),
    sa.Column("revision", sa.BigInteger),
    sa.Column("digest", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("reason", sa.Text),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.PrimaryKeyConstraint("actor", "id", name="pk_place_operation"),
    sa.CheckConstraint("length(actor) > 0", name="ck_place_operation_actor"),
    sa.CheckConstraint(f"kind IN ({_sql_in(_KINDS)})", name="ck_place_operation_kind"),
    sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_place_operation_digest"),
    sa.CheckConstraint(
        "(outcome = 'complete' AND reason IS NULL AND subject IS NOT NULL) "
        "OR (outcome IN ('denied', 'rejected') AND reason IS NOT NULL "
        f"AND reason IN ({_sql_in(_REASONS)}))",
        name="ck_place_operation_outcome",
    ),
)
