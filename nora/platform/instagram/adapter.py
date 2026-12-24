"""Register a degraded adapter on authentication failure so a checkpoint cannot prevent other
platforms starting. Refuse sends without retries because a human must clear the challenge. Keep the
listener blocked because the supervisor restarts listeners that return. Health reports degraded
with the reason, so a lost session never looks like a quiet room."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from ...domain.latch import DegradeLatch
from ...domain.models import ConversationTarget, NormalizedMessage
from ...domain.ports import (
    AdapterHealth,
    LinkPreview,
    Mention,
    OutboundAttachment,
    OutboundQuote,
    PlatformIdentity,
    ReactionResult,
    SendResult,
    TextStyle,
)
from ...domain.summons import SummonsSink
from ..bridge.adapter_helpers import forward_parsed_event, resolve_cached_identity
from .listener import InstagramListener
from .parser import parse_event
from .react import InstagramReactor
from .self_id import derive_identity, read_username
from .send import InstagramSender
from .summons import SUMMONS_KIND, parse_summons

log = logging.getLogger("nora.instagram.adapter")


class InstagramAdapter(DegradeLatch):
    platform = "instagram"

    def __init__(self, base_url: str, *, summons: SummonsSink | None = None) -> None:
        """Route summons separately so disabled deployments can count and drop their cards."""
        self._base_url = base_url
        self._summons = summons
        self._listener = InstagramListener(base_url)
        self._sender = InstagramSender(base_url)
        self._reactor = InstagramReactor(base_url)
        self._identity: PlatformIdentity | None = None

    # --- the degraded state ------------------------------------------

    @property
    def degraded(self) -> bool:
        """Combine listener liveness with session health because a connected bridge can still be
        unable to act. Both recover without a restart."""
        return bool(self._latch.reason) or self._listener.session_degraded

    @property
    def degraded_reason(self) -> str:
        if self._latch.reason:
            return self._latch.reason
        if self._listener.session_degraded:
            return f"instagram session is {self._listener.session_state!r}"
        return ""

    # --- the port ---------------------------------------------------------

    async def resolve_identity(self) -> PlatformIdentity:
        """Cache only a successful identity because a checkpointed bridge can return cached self
        data with HTTP 200 while rejecting every send."""
        self._identity = await resolve_cached_identity(
            self._identity, platform=self.platform, base_url=self._base_url,
            derive=derive_identity,
        )
        return self._identity

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]]
    ) -> None:
        """Dispatch only normalized messages. While degraded, block without opening SSE because
        returning would cause the supervisor to restart the listener."""
        if self.degraded:
            log.error(
                "instagram listener not started: adapter is degraded (%s). No Instagram "
                "message will be ingested by this process.",
                self.degraded_reason,
            )
            # Park forever. Cancellation still propagates — this is what
            # `BackgroundTasks.cancel_all` uses to shut the task down.
            await asyncio.Event().wait()
            return

        async def _on_event(raw_event: dict) -> None:
            # A summons card goes to the summons occasion and NEVER to room
            # ingest: it is not a room message, and the ordinary message
            # event the bridge sends beside it is the room's copy.
            if isinstance(raw_event, dict) and raw_event.get("kind") == SUMMONS_KIND:
                self._hand_off_summons(raw_event)
                return
            await forward_parsed_event(raw_event, on_message, parse_event)

        await self._listener.listen(_on_event)

    def _hand_off_summons(self, raw_event: dict) -> None:
        if self._summons is None:
            return
        card = parse_summons(raw_event)
        if card is None:
            self._summons.malformed()
            return
        self._summons.offer(card)

    async def send(
        self,
        *,
        target: ConversationTarget,
        text: str,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: OutboundQuote | None = None,
    ) -> SendResult:
        if self.degraded:
            log.error(
                "refusing to send on instagram: adapter is degraded (%s)",
                self.degraded_reason,
            )
            # NOT retryable. A checkpoint is cleared by a human, and a caller
            # that backed off and retried would hammer a challenged account.
            return SendResult(ok=False)
        # `quote` IS honoured here, unlike WhatsApp's, because this bridge's
        # text and media messages both take `reply_to` — see `send.py`.
        return await self._sender.send(
            target, text, mentions=mentions, styles=styles, preview=preview,
            attachments=attachments, quote=quote,
        )

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_author: str,
        to_timestamp: int,
        # The bridge addresses reactions by message ID alone, so Signal author and timestamp fields
        # are unused.
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult:
        if self.degraded:
            # `supported=False`, not `ok=False`: `indicate` counts the two
            # differently, and a degraded adapter has not tried and failed —
            # it cannot try at all, which is the same shape as a wiring gap.
            log.debug("skipping instagram reaction: adapter is degraded")
            return ReactionResult(ok=False, supported=False)
        return await self._reactor.react(
            target=target, emoji=emoji, to_message_id=to_message_id, remove=remove,
        )

    async def own_handle(self) -> str | None:
        """Read the mutable display handle live. Never use it as an identity or mention target."""
        return await read_username(self._base_url)

    async def health(self) -> AdapterHealth:
        last = self._listener.last_event_at
        return AdapterHealth(
            platform=self.platform,
            connected=self._listener.connected,
            last_event_age_seconds=None if last is None else time.monotonic() - last,
            degraded=self.degraded,
            detail=self.degraded_reason,
            signed_out=self._listener.session_state in ("checkpointed", "logged_out"),
        )
