"""instagram-bridge send: `POST /threads/{thread_fbid}/messages`, once for the text and once
per attachment. Never raises.
"""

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
    """Parse a `Retry-After` header as seconds — delta-seconds form only, mirroring
    `nora.platform.whatsapp.send._retry_after_seconds`. A missing or unparseable header
    degrades to None: the caller still learns the send is retryable, just without a hint
    of how long to wait.
    """
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _sent_timestamp(body: object) -> int | None:
    """`timestamp_ms` out of the bridge's `{id, timestamp_ms}` result."""
    if not isinstance(body, dict):
        return None
    value = body.get("timestamp_ms")
    # `bool` is an `int` in Python and `True` would silently become 1.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _sent_message_id(body: object) -> str | None:
    """`id` out of the bridge's `{id, timestamp_ms}` result — the `mid.$…` a later reaction,
    edit or quote (`reply_to`) names the sent message by. Anything absent or not a string
    degrades to None, `_sent_timestamp`'s rule: a send that reached the group must never
    be reported as failed over a missing field.
    """
    if not isinstance(body, dict):
        return None
    value = body.get("id")
    return value if isinstance(value, str) and value else None


def _apply_mention_handles(
    text: str, mentions: tuple[Mention, ...],
) -> tuple[str, list[dict[str, object]]]:
    """Rewrite `text` for every `Mention` that carries a `.handle`, and return the (possibly
    rewritten) text alongside the wire's `{fbid, offset, length}` list — see the module
    docstring for WHY Instagram needs the text itself rewritten and not merely the
    metadata forwarded.
    """
    if not mentions:
        return text, []
    ordered = sorted(range(len(mentions)), key=lambda i: mentions[i].start)
    payload_by_index: dict[int, dict[str, object]] = {}
    delta = 0
    for i in ordered:
        m = mentions[i]
        recipient = (m.recipient or "").strip()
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
    # Restore arrival order — `ordered` walked left to right for the splice,
    # which is a REQUIREMENT (the delta above depends on it), but the wire
    # list itself has no ordering contract of its own, and returning it in
    # the order `mentions` arrived in is one less thing to explain later.
    return text, [payload_by_index[i] for i in range(len(mentions)) if i in payload_by_index]


#: The bridge's own shape for a message id (`domain.ParseMessageID`): 1 to 256
#: bytes, each printable ASCII other than a space.
_MAX_MESSAGE_ID_LENGTH = 256


def _usable_reply_to(message_id: str | None) -> str | None:
    """The quote's platform message id if the bridge will accept it as a `reply_to`, else
    None.
    """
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
        """One message POSTed to the room's messages, with the bridge's status
        mapping. Every request carries the turn's trace context
        (`propagation_headers`), so the bridge's spans join Nora's trace."""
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
                    # A CHECKPOINT. Explicitly NOT retryable: the session is
                    # challenged and only a human can clear it, and hammering
                    # a challenged account is how a captcha becomes a ban
                    # (the bridge's status table, `errors.go`). Found in the
                    # room's lookup or in the send itself, it reads the same.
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

        # `reply_to` is the parent's PLATFORM message id (`mid.$…`), which is
        # the only handle this wire accepts. `OutboundQuote.ts`/`author_id` are
        # Signal's scheme and cannot reconstruct one, so a quote without the
        # id sends unthreaded — a reply that lost its thread is still a reply.
        # One the bridge would refuse is dropped the same way
        # (`_usable_reply_to`), rather than losing the message to a 400.
        reply_to = _usable_reply_to(
            quote.platform_message_id if quote is not None else None,
        )

        # Rewritten HERE, not upstream: `nora.agent.outbound.OutboundComposer`
        # owns the drafted TEXT (audited, guarded, identical for every
        # platform) and must keep owning it — see `Mention.handle`'s own
        # docstring for why the wire-only substitution belongs on this side of
        # that boundary. The row `nora.agent.guards.Deliverer` writes to A9
        # before this call holds the drafted `"@Miles Novak"` form, which is
        # deliberate: it is what Nora MEANT, in the name she and the
        # transcript already use for this person, and it is what her memory
        # should read back — not a bare `nka_bpumvg` handle a future rename
        # could orphan. The precedent for
        # "the audited string and the wire string may differ" is `send_gif`'s
        # `record_text` (`tests/architecture/test_outbound_offsets_are_
        # computed_last.py`); this is the same shape one layer further out.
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
                    # No `text` and no `caption`, ever: the wire has nowhere
                    # to put either, and the bridge refuses a body carrying
                    # both text and media. See the module docstring.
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
