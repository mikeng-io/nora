"""Let a person save a place: who saved it, when and their words on `presence_places`, empty for
the provider's own, and `place_operation`, one record per saved, renamed or removed place."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0194_saved_places"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("presence_places", sa.Column("saved_by", sa.Text))
    op.add_column("presence_places", sa.Column("saved_at", sa.DateTime(timezone=True)))
    op.add_column("presence_places", sa.Column("note", sa.Text))
    op.create_check_constraint("ck_presence_places_saved", "presence_places",
                               "(saved_by IS NULL) = (saved_at IS NULL)")
    op.create_table(
        "place_operation",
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
        sa.CheckConstraint("kind IN ('save_place', 'rename_place', 'remove_place')",
                           name="ck_place_operation_kind"),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_place_operation_digest"),
        sa.CheckConstraint(
            "(outcome = 'complete' AND reason IS NULL AND subject IS NOT NULL) "
            "OR (outcome IN ('denied', 'rejected') AND reason IS NOT NULL AND reason IN "
            "('no_such_room', 'circle_unclear', 'no_such_place', 'not_yours', "
            "'stale_revision'))",
            name="ck_place_operation_outcome",
        ),
    )


def downgrade() -> None:
    op.drop_table("place_operation")
    # A provider's snapshot would take a person's place for one it no longer lists.
    op.execute("DELETE FROM presence_places WHERE saved_by IS NOT NULL")
    op.drop_constraint("ck_presence_places_saved", "presence_places")
    op.drop_column("presence_places", "note")
    op.drop_column("presence_places", "saved_at")
    op.drop_column("presence_places", "saved_by")
