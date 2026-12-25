"""Match signal-cli 0.14.7 JSON-RPC keys exactly because an unrecognized mention key can silently
deliver plain text. Use singular mention and textStyle with UTF-16 offsets and lengths, and plural
attachments. Report transport errors through the send result. The preview keys are not covered by
the live probe, so a rejected decorated call is retried once without decoration."""

from __future__ import annotations

import base64
import logging
import os
from collections.abc import Awaitable, Callable, Mapping, Set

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
from ...domain.utf16 import utf16_len
from ..refusal import refused

log = logging.getLogger("nora.signal.send")


def _mention_params(mentions: tuple[Mention, ...]) -> list[str]:
    """Drop malformed ranges before they can cause rejection of the whole message."""
    out = []
    for m in mentions:
        if m.start < 0 or m.length <= 0 or not m.recipient or ":" in m.recipient[:1]:
            log.error("dropping a malformed mention range (start=%s, length=%s)",
                      m.start, m.length)
            continue
        out.append(f"{m.start}:{m.length}:{m.recipient}")
    return out


def _text_style_params(styles: tuple[TextStyle, ...], text: str) -> list[str]:
    """Validate syntax and bounds because invalid styles can reject the entire send."""
    limit = utf16_len(text)
    out = []
    for style in styles:
        if style.start < 0 or style.length <= 0 or style.start + style.length > limit:
            log.error(
                "dropping a malformed text style (start=%s, length=%s, limit=%s)",
                style.start, style.length, limit,
            )
            continue
        out.append(f"{style.start}:{style.length}:{style.style.value}")
    return out


def _preview_params(preview: LinkPreview) -> dict[str, str]:
    """Include the required preview title even when empty and omit blank optional fields."""
    params = {"previewUrl": preview.url, "previewTitle": preview.title}
    if preview.description:
        params["previewDescription"] = preview.description
    if preview.image_data_uri:
        params["previewImage"] = preview.image_data_uri
    return params


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse delta seconds only because signal-cli leaves HTTP-date retries undocumented."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _sent_timestamp(body: object) -> int | None:
    """Keep daemon time for references. None must not turn delivery into a failure."""
    if not isinstance(body, dict):
        return None
    result = body.get("result")
    if not isinstance(result, dict):
        return None
    value = result.get("timestamp")
    # `bool` is an `int` in Python and `True` would silently become 1.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def __getattr__(name: str):
    # Check pytest state live because the current-test variable is absent during collection and an
    # import-time flag would depend on import order.
    if name == "_PYTEST_GUARD":
        return "PYTEST_CURRENT_TEST" in os.environ
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Keep decoration keys aligned with construction so the plain retry removes them all.
_DECORATION_KEYS = ("mention", "textStyle", "previewUrl", "previewTitle",
                    "previewDescription", "previewImage")
#: signal-cli's codes for a fault of the network and for one it did not expect.
_FAULT_CODES = (-3, -32603)


def _had_begun(error: object) -> bool:
    """Whether signal-cli failed at the sending itself, which may have reached somebody."""
    if not isinstance(error, Mapping):
        return False
    said = str(error.get("message") or "")
    # A picture it cannot read has the same code, and is found before anything is sent.
    return "AttachmentInvalidException" not in said and (
        error.get("code") in _FAULT_CODES or said.startswith("Failed to send message"))


# Allow 60 s for attachment sends because base64 transfer and upload can exceed the 10 s text
# deadline.
ATTACHMENT_TIMEOUT_SECONDS = 60.0


