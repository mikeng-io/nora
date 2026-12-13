"""Serialize a normalised message for the Postgres Record."""

import json
import logging
from collections.abc import Awaitable, Callable

from nora.domain.external_files import external_files_json
from nora.domain.media import media_json
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef, mentions_json

MentionResolver = Callable[[str, str], Awaitable[PersonRef | None]]
log = logging.getLogger("nora.infra.sql.audit")


def record_insert_values(
    message: NormalizedMessage, is_nora: bool, delivery_status: DeliveryStatus,
    person_id: str | None, resolved_mentions: str | None,
) -> dict[str, object]:
    return {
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
        "raw_json": json.dumps(message.raw),
        "quoted_ts": message.quote.quoted_ts if message.quote else None,
        "media_json": media_json(message.media_blobs),
        "external_files_json": external_files_json(message.external_files),
        "platform_message_id": message.message_id or None,
        "mentions_json": mentions_json(message.mentions),
        "mention_persons_json": resolved_mentions,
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


def edit_mentions_json(message: NormalizedMessage) -> str | None:
    """NULL («unknown») when an edit carried no mentions (`EditTarget.mentions_known`)."""
    if message.edit_of is not None and not message.edit_of.mentions_known:
        return None
    return mentions_json(message.mentions)
