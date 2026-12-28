"""One-time codes: the challenge a request records, the sender's claim and the attempts."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA


def _recorded_at() -> sa.Column[Any]:
    """Use insert time because now() is fixed at transaction start."""
    return sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    )


# Keep requests apart from attempts so failures stay countable. A code is never stored, only
# its HMAC-SHA256 under a server secret; a request is recorded without it (`code_hash` NULL)
# and the sender's `otp_claim` row holds it.
OTP_CHALLENGE = sa.Table(
    "otp_challenge",
    METADATA,
    sa.Column("challenge_id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("purpose", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("account_proof", pg.JSONB(none_as_null=True)),
    sa.Column("code_hash", sa.Text),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    _recorded_at(),
    sa.CheckConstraint("purpose IN ('sign_in', 'adopt')", name="ck_otp_challenge_purpose"),
    sa.CheckConstraint(
        "platform IN ('signal', 'whatsapp') OR purpose = 'adopt' "
        "AND platform IN ('discord', 'instagram', 'telegram')", name="ck_otp_challenge_platform",
    ),
    sa.CheckConstraint("code_hash ~ '^[0-9a-f]{64}$'", name="ck_otp_challenge_code_hash"),
    sa.CheckConstraint("expires_at > issued_at", name="ck_otp_challenge_expiry"),
)
IDX_OTP_CHALLENGE_PERSON = sa.Index(
    "idx_otp_challenge_person",
    OTP_CHALLENGE.c.person_id, OTP_CHALLENGE.c.purpose, OTP_CHALLENGE.c.issued_at,
)
IDX_OTP_CHALLENGE_WAITING = sa.Index(
    "idx_otp_challenge_waiting", OTP_CHALLENGE.c.expires_at,
    postgresql_where=OTP_CHALLENGE.c.code_hash.is_(None),
)

# One row per challenge a sender decided: the primary key lets one sender, once, make its code.
# No hash closes the request without one, because its account changed: never sent, never valid.
OTP_CLAIM = sa.Table(
    "otp_claim",
    METADATA,
    # No foreign key, for the reason `otp_attempt` gives.
    sa.Column("challenge_id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("code_hash", sa.Text),
    _recorded_at(),
    sa.CheckConstraint("code_hash ~ '^[0-9a-f]{64}$'", name="ck_otp_claim_code_hash"),
)

OTP_ATTEMPT = sa.Table(
    "otp_attempt",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    # No foreign key, for the reason `documents` gives: a restore copies the
    # append-only tables in no particular order.
    sa.Column("challenge_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("ok", sa.Boolean, nullable=False),
    sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
    _recorded_at(),
)
# One successful attempt per challenge, decided by Postgres: two requests carrying
# the right code at the same moment cannot both sign in.
UQ_OTP_ATTEMPT_OK = sa.Index(
    "uq_otp_attempt_ok", OTP_ATTEMPT.c.challenge_id,
    unique=True, postgresql_where=OTP_ATTEMPT.c.ok,
)
