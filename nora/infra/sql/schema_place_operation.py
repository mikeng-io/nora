"""Location's append-only record of each saved, renamed or removed place, keyed per actor. It
names a place by its id and keeps none of its words."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

# The vocabularies of `nora.location.domain.saved_places`, which this module may not import.
_KINDS = ("save_place", "rename_place", "remove_place")
_REASONS = ("no_such_room", "circle_unclear", "no_such_place", "not_yours", "stale_revision")


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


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
