"""Serialize a normalised message for the Postgres Record."""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.actions import NeverSentError
from nora.domain.changes import line_change
from nora.domain.external_files import external_files_json, file_refs_in
from nora.domain.lineage import PORTAL
from nora.domain.media import media_json
from nora.domain.models import (
    DeliveryStatus,
    NormalizedMessage,
    PersonRef,
    mentions_json,
    recorded_raw_json,
)
from nora.domain.spoken import said_in_call
from nora.infra.sql.changes import publish
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE, PORTAL_OPEN

MentionResolver = Callable[[str, str], Awaitable[PersonRef | None]]
#: (platform, address) to the canonical person who holds that direct address, or None.
DirectOwnerResolver = Callable[[str, str], Awaitable[str | None]]
log = logging.getLogger("nora.infra.sql.audit")


def typed(message: NormalizedMessage) -> bool:
    """Whether a message, or the new wording of one, is nothing but what a person typed in a group:
    only its parser can say so, and a file, a link to one or a voice is more than that."""
    return (message.typed_words and message.conversation_type == "group" and not message.voice
            and not message.media and not message.media_blobs and not file_refs_in(message.body))


def record_insert_values(
    message: NormalizedMessage, is_nora: bool, delivery_status: DeliveryStatus,
    person_id: str | None, resolved_mentions: str | None, direct_owner: str | None = None,
) -> dict[str, object]:
    return {
        "direct_owner": direct_owner,
        "platform": message.platform,
        "conversation_id": message.conversation_id,
        "conversation_type": message.conversation_type,
        "sender_id": message.sender_id,
        "sender_name": message.sender_name,
        "person_id": person_id,
        "ts": message.timestamp,
        "body": message.body,
        "is_nora": int(is_nora),
        "delivery_status": delivery_status.value,
        "raw_json": recorded_raw_json(message),
        "quoted_ts": message.quote.quoted_ts if message.quote else None,
        "media_json": media_json(message.media_blobs),
        "external_files_json": external_files_json(message.external_files),
        "platform_message_id": message.message_id or None,
        "mentions_json": mentions_json(message.mentions),
        "mention_persons_json": resolved_mentions,
        "typed_words": not is_nora and typed(message),
    }


async def resolve_mention_people(
    platform: str, mentions: frozenset[str], resolve: MentionResolver | None,
) -> str | None:
    """Serialize the resolved mentions when the platform and resolver know them."""
    if resolve is None:
        return None
    resolved = {
        person.person_id for account in sorted(mentions)
        if (person := await resolve(platform, account)) is not None
    }
    return json.dumps(sorted(resolved))


async def resolve_live_mentions(
    message: NormalizedMessage, resolve: MentionResolver | None,
) -> str | None:
    try:
        return await resolve_mention_people(message.platform, message.mentions, resolve)
    except Exception:  # noqa: BLE001 — retain the message for backfill if identity is unavailable
        log.warning("mention identity unavailable")
        return None


class UnownedLineError(NeverSentError):
    """A line that must have an owner has none, so it is not written: nobody could read it."""


async def direct_line_owner(
    message: NormalizedMessage, person_id: str | None, is_nora: bool,
    resolve: DirectOwnerResolver | None, metrics: Any, required: bool = False,
) -> str | None:
    """The holder of a direct line's address; None for a group line. An unknown or unreadable
    holder, or a line someone else sent there, is stored unowned and counted, or refused where
    an owner is `required`."""
    if message.conversation_type != "dm":
        return None
    owner, reason = None, "unknown"
    if resolve is not None:
        try:
            owner = await resolve(message.platform, message.conversation_id)
        except Exception:  # noqa: BLE001 — no owner is known; names no person or address
            reason = "unavailable"
    if owner is not None and not is_nora and person_id != owner:
        owner, reason = None, "other_sender"  # never shown to the holder as their own words
    if owner is None and metrics is not None:
        metrics.inc("nora_direct_lines_unowned_total", platform=message.platform, reason=reason)
    if owner is None and required:
        raise UnownedLineError(reason)
    return owner


async def publish_portal_line(
    conn: AsyncConnection, message: NormalizedMessage, direct_owner: str | None, *,
    nora_line: int | None = None,
) -> None:
    """Tell the owner's streams of a new line of their portal room, and owe their devices a notice
    of `nora_line`, one of hers while notifications are on, in the writer's transaction: a
    rolled-back write does neither. No other line publishes."""
    if direct_owner is None or message.platform != PORTAL:
        return
    await publish(conn, line_change(direct_owner))
    if nora_line is not None and not said_in_call(message.raw):  # a call's line was heard
        try:
            async with conn.begin_nested():  # a fault costs the notice, never the line
                await _owe_notice(conn, direct_owner, nora_line)
        except Exception as exc:  # noqa: BLE001 — names no person
            log.error("device notice not owed: error=%s", type(exc).__name__)


async def _owe_notice(conn: AsyncConnection, person_id: str, line: int) -> None:
    """Owe the person's devices this line, or nothing while their portal shows it."""
    now = sa.func.clock_timestamp()
    looking = sa.exists().where(PORTAL_OPEN.c.person_id == person_id, PORTAL_OPEN.c.until > now)
    await conn.execute(
        sa.update(NOTIFIED_DEVICE).where(NOTIFIED_DEVICE.c.person_id == person_id).values(
            owed_line=sa.case((looking, None), else_=line),
            owed_at=sa.case((looking, None), else_=now),
            tries=0, due_at=sa.case((looking, None), else_=now)))


def edit_mentions_json(message: NormalizedMessage) -> str | None:
    """NULL («unknown») when an edit carried no mentions (`EditTarget.mentions_known`)."""
    if message.edit_of is not None and not message.edit_of.mentions_known:
        return None
    return mentions_json(message.mentions)
