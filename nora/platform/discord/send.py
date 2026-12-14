"""Discord REST send: `POST /channels/{id}/messages`; log and return, never raise (`SignalSender`).
Composed `mentions` (UTF-16 spans) are spliced in as `<@id>` chips; an `@Name` outside every chip
falls back to the guild's held member list (`member_rows`) and is never guessed. `allowed_mentions`
lists exactly the spliced ids, so a literal `@everyone` stays inert. Attachments go as one
multipart request and are never silently dropped; `styles`/`preview` are unused on Discord.
"""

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
from .mention_resolve import (
    named_member_ids,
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


def _no_members(_guild_id: str) -> None:
    return None


class DiscordSender:
    def __init__(
        self, token: str, *, base_url: str = DEFAULT_API_BASE, timeout: float = 10.0,
        member_rows: Callable[[str], Sequence[object] | None] = _no_members,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._member_rows = member_rows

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
            # A conversation_id with no `/` partitions to an EMPTY channel, and
            # the POST below would address `/channels//messages` — a URL whose
            # own route does not exist, which Discord answers 405. That is a
            # rejection about a malformed request, not about this message, and
            # a caller that read it as one would misreport every send as a
            # guard refusal.
            #
            # Refused HERE, before the request, for the reason the
            # `conversation_type` guard above is: a send that cannot be
            # addressed is a wiring fault, and one named on its own terms is
            # worth more than an HTTP status an operator has to decode. The
            # config schema refuses this at boot too — this is the floor
            # under a target that reaches the adapter from anywhere else.
            log.error(
                "refusing to send to conversation_id=%r — discord needs "
                "\"<guild_id>/<channel_id>\" and this names no channel",
                target.conversation_id,
            )
            return SendResult(ok=False)

        # Two vocabularies, two passes, in a fixed order.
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
        # A spliced `<@id>` chip holds an `@` too, so only the text between chips (even `split`
        # indices) is checked and rewritten: no member lookup for a chip alone, and an all-digit
        # nickname can never match inside an id.
        segments = _SPLICED_MENTION_RE.split(resolved_text)
        if any("@" in segment for segment in segments[0::2]):
            named_members = named_member_ids(self._member_rows(guild_id) or ())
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
        # `allowed_mentions` is set on EVERY send, resolved or not: without it
        # Discord parses @everyone/@here/roles out of raw `content` and pings
        # them for real. Restricting to exactly the ids this module spliced
        # is what makes a literal "@everyone" in a reply inert instead of a
        # mass ping nobody asked for.
        message: dict[str, object] = {
            "content": resolved_text,
            "allowed_mentions": {"parse": [], "users": list(allowed_users)},
        }
        if quote is not None and quote.platform_message_id:
            # `message_reference` is Discord's reply. `fail_if_not_exists`
            # FALSE on purpose: the default is true, which turns a reply whose
            # parent was deleted into a REFUSED send — the whole message lost
            # for a decoration. False sends it unthreaded instead, which is
            # this field's own failure posture (`OutboundQuote`: a reply that
            # lost its thread is still a reply).
            #
            # `platform_message_id` is empty for a Signal-shaped quote, and the
            # guard above is what keeps this key off a payload it cannot fill —
            # an absent key, never a present and empty one, the same rule the
            # Signal adapter states for its own decorations.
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
                # Attachments are never dropped: a send without them would still count as sent
                # (audit row, model, `nora_replies_total{status="sent"}`) though no file arrived.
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
