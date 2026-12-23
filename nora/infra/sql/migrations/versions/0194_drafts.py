"""The words Nora proposes to say in a room for somebody, kept until they approve them."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0194_drafts"
down_revision = "0193_revoked_one_plan"
branch_labels = None
depends_on = None


def _at(name: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "drafts",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("asker", sa.Text, nullable=False),
        sa.Column("said_as", sa.Text, nullable=False),
        sa.Column("source_platform", sa.Text, nullable=False),
        sa.Column("source_conversation_id", sa.Text, nullable=False),
        sa.Column("message_id", sa.BigInteger),
        sa.Column("platform", sa.Text, nullable=False),
        sa.Column("conversation_id", sa.Text, nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        _at("made_at", nullable=False),
        _at("open_until", nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default="waiting"),
        sa.Column("reason", sa.Text),
        sa.Column("approval_id", pg.UUID(as_uuid=True)),
        _at("approved_at"),
        _at("claimed_at"),
        _at("settled_at"),
        sa.CheckConstraint("length(asker) > 0 AND length(said_as) > 0 AND length(body) > 0",
                           name="ck_drafts_said"),
        sa.CheckConstraint("open_until > made_at", name="ck_drafts_open"),
        sa.CheckConstraint(
            "(state IN ('waiting', 'approved', 'sending', 'sent', 'uncertain') "
            "AND reason IS NULL) "
            "OR (state = 'lapsed' AND reason IN ('expired', 'replaced', 'said')) "
            "OR (state = 'refused' AND reason IN ('not_allowed', 'guard', 'unreachable'))",
            name="ck_drafts_state",
        ),
        sa.CheckConstraint(
            "(approval_id IS NULL) = (approved_at IS NULL) "
            "AND (approval_id IS NULL OR state NOT IN ('waiting', 'lapsed')) "
            "AND (approval_id IS NOT NULL OR state IN ('waiting', 'lapsed', 'uncertain')) "
            "AND (claimed_at IS NOT NULL OR state NOT IN ('sending', 'sent', 'uncertain'))",
            name="ck_drafts_approval",
        ),
    )
    op.create_index("idx_drafts_asker", "drafts",
                    ["asker", sa.text("made_at DESC"), sa.text("id DESC")])
    op.create_index("uq_drafts_approval", "drafts", ["asker", "approval_id"], unique=True,
                    postgresql_where=sa.text("approval_id IS NOT NULL"))
    op.create_index("uq_drafts_waiting", "drafts", ["asker", "platform", "conversation_id"],
                    unique=True, postgresql_where=sa.text("state = 'waiting'"))
    op.create_index("idx_drafts_owed", "drafts", ["approved_at"],
                    postgresql_where=sa.text("state IN ('approved', 'sending')"))
    op.create_index("idx_drafts_waiting", "drafts", ["open_until"],
                    postgresql_where=sa.text("state = 'waiting'"))


def downgrade() -> None:
    op.drop_table("drafts")
