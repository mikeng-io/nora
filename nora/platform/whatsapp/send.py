"""Refuse direct messages outside the identity list before HTTP, including when the list is absent.
Unsupported decoration falls back to plain text. Caption only the first attachment and skip the
separate text send to avoid duplicate replies. The bridge expects a media kind instead of a MIME
type."""

from __future__ import annotations

import base64
import logging
from collections.abc import Awaitable, Callable, Set

import aiohttp

from ...domain.media import parse_media_type
from ...domain.models import ConversationTarget
from ...domain.ports import LinkPreview, Mention, OutboundAttachment, SendResult, TextStyle
from ...infra.service_auth import service_auth_headers

log = logging.getLogger("nora.whatsapp.send")

# Use the bridge's closed media vocabulary because unknown kinds receive HTTP 400.
_BRIDGE_MEDIA_KINDS = frozenset({"image", "video", "audio"})


def _bridge_media_kind(media_type: str) -> str:
    """Map image, video and audio MIME families directly and use document otherwise."""
    top, _ = parse_media_type(media_type)
    return top if top in _BRIDGE_MEDIA_KINDS else "document"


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
    """Keep the stanza ID for reactions and withdrawals. None does not invalidate delivery."""
    if not isinstance(body, dict):
        return None
    value = body.get("id")
    return value if isinstance(value, str) and value else None


class WhatsAppSender:
    def __init__(
        self, base_url: str, *, timeout: float = 10.0,
        dm_recipients: Set[str] = frozenset(),
        dm_gate: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        self._dm_recipients = dm_recipients
        # The managed backend's live gate: consulted FIRST when present,
        # answered per send, and an outage fails the send — never an allow.
        self._dm_gate = dm_gate
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _post(self, path: str, payload: dict, *, conversation_id: str) -> SendResult:
        """One POST against the bridge, with the contract's status mapping."""
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.post(
                    f"{self._base_url}{path}", json=payload,
                    headers=service_auth_headers(),
                ) as resp,
            ):
                if resp.status == 200:
                    body = await resp.json()
                    return SendResult(
                        ok=True, timestamp=_sent_timestamp(body),
                        platform_message_id=_sent_message_id(body))
                if resp.status == 429:
                    retry_after = _retry_after_seconds(resp.headers.get("Retry-After"))
                    log.error("send rate-limited: HTTP 429 (conversation=%s)", conversation_id)
                    return SendResult(ok=False, retryable=True, retry_after=retry_after)
                if resp.status == 503:
                    # The WhatsApp socket is down. Transient by definition —
                    # the bridge reconnects on its own, so the caller may
                    # back off and retry rather than latch a failure.
                    log.error("send failed: bridge not connected (conversation=%s)",
                              conversation_id)
                    return SendResult(ok=False, retryable=True)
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
        request_id: str = "",
    ) -> SendResult:
        # Logs name a 1:1 chat "dm", never its JID: a phone number in a log
        # line is an identifier at rest in a file the operator greps.
        where = target.conversation_id
        if target.conversation_type == "dm":
            where = "dm"
            if self._dm_gate is not None:
                try:
                    allowed = await self._dm_gate(target.conversation_id)
                except Exception as error:  # noqa: BLE001 — raising would read as a send in doubt
                    log.error("recipient check failed; not sent: error=%s", type(error).__name__)
                    return SendResult(ok=False)
                if not allowed:
                    log.error("refusing a direct message to a JID "
                              "the identity backend does not know")
                    return SendResult(ok=False)
            elif target.conversation_id not in self._dm_recipients:
                log.error("refusing a direct message to a JID not in identity.toml")
                return SendResult(ok=False)
        elif target.conversation_type != "group":
            log.error("refusing to send to conversation_type=%r", target.conversation_type)
            return SendResult(ok=False)

        if attachments:
            ids: list[str] = []
            for i, a in enumerate(attachments):
                payload: dict[str, object] = {
                    "jid": target.conversation_id,
                    "media_type": _bridge_media_kind(a.media_type),
                    "mimetype": a.media_type,
                    "data_base64": base64.b64encode(a.content).decode("ascii"),
                    "filename": a.filename,
                }
                # The caption carries the message text, on the FIRST
                # attachment only — the rest travel bare, and `/send` is not
                # also called, or the group hears the words twice.
                if i == 0 and text:
                    payload["caption"] = text
                result = await self._post(
                    "/send-media", payload, conversation_id=where,
                )
                if not result.ok:
                    # Report uncertainty after a partial send because retrying everything would
                    # duplicate confirmed pieces.
                    return SendResult(ok=False, uncertain=True) if i > 0 else result
                if result.platform_message_id:
                    ids.append(result.platform_message_id)
            log.info("sent %d attachment(s) to %s (id=%s)",
                     len(attachments), where, request_id)
            return SendResult(
                ok=True, timestamp=result.timestamp,
                platform_message_id=ids[-1] if ids else None,
                platform_message_ids=tuple(dict.fromkeys(ids)))

        result = await self._post(
            "/send", {"jid": target.conversation_id, "text": text},
            conversation_id=where,
        )
        if result.ok:
            log.info("sent %d chars to %s (id=%s)",
                     len(text), where, request_id)
            if result.platform_message_id:
                return SendResult(
                    ok=True, timestamp=result.timestamp,
                    platform_message_id=result.platform_message_id,
                    platform_message_ids=(result.platform_message_id,))
        return result
