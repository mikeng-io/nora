"""Let a person save a place for their unit: `unit_place`, whose history is kept, and
`place_operation`, one record per place saved, renamed or removed."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0194_saved_places"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "unit_place",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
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
    op.execute("CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE "
               "ON unit_place FOR EACH ROW EXECUTE FUNCTION nora_row_history('id')")
    op.execute("CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON unit_place "
               "FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()")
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
            "('no_such_unit', 'no_such_place', 'name_taken', 'not_yours', 'stale_revision'))",
            name="ck_place_operation_outcome",
        ),
    )


def downgrade() -> None:
    op.drop_table("place_operation")
    op.drop_table("unit_place")
    op.execute("DELETE FROM row_history WHERE table_name = 'unit_place'")
