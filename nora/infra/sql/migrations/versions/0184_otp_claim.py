"""A code request is recorded without its code; the sender that makes the code claims it here,
or closes it without one when the account changed."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0184_otp_claim"
down_revision = "0183_portal_operation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("otp_challenge", "code_hash", existing_type=sa.Text, nullable=True)
    op.create_index(
        "idx_otp_challenge_waiting", "otp_challenge", ["expires_at"],
        postgresql_where=sa.text("code_hash IS NULL"),
    )
    op.create_table(
        "otp_claim",
        sa.Column("challenge_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("code_hash", sa.Text, nullable=True),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("challenge_id", name="otp_claim_pkey"),
        sa.CheckConstraint("code_hash ~ '^[0-9a-f]{64}$'", name="ck_otp_claim_code_hash"),
    )


def downgrade() -> None:
    # A claimed code goes back on its challenge; one never claimed, or closed, gets a hash no HMAC
    # matches.
    op.execute("""
        UPDATE otp_challenge c
           SET code_hash = coalesce(
               (SELECT k.code_hash FROM otp_claim k WHERE k.challenge_id = c.challenge_id),
               repeat('0', 64))
         WHERE c.code_hash IS NULL
    """)
    op.drop_table("otp_claim")
    op.drop_index("idx_otp_challenge_waiting", table_name="otp_challenge")
    op.alter_column("otp_challenge", "code_hash", existing_type=sa.Text, nullable=False)
