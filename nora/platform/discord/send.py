"""Discord REST send: `POST /channels/{id}/messages`."""

from __future__ import annotations

import json
import logging
import re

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
from .mention_resolve import (
    fetch_named_members,
    resolve_outbound_mentions,
    splice_composed_mentions,
)
from .snowflake import timestamp_ms

log = logging.getLogger("nora.discord.send")

DEFAULT_API_BASE = "https://discord.com/api/v10"

# A chip `splice_composed_mentions` just wrote. `re.split` with a CAPTURING
# group keeps every chip in the result (at the odd indices) so the name
# fallback below can skip them by construction rather than by a second
# "does this look like a chip" check — see the comment at the call site for
# why a chip must never reach `resolve_outbound_mentions`.
_SPLICED_MENTION_RE = re.compile(r"(<@\d+>)")


class DiscordSender:
    def __init__(
        self, token: str, *, base_url: str = DEFAULT_API_BASE, timeout: float = 10.0
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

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
            log.error(
                "refusing to send to conversation_type=%r (v1 is guild channels only)",
                target.conversation_type,
            )
            return SendResult(ok=False)
        # conversation_id is "<guild_id>/<channel_id>" (policy.example.toml);
        # the REST endpoint below addresses the channel alone. The guild half
        # is only needed below, for the member lookup a '@Name' in the text
        # requires. `target.thread` overrides the POST's channel: a thread is
        # a channel to Discord, and a reply inside one goes to its id while
        # the ROOM (and every policy answer) stays the parent's.
        guild_id, _, channel_id = target.conversation_id.partition("/")
        if not channel_id:
            # Reject an empty channel before the request; otherwise Discord sees
            # `/channels//messages` and a malformed target looks like a send refusal.
            log.error(
                "refusing to send to conversation_id=%r — discord needs "
                "\"<guild_id>/<channel_id>\" and this names no channel",
                target.conversation_id,
            )
            return SendResult(ok=False)

        # Apply composed mentions first, then resolve remaining names from the roster.
        #
        # `mentions` first: these ranges came out of `OutboundComposer`, which
        # already resolved a handle against `identity.toml` AND this room's
        # live roster, so there is nothing left to guess — just a splice at
        # the exact span it measured.
        resolved_text = text
        allowed_users: list[str] = []
        if mentions:
            resolved_text, composed_users = splice_composed_mentions(resolved_text, mentions)
            allowed_users.extend(composed_users)
        # Keep already-spliced `<@id>` chips out of the fallback check and rewrite;
        # only unresolved text between chips reaches `resolve_outbound_mentions`.
        segments = _SPLICED_MENTION_RE.split(resolved_text)
        if any("@" in segment for segment in segments[0::2]):
            named_members = await fetch_named_members(
                self._token, base_url=self._base_url, guild_id=guild_id,
                client_timeout=self._timeout,
            )
            fallback_users: list[str] = []
            for i in range(0, len(segments), 2):
                segments[i], ids = resolve_outbound_mentions(segments[i], named_members)
                fallback_users.extend(ids)
            resolved_text = "".join(segments)
            allowed_users.extend(fallback_users)
        # De-duplicated, order preserved: the composer emits one `Mention` per
        # OCCURRENCE of a handle, so the same recipient can legitimately
        # appear twice ("@Tyler Cortez … @Tyler Cortez") and must not be listed
        # twice in `allowed_mentions.users`.
        allowed_users = list(dict.fromkeys(allowed_users))

        headers = {"Authorization": f"Bot {self._token}"}
        # Restrict `allowed_mentions` to resolved user IDs so raw @everyone and
        # role text cannot trigger an unsolicited ping.
        message: dict[str, object] = {
            "content": resolved_text,
            "allowed_mentions": {"parse": [], "users": list(allowed_users)},
        }
        if quote is not None and quote.platform_message_id:
            # A deleted parent must not refuse the reply; omit the reference when
            # this platform cannot provide a message ID.
            message["message_reference"] = {
                "message_id": quote.platform_message_id,
                "fail_if_not_exists": False,
            }
        return await self._post(
            target, message, headers=headers, attachments=attachments,
            text_len=len(text), channel_id=channel_id, request_id=request_id)

    async def _post(
        self, target: ConversationTarget, message: dict, *,
        headers: dict, attachments: tuple[OutboundAttachment, ...],
        text_len: int, channel_id: str, request_id: str,
    ) -> SendResult:
        """One POST (multipart with attachments) — `send` keeps the refusals."""
        post_channel = target.thread or channel_id
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as session:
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
                        return SendResult(ok=False)
                    body = await resp.json()
        except Exception as exc:  # noqa: BLE001 — a send failure is never fatal
            log.error(
                "send failed: %s (channel=%s, id=%s)", type(exc).__name__, post_channel, request_id
            )
            return SendResult(ok=False)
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
