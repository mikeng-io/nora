"""Add the devices told that Nora wrote to the portal, the records of the operations that changed
them, and the portals that are being looked at."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0194_notified_devices"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def _clock() -> sa.TextClause:
    return sa.text("clock_timestamp()")


def upgrade() -> None:
    op.create_table(
        "notified_device",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("session_id", sa.Text, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("address", sa.Text, nullable=False),
        sa.Column("public_key", sa.Text, nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_clock()),
        sa.Column("owed_line", sa.BigInteger),
        sa.Column("owed_at", sa.DateTime(timezone=True)),
        sa.Column("tries", sa.Integer, nullable=False, server_default="0"),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("session_id", name="uq_notified_device_session"),
        sa.UniqueConstraint("address", name="uq_notified_device_address"),
        sa.CheckConstraint("length(person_id) > 0 AND length(session_id) > 0",
                           name="ck_notified_device_ids"),
        sa.CheckConstraint("due_at IS NULL OR owed_line IS NOT NULL",
                           name="ck_notified_device_due"),
        sa.CheckConstraint("(owed_line IS NULL) = (owed_at IS NULL)",
                           name="ck_notified_device_owed"),
    )
    op.create_index("idx_notified_device_person", "notified_device", ["person_id"])
    op.create_table(
        "notified_device_operation",
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("digest", sa.Text, nullable=False),
        sa.Column("device", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_clock()),
        sa.PrimaryKeyConstraint("actor", "id", name="pk_notified_device_operation"),
        sa.CheckConstraint(
            "kind IN ('add_notified_device', 'renew_notified_device', 'remove_notified_device')",
            name="ck_notified_device_operation_kind"),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'",
                           name="ck_notified_device_operation_digest"),
        sa.CheckConstraint(
            "(outcome = 'complete' AND reason IS NULL) "
            "OR (outcome = 'rejected' AND reason = 'no_such_device')",
            name="ck_notified_device_operation_outcome",
        ),
    )
    op.create_table(
        "portal_open",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("person_id", sa.Text, nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(person_id) > 0", name="ck_portal_open_person"),
    )
    op.create_index("idx_portal_open_person", "portal_open", ["person_id"])


def downgrade() -> None:
    op.drop_table("portal_open")
    op.drop_table("notified_device_operation")
    op.drop_table("notified_device")
