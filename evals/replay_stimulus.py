"""Read a replay input from the source and bind it to the isolated front door."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from evals.case import Anchor, Replay
from nora.domain.models import NormalizedMessage, Quote
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationsUnavailableError,
    authority_url,
    capture_restore_revocations,
)
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.journey import Envelope, JourneyDriver, message_from_dict, message_to_dict


@dataclass(frozen=True, slots=True)
class RecordedInput:
    message: NormalizedMessage
    attachments: tuple[dict[str, Any], ...]
    digest: str

    def envelope(self, driver: JourneyDriver, index: int) -> Envelope:
        message = self.message
        sender = driver.subject.deps.persons.resolve(message.platform, message.sender_id)
        if sender is None:
            raise EvidenceError("replay sender is absent from subject identity")
        message = replace(message, sender_name=sender.name)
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
    if row["hidden_at"] is not None or any(
        (not unit or row["unit"] is None or unit == row["unit"]) and (
            (kind == "messages" and key == str(row["id"]))
            or (kind == "graph" and key == row["graph_id"])
        ) for unit, kind, key in overlay.keys
    ):
        raise EvidenceError("replay message or quote is revoked")


async def _quote_author(
    conn: AsyncConnection, row: Any, quoted_ts: int, overlay: RestoreRevocations,
) -> str:
    authors = (await conn.execute(text("""
        SELECT sender_id, id, hidden_at, to_jsonb(m)->>'unit' AS unit,
               to_jsonb(m)->>'graph_id' AS graph_id FROM messages m
        WHERE platform = :platform AND conversation_id = :conversation_id AND ts = :quoted_ts
        LIMIT 2
    """), {**row, "quoted_ts": quoted_ts})).mappings().all()
    if len(authors) != 1:
        raise EvidenceError("replay quote does not resolve to one source message")
    _require_visible(authors[0], overlay)
    return str(authors[0]["sender_id"])


async def _stored_message(
    conn: AsyncConnection, row: Any, overlay: RestoreRevocations,
) -> NormalizedMessage:
    if row["media_json"]:
        raise EvidenceError("replay attachments require the recorded source envelope")
    quote = None
    if row["quoted_ts"] is not None:
        author = await _quote_author(conn, row, row["quoted_ts"], overlay)
        quote = Quote(quoted_ts=row["quoted_ts"], author_id=author, text="")
    return NormalizedMessage(
        row["platform"], row["conversation_id"], row["conversation_type"],
        row["sender_id"], row["sender_name"], row["ts"], row["body"] or "",
        json.loads(row["raw_json"] or "{}"), quote=quote,
        mentions=frozenset(json.loads(row["mentions_json"] or "[]")),
        message_id=row["platform_message_id"] or "",
    )


async def read_replay(source_url: str, anchor: Anchor, replay: Replay) -> RecordedInput:
    """Read one visible post-cut inbound message, keeping source content private."""
    try:
        overlay = await capture_restore_revocations(authority_url(source_url))
    except RevocationsUnavailableError as exc:
        raise EvidenceError(str(exc)) from None
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition="replay_stimulus",
                        **overlay.mark.as_revocation_receipt())
    engine = create_async_engine(source_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            scope = {"id": replay.source_id, "platform": anchor.platform,
                     "room": anchor.conversation_id, "cut": anchor.before_ms}
            row = (await conn.execute(text("""
                SELECT id, hidden_at, to_jsonb(m)->>'unit' AS unit,
                       to_jsonb(m)->>'graph_id' AS graph_id,
                       platform, conversation_id, conversation_type, sender_id, sender_name,
                       ts, body, raw_json, media_json, mentions_json, quoted_ts, platform_message_id
                FROM messages m WHERE id = :id AND platform = :platform AND conversation_id = :room
                  AND ts > :cut AND is_nora = 0
                """), scope)).mappings().one_or_none()
            if row is None:
                raise EvidenceError("replay id is absent from post-cut inbound room messages")
            _require_visible(row, overlay)
            original = await _journal(conn, row)
            attachments = original.attachments if original else ()
            message = (message_from_dict(original.message or {}) if original
                       else await _stored_message(conn, row, overlay))
            if original and message.quote is not None:
                await _quote_author(conn, row, message.quote.quoted_ts, overlay)
            denied_media = {key for _, kind, key in overlay.keys if kind == "media_objects"}
            if denied_media.intersection(a.get("sha256") for a in attachments):
                raise EvidenceError("replay attachment is revoked")
            source = row["platform"], row["conversation_id"], row["sender_id"], row["ts"]
            if (message.platform, message.conversation_id, message.sender_id, message.timestamp
                    ) != source:
                raise EvidenceError("replay envelope disagrees with its source message")
            content = json.dumps([message_to_dict(message), attachments],
                                 ensure_ascii=False, sort_keys=True).encode()
            return RecordedInput(message, attachments, hashlib.sha256(content).hexdigest())
    finally:
        await engine.dispose()
