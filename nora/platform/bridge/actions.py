"""Verify authority in the reservation transaction. Require matching target, generation and a live
database-clock lease for work because expired owners cannot authorize actions. Only a journaled
receipt intent authorizes internal receipts. Redact a code from the stored request and its hash,
which would otherwise give the code back. An owner kind outside the closed set is a parse error;
an authority reference that does not resolve is a deny."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from nora.domain.actions import ActionOwner
from nora.infra.sql.schema import (
    BRIDGE_EVENT,
    BRIDGE_EVENT_ALIAS,
    BRIDGE_WORK,
    MESSAGES,
    OTP_CHALLENGE,
    OTP_CLAIM,
)

# Match the JavaScript contract because a work claim may act only while running.
LIVE_WORK_STATES = frozenset({"running"})

OTP_REDACTED = "[redacted]"


@dataclass(frozen=True)
class OwnerVerdict:
    """The authority answer: `ok` plus the pending outbound message row the
    action links (`bridge_action.message_id`), or `reason` when denied."""
    ok: bool
    reason: str = ""
    message_id: int | None = None


def stored_request(owner: ActionOwner, request: dict[str, Any]) -> dict[str, Any]:
    """Redact live OTP text from the stored JSON and its hash; the complete body is in flight
    only."""
    if owner.kind == "otp_challenge" and "text" in request:
        return {**request, "text": OTP_REDACTED}
    return request


async def _pending_outbound(
    conn: Any, *, platform: str, conversation_id: str,
    tag_id: str | None = None, row_id: int | None = None,
) -> int | None:
    """Verify the pending message row in scope by owner ID or linked tag."""
    pred = sa.and_(
        MESSAGES.c.is_nora == 1,
        MESSAGES.c.delivery_status == "pending",
        MESSAGES.c.platform == platform,
        MESSAGES.c.conversation_id == conversation_id)
    if tag_id is not None:
        pred &= sa.text("raw_json::jsonb ->> 'tag_id' = :tag")
    if row_id is not None:
        pred &= MESSAGES.c.id == row_id
    row = (await conn.execute(
        sa.select(MESSAGES.c.id).where(pred),
        {"tag": tag_id} if tag_id is not None else {})).one_or_none()
    return int(row[0]) if row is not None else None


async def validate_owner(
    conn: Any, *, platform: str, account_key: str, owner: ActionOwner,
    target_id: str, receipt_intents: frozenset[str] = frozenset(),
) -> OwnerVerdict:
    """Validate ownership in the reservation transaction against durable evidence, including
    journaled receipt intents. A denied owner answers ok=False, never raises; a store failure still
    raises so the route can answer unavailable."""
    oid = owner.id
    if owner.kind == "work":
        if not (oid.startswith("w-") and oid[2:].isdigit()):
            return OwnerVerdict(False, "malformed work owner id")
        if owner.generation is None:
            return OwnerVerdict(False, "work owner must declare a generation")
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == int(oid[2:])))).mappings().one_or_none()
        if row is None:
            return OwnerVerdict(False, "unknown work owner")
        if row["platform"] != platform or row["account_key"] != account_key:
            return OwnerVerdict(False, "owner platform/account mismatch")
        if row["conversation_id"] != target_id:
            return OwnerVerdict(False, "owner conversation mismatch")
        if row["state"] not in LIVE_WORK_STATES:
            return OwnerVerdict(False, "owner work is not running")
        if int(owner.generation) != row["generation"]:
            return OwnerVerdict(False, "stale owner generation")
        # Check the database-clock lease as well as generation because an expired claim can still
        # have the same generation.
        lease_live = (await conn.execute(sa.select(
            BRIDGE_WORK.c.id).where(
            BRIDGE_WORK.c.id == row["id"],
            BRIDGE_WORK.c.leased_until > sa.func.now()))).scalar_one_or_none()
        if lease_live is None:
            return OwnerVerdict(False, "owner lease expired")
        tag = (row["payload"] or {}).get("tag_id")
        message_id = (await _pending_outbound(
            conn, platform=platform, conversation_id=target_id, tag_id=tag)
            if isinstance(tag, str) and tag else None)
        return OwnerVerdict(True, message_id=message_id)

    if owner.kind == "event_receipt":
        if oid not in receipt_intents:
            # Not in this bridge's journal with a frozen receipt intent — an
            # HTTP caller cannot mint receipt authority from nothing.
            return OwnerVerdict(False, "no journaled receipt intent for owner")
        # Later-phase revocation: an event row that already closed cannot
        # collect another receipt (IG's client-facing gate).
        ev = (await conn.execute(sa.select(BRIDGE_EVENT.c.state).select_from(
            BRIDGE_EVENT.outerjoin(
                BRIDGE_EVENT_ALIAS,
                BRIDGE_EVENT_ALIAS.c.event_ref == BRIDGE_EVENT.c.id))
            .where(sa.or_(
                BRIDGE_EVENT.c.source_digest == oid,
                BRIDGE_EVENT.c.id == oid,
                BRIDGE_EVENT_ALIAS.c.event_id == oid),
                BRIDGE_EVENT.c.platform == platform,
                BRIDGE_EVENT.c.account_key == account_key))
        ).mappings().one_or_none()
        if ev is not None and ev["state"] != "open":
            return OwnerVerdict(False, "receipt event is terminal")
        return OwnerVerdict(True)

    if owner.kind == "otp_challenge":
        try:
            challenge = uuid.UUID(oid)
        except (ValueError, AttributeError, TypeError):
            return OwnerVerdict(False, "malformed otp challenge owner id")
        # A request a sender has not claimed, or closed, has no code, so there is nothing to send.
        row = (await conn.execute(sa.select(OTP_CHALLENGE).where(
            OTP_CHALLENGE.c.challenge_id == challenge,
            OTP_CHALLENGE.c.expires_at > sa.func.now(),
            OTP_CHALLENGE.c.code_hash.is_not(None) | sa.exists().where(
                OTP_CLAIM.c.challenge_id == challenge,
                OTP_CLAIM.c.code_hash.is_not(None))))).mappings().one_or_none()
        if row is None or row["platform"] != platform:
            return OwnerVerdict(False, "unknown, expired or uncoded otp challenge owner")
        message_id = await _pending_outbound(
            conn, platform=platform, conversation_id=target_id,
            tag_id=f"otp-{oid}")
        if message_id is None:
            return OwnerVerdict(
                False, "no pending outbound row for otp challenge")
        return OwnerVerdict(True, message_id=message_id)

    if owner.kind == "live_invocation":
        if not oid.isdigit():
            return OwnerVerdict(False, "malformed live invocation owner id")
        message_id = await _pending_outbound(
            conn, platform=platform, conversation_id=target_id,
            row_id=int(oid))
        if message_id is None:
            return OwnerVerdict(
                False, "no pending outbound row for live invocation")
        return OwnerVerdict(True, message_id=message_id)

    return OwnerVerdict(False, f"unknown owner kind {owner.kind!r}")
