"""SignalAdapter — the one PlatformAdapter implementation."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Set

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
from .listener import SignalListener
from .parser import parse_event
from .react import SignalReactor
from .self_id import MetricsSink, derive_identifiers
from .send import SignalSender


class SignalAdapter(DegradeLatch):
    platform = "signal"

    def __init__(
        self, base_url: str, account: str, *, metrics: MetricsSink,
        dm_recipients: Set[str] = frozenset(),
        on_consent: Callable[[dict], Awaitable[bool]] | None = None,
        dm_gate: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        """Require metrics to expose degraded enrichment. Offer consent events before parsing
        because the room parser drops private decisions. Consume refusals and unavailable decisions
        too so a consent attempt cannot fall through to a room."""
        self._base_url = base_url
        self._account = account
        self._metrics = metrics
        self._listener = SignalListener(base_url)
        self._sender = SignalSender(base_url, dm_recipients=dm_recipients, dm_gate=dm_gate)
        self._reactor = SignalReactor(base_url)
        self._on_consent = on_consent
        self._identity: PlatformIdentity | None = None

    async def resolve_identity(self) -> PlatformIdentity:
        """Cache the first answer, degraded or not: /health polls this, and a retry per call would
        put a daemon round trip back on that path. Degradation is counted once, at startup."""
        if self._identity is None:
            identifiers = await derive_identifiers(
                self._base_url, self._account, metrics=self._metrics,
                platform=self.platform,
            )
            self._identity = PlatformIdentity(
                platform=self.platform, primary=self._account,
                identifiers=identifiers,
            )
        return self._identity

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]]
    ) -> None:
        """Parse Signal events inside the adapter before dispatching normalized messages."""

        await self._listener.listen(
            lambda event: self._handle_event(event, on_message))

    async def _handle_event(
        self,
        raw_event: dict,
        on_message: Callable[[NormalizedMessage], Awaitable[None]],
    ) -> None:
        """Private link consent first, then ordinary parse-and-drop room traffic."""
        if self._on_consent is not None and await self._on_consent(raw_event):
            return
        message = parse_event(raw_event, self._account)
        if message is not None:
            await on_message(message)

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
        # Signal addresses reactions by author and timestamp and needs no platform message ID.
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult:
        return await self._reactor.react(
            target, emoji, to_author=to_author, to_timestamp=to_timestamp, remove=remove,
        )

    async def health(self) -> AdapterHealth:
        last = self._listener.last_event_at
        return AdapterHealth(
            platform=self.platform,
            connected=self._listener.connected,
            last_event_age_seconds=None if last is None else time.monotonic() - last,
        )
