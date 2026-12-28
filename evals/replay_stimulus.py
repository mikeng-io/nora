"""Read a replay input from the source and bind it to the isolated front door."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from evals.case import Anchor, Replay
from nora.domain.models import NormalizedMessage, Quote, parse_tags_everyone
from nora.platform.bridge.rehydrate import message_from_dict, message_to_dict
from nora.subject.circle import create_sql_engine
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import Envelope, JourneyDriver
from nora.subject.sandbox_restore import RestoreRevocations, acquire_replay_revocations


@dataclass(frozen=True, slots=True)
class RecordedInput:
    message: NormalizedMessage
    attachments: tuple[dict[str, Any], ...]
    digest: str
    #: The source recorded this message mentioning Nora's own account there.
    mentions_self: bool = False
    replies_to_self: bool = False

    def envelope(self, driver: JourneyDriver, index: int) -> Envelope:
        message = self.message
        sender = driver.subject.deps.persons.resolve(message.platform, message.sender_id)
        if sender is None:
            raise EvidenceError("replay sender is absent from subject identity")
        message = replace(message, sender_name=sender.name)
        if self.mentions_self or self.replies_to_self:
            own = driver.subject.deps.registry.identity_for(message.platform).primary
            if self.mentions_self:
                message = replace(message, mentions=message.mentions | {own})
            if self.replies_to_self and message.quote is not None:
                message = replace(message, quote=replace(message.quote, author_id=own))
        envelope = driver.message_envelope(
            sender, message.body, mention=False, event_id=f"eval-{index}", stamp=message.timestamp)
        return replace(envelope, conversation_type=message.conversation_type,
                       sender_id=message.sender_id, message=message_to_dict(message),
                       attachments=self.attachments)


async def _journal(conn: AsyncConnection, row: Any) -> Envelope | None:
    events = (await conn.execute(text("""
        SELECT payload->'envelope' FROM bridge_event
        WHERE platform = :platform AND conversation_id = :conversation_id
          AND sender_id = :sender_id AND kind = 'message' AND state = 'done'
          AND payload->'envelope'->>'sent_ms' = :sent_ms
          AND nullif(payload->'envelope'->'message'->>'message_id', '')
              IS NOT DISTINCT FROM :platform_message_id
        LIMIT 2
        """), {**row, "sent_ms": str(row["ts"])})).scalars().all()
    if len(events) > 1:
        raise EvidenceError("replay message has multiple source envelopes")
    return Envelope.from_fields(events[0]) if events else None


def _require_visible(row: Any, overlay: RestoreRevocations) -> None:
    if row["hidden_at"] is not None or overlay.revokes_native(
        "messages", str(row["id"]), unit=row["unit"], graph_id=row["graph_id"],
    ):
        raise EvidenceError("replay message or quote is revoked")


async def _quote_author(
    conn: AsyncConnection, row: Any, quoted_ts: int, overlay: RestoreRevocations,
) -> tuple[str, bool]:
    authors = (await conn.execute(text("""
        SELECT sender_id, is_nora, id, hidden_at, to_jsonb(m)->>'unit' AS unit,
               to_jsonb(m)->>'graph_id' AS graph_id FROM messages m
        WHERE platform = :platform AND conversation_id = :conversation_id AND ts = :quoted_ts
        LIMIT 2
    """), {**row, "quoted_ts": quoted_ts})).mappings().all()
    if len(authors) != 1:
        raise EvidenceError("replay quote does not resolve to one source message")
    _require_visible(authors[0], overlay)
    return str(authors[0]["sender_id"]), bool(authors[0]["is_nora"])


def _stored_message(row: Any) -> NormalizedMessage:
    if row["media_json"]:
        raise EvidenceError("replay attachments require the recorded source envelope")
    return NormalizedMessage(
        row["platform"], row["conversation_id"], row["conversation_type"],
        row["sender_id"], row["sender_name"], row["ts"], row["body"] or "",
        json.loads(row["raw_json"] or "{}"),
        mentions=frozenset(json.loads(row["mentions_json"] or "[]")),
        tags_everyone=parse_tags_everyone(row["raw_json"]) is True,
        message_id=row["platform_message_id"] or "",
    )


async def read_replay(
    source_url: str, anchor: Anchor, replay: Replay, *, revocation_authority_url: str | None = None,
) -> RecordedInput:
    """Read one visible post-cut inbound message, keeping source content private."""
    overlay = await acquire_replay_revocations(revocation_authority_url)
    engine = create_sql_engine(source_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            scope = {"id": replay.source_id, "platform": anchor.platform,
                     "room": anchor.conversation_id, "cut": anchor.before_ms}
            row = (await conn.execute(text("""
                SELECT id, hidden_at, to_jsonb(m)->>'unit' AS unit,
                       to_jsonb(m)->>'graph_id' AS graph_id,
                       platform, conversation_id, conversation_type, sender_id, sender_name,
                       ts, body, raw_json, media_json, mentions_json, quoted_ts,
                       platform_message_id,
                       EXISTS (SELECT 1 FROM messages n
                               WHERE n.is_nora = 1 AND n.platform = m.platform
                                 AND n.sender_id IN (SELECT jsonb_array_elements_text(
                                     coalesce(m.mentions_json, '[]')::jsonb))) AS mentions_nora
                FROM messages m WHERE id = :id AND platform = :platform AND conversation_id = :room
                  AND ts > :cut AND is_nora = 0
                """), scope)).mappings().one_or_none()
            if row is None:
                raise EvidenceError("replay id is absent from post-cut inbound room messages")
            _require_visible(row, overlay)
            original = await _journal(conn, row)
            attachments = original.attachments if original else ()
            message = (message_from_dict(original.message or {}) if original
                       else _stored_message(row))
            replies_to_self = False
            quoted_ts = message.quote.quoted_ts if message.quote else row["quoted_ts"]
            if quoted_ts is not None:
                author, replies_to_self = await _quote_author(conn, row, quoted_ts, overlay)
                if message.quote is not None and message.quote.author_id != author:
                    raise EvidenceError("replay quote disagrees with its source author")
                if original is None:
                    message = replace(message, quote=Quote(author, "", quoted_ts))
                elif message.quote is None:
                    raise EvidenceError("replay envelope is missing its recorded quote")
            if any(overlay.revokes_native("media_objects", a.get("sha256"), unit=row["unit"])
                   for a in attachments):
                raise EvidenceError("replay attachment is revoked")
            source = row["platform"], row["conversation_id"], row["sender_id"], row["ts"]
            if (message.platform, message.conversation_id, message.sender_id, message.timestamp
                    ) != source:
                raise EvidenceError("replay envelope disagrees with its source message")
            mentions_self = bool(row["mentions_nora"])
            inputs = [message_to_dict(message), attachments, mentions_self]
            if replies_to_self:
                inputs.append("reply_to_nora")
            content = json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode()
            return RecordedInput(message, attachments, hashlib.sha256(content).hexdigest(),
                                 mentions_self, replies_to_self)
    finally:
        await engine.dispose()
