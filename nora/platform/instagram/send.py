"""Send text first because Instagram media has no caption and a failed upload should leave the
explanation intact. Replace display names with @usernames and update offsets from left to right
because an ID alone produces no ping. The thread route must deploy with its bridge handler. 1:1
sends are refused. Whether the wire offset unit is UTF-16 is unmeasured; check it first if a chip
renders over the wrong span."""

from __future__ import annotations

import base64
import logging
import urllib.parse

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.ports import (
    LinkPreview,
    Mention,
    OutboundAttachment,
    OutboundQuote,
    SendResult,
    TextStyle,
)
from ...domain.utf16 import utf16_index, utf16_len
from ...infra.trace_propagation import propagation_headers

log = logging.getLogger("nora.instagram.send")


def _retry_after_seconds(value: str | None) -> float | None:
    """Accept delta seconds only. None means retryable without a delay hint."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _sent_timestamp(body: object) -> int | None:
    """Use platform time for quotes. None must not turn a delivered message into a failure."""
    if not isinstance(body, dict):
        return None
    value = body.get("timestamp_ms")
    # `bool` is an `int` in Python and `True` would silently become 1.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _sent_message_id(body: object) -> str | None:
    """Keep the ID for reactions, edits and replies. None does not invalidate delivery."""
    if not isinstance(body, dict):
        return None
    value = body.get("id")
    return value if isinstance(value, str) and value else None


def _apply_mention_handles(
    text: str, mentions: tuple[Mention, ...],
) -> tuple[str, list[dict[str, object]]]:
    """Splice left to right so each length change adjusts later wire offsets."""
    if not mentions:
        return text, []
    ordered = sorted(range(len(mentions)), key=lambda i: mentions[i].start)
    payload_by_index: dict[int, dict[str, object]] = {}
    delta = 0
    for i in ordered:
        m = mentions[i]
        recipient = (m.recipient or "").strip()
        # A mention naming nobody is dropped, never sent with an empty fbid.
        if not recipient:
            continue
        offset = m.start + delta          # shifted by every EARLIER rewrite
        if m.handle:
            wire_text = f"@{m.handle}"
            start = utf16_index(text, offset)
            end = utf16_index(text, offset + m.length)
            text = text[:start] + wire_text + text[end:]
            new_length = utf16_len(wire_text)
            payload_by_index[i] = {"fbid": recipient, "offset": offset, "length": new_length}
            delta += new_length - m.length
        else:
            payload_by_index[i] = {"fbid": recipient, "offset": offset, "length": m.length}
    # Restore input order after computing cumulative offsets in mandatory left-to-right order.
    return text, [payload_by_index[i] for i in range(len(mentions)) if i in payload_by_index]


#: The bridge's own shape for a message id (`domain.ParseMessageID`): 1 to 256
#: bytes, each printable ASCII other than a space.
_MAX_MESSAGE_ID_LENGTH = 256


def _usable_reply_to(message_id: str | None) -> str | None:
    """Drop invalid reply targets because the bridge rejects the entire message."""
    if not message_id:
        return None
    if len(message_id) > _MAX_MESSAGE_ID_LENGTH or not all(
        "!" <= ch <= "~" for ch in message_id
    ):
        log.warning("dropping a reply_to the bridge would refuse; sending unthreaded")
        return None
    return message_id


def messages_path(conversation_id: str) -> str:
    """`/threads/{thread_fbid}/messages` for one room. The id is quoted as ONE
    path segment, so no conversation id can address a different route."""
    return f"/threads/{urllib.parse.quote(conversation_id, safe='')}/messages"


class InstagramSender:
    def __init__(self, base_url: str, *, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _post(self, payload: dict, *, conversation_id: str) -> SendResult:
        """Forward the turn trace with each message request and map bridge statuses."""
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.post(
                    f"{self._base_url}{messages_path(conversation_id)}",
                    json=payload, headers=propagation_headers(),
                ) as resp,
            ):
                if resp.status == 200:
                    body = await resp.json()
                    return SendResult(
                        ok=True, timestamp=_sent_timestamp(body),
                        platform_message_id=_sent_message_id(body))
                if resp.status == 409:
                    # Never retry a challenged session because only a human can clear it and
                    # repeated attempts risk the account.
                    log.error(
                        "send refused: instagram session is checkpointed or logged out "
                        "(conversation=%s) — a human has to clear it; retrying would not",
                        conversation_id,
                    )
                    return SendResult(ok=False)
                if resp.status == 429:
                    retry_after = _retry_after_seconds(resp.headers.get("Retry-After"))
                    log.error("send rate-limited: HTTP 429 (conversation=%s)", conversation_id)
                    return SendResult(ok=False, retryable=True, retry_after=retry_after)
                if resp.status == 503:
                    # The Instagram socket is down or reconnecting. Transient
                    # by definition — the bridge reconnects on its own, so the
                    # caller may back off and retry rather than latch.
                    log.error("send failed: bridge not connected (conversation=%s)",
                              conversation_id)
                    return SendResult(ok=False, retryable=True)
                if resp.status == 413:
                    # Too long for Instagram, or over the bridge's body limit.
                    # The same message would be refused the same way.
                    log.error("send refused as too large: HTTP 413 (conversation=%s)",
                              conversation_id)
                    return SendResult(ok=False)
                log.error("send failed: HTTP %s (conversation=%s)",
                          resp.status, conversation_id)
                return SendResult(ok=False)
        except Exception as exc:               # noqa: BLE001 — a send failure is never fatal
            log.error("send failed: %s (conversation=%s)", type(exc).__name__, conversation_id)
            return SendResult(ok=False)

    async def send(
        self,
        target: ConversationTarget,
        text: str,
        *,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: OutboundQuote | None = None,
        request_id: str = "",
    ) -> SendResult:
        if target.conversation_type != "group":
            log.error("refusing to send to conversation_type=%r (1:1 is deny-by-default "
                      "this phase)", target.conversation_type)
            return SendResult(ok=False)

        # Use only the parent's platform ID because the bridge cannot address Signal-style author
        # and timestamp pairs.
        reply_to = _usable_reply_to(
            quote.platform_message_id if quote is not None else None,
        )

        # Replace handles only on the wire so audits and memory retain the original name even after
        # an account rename.
        text, mention_payload = _apply_mention_handles(text, mentions)

        # Every CONFIRMED piece's native handle — the text post and each
        # media post are their own stanzas with their own ids, and the
        # durable row's `platform_message_ids_json` holds the whole set.
        ids: list[str] = []
        sent_any = False
        last_ts: int | None = None
        # `or not attachments` so a text-less, attachment-less send still makes
        # the call and the bridge decides. Returning `ok=True` for a send that
        # never left the process would be a delivery status Nora invented.
        if text or not attachments:
            payload: dict[str, object] = {"text": text}
            if mention_payload:
                payload["mentions"] = mention_payload
            if reply_to:
                payload["reply_to"] = reply_to
            result = await self._post(payload, conversation_id=target.conversation_id)
            if not result.ok:
                # The words did not land. Sending the attachments anyway would
                # put an image in the room with nothing explaining it, and
                # would report the TEXT's failure as a success.
                return result
            sent_any = True
            if result.platform_message_id:
                ids.append(result.platform_message_id)
            last_ts = result.timestamp
            log.info("sent %d chars to %s (id=%s)",
                     len(text), target.conversation_id, request_id)

        for a in attachments:
            media_result = await self._post(
                {
                    "media": {
                        "data_base64": base64.b64encode(a.content).decode("ascii"),
                        "filename": a.filename,
                        "mimetype": a.media_type,
                    },
                    # Omit text and captions because the bridge refuses combined text and media.
                    **({"reply_to": reply_to} if reply_to else {}),
                },
                conversation_id=target.conversation_id,
            )
            if not media_result.ok:
                # Earlier pieces DID land. `ok=False` alone would let a
                # caller retry the whole send and double-post the parts that
                # already went out; `uncertain` is the honest state.
                if sent_any:
                    return SendResult(ok=False, uncertain=True)
                return media_result
            sent_any = True
            if media_result.platform_message_id:
                ids.append(media_result.platform_message_id)
            last_ts = media_result.timestamp
        if attachments:
            log.info("sent %d attachment(s) to %s (id=%s)",
                     len(attachments), target.conversation_id, request_id)
        return SendResult(
            ok=True, timestamp=last_ts,
            platform_message_id=ids[-1] if ids else None,
            platform_message_ids=tuple(dict.fromkeys(ids)))
