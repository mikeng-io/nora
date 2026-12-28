"""Convert UTF-16 ranges to string indices and splice right to left to preserve earlier offsets.
Exclude inserted chips from guild name matching so numeric nicknames cannot rewrite an ID. Leave
unresolved names as written. Never drop attachments silently because the audit would claim a
delivery the channel never received."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence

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
from ..refusal import refused
from .mention_resolve import (
    named_member_ids,
    resolve_outbound_mentions,
    splice_composed_mentions,
)
from .snowflake import timestamp_ms

log = logging.getLogger("nora.discord.send")

DEFAULT_API_BASE = "https://discord.com/api/v10"

# Capture chips in odd split positions so later name matching can skip them.
_SPLICED_MENTION_RE = re.compile(r"(<@\d+>)")


def _no_members(_room: str) -> None:
    return None


class DiscordSender:
    def __init__(
        self, token: str, *, base_url: str = DEFAULT_API_BASE, timeout: float = 10.0,
        reader_rows: Callable[[str], Sequence[object] | None] = _no_members,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._reader_rows = reader_rows  # only who may read the room is mentioned in it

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
        if target.conversation_type != "group" and not target.conversation_id.startswith("@me/"):
            log.error("refusing to send to conversation_type=%r: it names no private channel",
                      target.conversation_type)
            return SendResult(ok=False)
        # REST uses only the channel component of the policy's guild and channel key.
        _guild, _, channel_id = target.conversation_id.partition("/")
        if not channel_id:
            # Reject missing separators before constructing an empty-channel URL.
            log.error(
                "refusing to send to conversation_id=%r — discord needs "
                "\"<guild_id>/<channel_id>\" and this names no channel",
                target.conversation_id,
            )
            return SendResult(ok=False)

        # Splice composer ranges first because the directory and live roster already resolved them
        # against the original text.
        resolved_text = text
        allowed_users: list[str] = []
        if mentions:
            resolved_text, composed_users = splice_composed_mentions(resolved_text, mentions)
            allowed_users.extend(composed_users)
        # Resolve remaining names only between chips to avoid redundant roster reads and numeric
        # nicknames corrupting an inserted ID.
        segments = _SPLICED_MENTION_RE.split(resolved_text)
        if any("@" in segment for segment in segments[0::2]):
            named_members = named_member_ids(self._reader_rows(target.conversation_id) or ())
            fallback_users: list[str] = []
            for i in range(0, len(segments), 2):
                segments[i], ids = resolve_outbound_mentions(segments[i], named_members)
                fallback_users.extend(ids)
            resolved_text = "".join(segments)
            allowed_users.extend(fallback_users)
        # Preserve first occurrence order while deduplicating repeated pings to the same recipient.
        allowed_users = list(dict.fromkeys(allowed_users))

        headers = {"Authorization": f"Bot {self._token}"}
        # Always specify allowed mentions because raw content could otherwise notify everyone or
        # roles.
        message: dict[str, object] = {
            "content": resolved_text,
            "allowed_mentions": {"parse": [], "users": list(allowed_users)},
        }
        if quote is not None and quote.platform_message_id:
            # Allow a missing parent so a deletion race cannot discard the reply itself.
            message["message_reference"] = {
                "message_id": quote.platform_message_id,
                "channel_id": target.thread or channel_id,  # only a message of this very room
                "fail_if_not_exists": False,
            }
        return await self._post(
            target, message, headers=headers, attachments=attachments,
            text_len=len(text), channel_id=channel_id, request_id=request_id)

    async def poll(
        self, target: ConversationTarget, message: dict, *, request_id: str = "",
    ) -> tuple[SendResult, dict]:
        """Post a poll body as given; the created message carries the answer ids votes name."""
        _guild, _, channel_id = target.conversation_id.partition("/")
        if target.conversation_type != "group" or not channel_id:
            return SendResult(ok=False), {}
        bodies: list[dict] = []
        result = await self._post(
            target, message, headers={"Authorization": f"Bot {self._token}"}, attachments=(),
            text_len=0, channel_id=channel_id, request_id=request_id, bodies=bodies)
        return result, (bodies[0] if bodies else {})

    async def _post(
        self, target: ConversationTarget, message: dict, *,
        headers: dict, attachments: tuple[OutboundAttachment, ...],
        text_len: int, channel_id: str, request_id: str, bodies: list[dict] | None = None,
    ) -> SendResult:
        """One POST (multipart with attachments) — `send` keeps the refusals."""
        # A thread is a channel to Discord: a reply posts there while the room stays the parent.
        post_channel = target.thread or channel_id
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as session:
                # Attachments are never dropped: a send without them would still count as sent
                # (message row, model, `nora_replies_total{status="sent"}`) though no file arrived.
                if attachments:
                    # Multipart upload: `payload_json` carries the message
                    # fields; `files[0]` carries the attachment bytes. One
                    # request, Discord's documented shape.
                    form = aiohttp.FormData(quote_fields=False)
                    form.add_field("payload_json", json.dumps(message))
                    for i, a in enumerate(attachments):
                        form.add_field(
                            f"files[{i}]",
                            a.content,
                            filename=a.filename,
                            content_type=a.media_type,
                        )
                    resp = await session.post(
                        f"{self._base_url}/channels/{post_channel}/messages",
                        headers=headers,
                        data=form,
                    )
                else:
                    resp = await session.post(
                        f"{self._base_url}/channels/{post_channel}/messages",
                        headers=headers,
                        json=message,
                    )
                async with resp:
                    if resp.status == 429:
                        body = await resp.json()
                        retry_after = body.get("retry_after") if isinstance(body, dict) else None
                        log.error(
                            "send rate-limited: HTTP 429 (channel=%s, id=%s)",
                            post_channel, request_id,
                        )
                        return SendResult(
                            ok=False,
                            retryable=True,
                            retry_after=float(retry_after) if retry_after is not None else None,
                        )
                    if resp.status not in (200, 201):
                        log.error(
                            "send failed: HTTP %s (channel=%s, id=%s)",
                            resp.status, post_channel, request_id,
                        )
                        return SendResult(ok=False, uncertain=not refused(resp.status))
                    body = await resp.json()
        except Exception as exc:  # noqa: BLE001 — a send failure is never fatal
            log.error(
                "send failed: %s (channel=%s, id=%s)", type(exc).__name__, post_channel, request_id
            )
            # It may have reached Discord before its answer was lost, unless nobody was reached.
            return SendResult(
                ok=False, uncertain=not isinstance(exc, aiohttp.ClientConnectorError))
        if bodies is not None and isinstance(body, dict):
            bodies.append(body)
        message_id = body.get("id") if isinstance(body, dict) else None
        log.info("sent %d chars to %s (id=%s)", text_len, target.conversation_id, request_id)
        return SendResult(
            ok=True,
            timestamp=timestamp_ms(int(message_id)) if message_id is not None else None,
            platform_message_id=str(message_id) if message_id is not None else None,
            # One post, one confirmed native id — the list form stays
            # coherent even when there is exactly one ref to report.
            platform_message_ids=(
                (str(message_id),) if message_id is not None else ()),
        )