class SignalSender:
    def __init__(
        self, base_url: str, *, timeout: float = 10.0,
        dm_recipients: Set[str] | None = frozenset(),
        dm_gate: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        # An empty recipient set denies all DMs. None disables this check on the policy-free bridge
        # because the app already checks recipients and the bridge would refuse everyone.
        # `dm_gate`, when present, is consulted first; its outage fails the send, never allows it.
        self._dm_recipients = dm_recipients
        self._dm_gate = dm_gate
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        # Keep the shorter text timeout because waiting a full upload budget would stall the turn on
        # a wedged text send.
        self._attachment_timeout = aiohttp.ClientTimeout(
            total=max(timeout, ATTACHMENT_TIMEOUT_SECONDS),
        )

    async def _rpc(
        self, payload: Mapping[str, object], client_timeout: aiohttp.ClientTimeout | None,
    ) -> tuple[int, str | None, object]:
        """Return status and retry information, reading the body only on HTTP success."""
        async with (
            aiohttp.ClientSession(timeout=client_timeout) as session,
            session.post(f"{self._base_url}/api/v1/rpc", json=payload) as resp,
        ):
            if resp.status != 200:
                return resp.status, resp.headers.get("Retry-After"), None
            return resp.status, None, await resp.json()

    async def _dm_refusal(self, address: str) -> str | None:
        """The refusal log line for a denied DM, `None` when admitted."""
        try:
            if self._dm_gate is not None and not await self._dm_gate(address):
                return "refusing a direct message to an address the identity backend does not know"
        except Exception as error:  # noqa: BLE001 — raising would read as a send in doubt
            return f"recipient check failed; not sent: error={type(error).__name__}"
        if (self._dm_gate is None and self._dm_recipients is not None
                and address not in self._dm_recipients):
            return "refusing a direct message to an address not in identity.toml"
        return None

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
        # Check directory membership before any direct send and omit recipient IDs from refusal
        # logs.
        where = target.conversation_id
        if target.conversation_type == "dm":
            where = "dm"
            refusal = await self._dm_refusal(target.conversation_id)
            if refusal is not None:
                log.error(refusal)
                return SendResult(ok=False)
            params: dict[str, object] = {
                "recipient": [target.conversation_id], "message": text,
            }
        elif target.conversation_type == "group":
            params = {"groupId": target.conversation_id, "message": text}
        else:
            log.error("refusing to send to conversation_type=%r", target.conversation_type)
            return SendResult(ok=False)
        # Omit unused decoration fields to preserve the undecorated request shape.
        if ranges := _mention_params(mentions):
            params["mention"] = ranges
        if spans := _text_style_params(styles, text):
            params["textStyle"] = spans
        if preview is not None:
            params.update(_preview_params(preview))
        if quote is not None:
            # Require quote timestamp and author together because the daemon rejects an incomplete
            # quote.
            params["quoteTimestamp"] = quote.ts
            params["quoteAuthor"] = quote.author_id
        if attachments:
            params["attachments"] = [
                f"data:{a.media_type};filename={a.filename};base64,"
                f"{base64.b64encode(a.content).decode('ascii')}"
                for a in attachments
            ]
        payload = {
            "jsonrpc": "2.0",
            "method": "send",
            "params": params,
            "id": request_id or "nora",
        }
        # Select timeout from actual attachments because an undecorated retry still carries the
        # bytes.
        timeout = self._attachment_timeout if attachments else self._timeout
        try:
            status, retry_after_header, body = await self._rpc(payload, timeout)
            if status == 429:
                retry_after = _retry_after_seconds(retry_after_header)
                log.error("send rate-limited: HTTP 429 (conversation=%s, id=%s)",
                          where, request_id)
                return SendResult(ok=False, retryable=True, retry_after=retry_after)
            if status != 200:
                log.error("send failed: HTTP %s (conversation=%s, id=%s)",
                          status, where, request_id)
                return SendResult(ok=False, uncertain=not refused(status))
        except TimeoutError:
            # A timeout ends the wait without establishing whether delivery occurred.
            log.error(
                "send timed out after %ss — the message may STILL have arrived; "
                "this is not evidence it did not (conversation=%s, id=%s, "
                "attachments=%d)",
                (timeout.total if timeout else None),
                where, request_id, len(attachments),
            )
            return SendResult(ok=False, uncertain=True)
        except Exception as exc:               # noqa: BLE001 — a send failure is never fatal
            log.error("send failed: %s (conversation=%s, id=%s)",
                      type(exc).__name__, where, request_id)
            return SendResult(
                ok=False, uncertain=not isinstance(exc, aiohttp.ClientConnectorError))
        if isinstance(body, dict) and body.get("error"):
            # Retry a rejected decorated call once without decoration because invalid preview data
            # can reject the whole message. Never repeat a plain rejection.
            decorated = any(k in params for k in _DECORATION_KEYS)
            log.error(
                "send rejected by signal-cli (conversation=%s, id=%s, decorated=%s)",
                where, request_id, decorated,
            )
            if _had_begun(body["error"]):
                return SendResult(ok=False, uncertain=True)
            if not decorated:
                return SendResult(ok=False)
            log.warning(
                "retrying the send UNDECORATED (conversation=%s, id=%s) — the "
                "reply matters, the card does not", where, request_id,
            )
            return await self.send(target, text, attachments=attachments, request_id=request_id)
        # Log counts only because recipient identifiers would persist in the log.
        log.info("sent %d chars to %s (id=%s, mentions=%d, styles=%d, preview=%s)",
                 len(text), where, request_id,
                 len(mentions), len(styles), preview is not None)
        return SendResult(ok=True, timestamp=_sent_timestamp(body))
