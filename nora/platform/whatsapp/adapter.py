"""Adapt WhatsApp bridge operations to the shared platform contract."""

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
from ..bridge.adapter_helpers import forward_parsed_event, resolve_cached_identity
from .listener import WhatsAppListener
from .parser import parse_event
from .react import WhatsAppReactor
from .self_id import derive_identity
from .send import WhatsAppSender


class WhatsAppAdapter(DegradeLatch):
    platform = "whatsapp"

    def __init__(self, base_url: str, *, dm_recipients: Set[str] = frozenset(),
                 dm_gate: Callable[[str], Awaitable[bool]] | None = None) -> None:
        """`dm_recipients` is every direct address in `identity.toml`; the
        sender refuses a 1:1 message to any other JID."""
        self._base_url = base_url
        self._listener = WhatsAppListener(base_url)
        self._sender = WhatsAppSender(base_url, dm_recipients=dm_recipients, dm_gate=dm_gate)
        self._reactor = WhatsAppReactor(base_url)
        self._identity: PlatformIdentity | None = None

    async def resolve_identity(self) -> PlatformIdentity:
        """Memoize the first successful identity so health polling sees a stable answer. Failures
        raise and retry: the bridge answers 503 until paired, and a half-paired answer would stick."""
        self._identity = await resolve_cached_identity(
            self._identity, platform=self.platform, base_url=self._base_url,
            derive=derive_identity,
        )
        return self._identity

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]]
    ) -> None:
        """Normalize bridge events before dispatching accepted messages."""

        async def _on_event(raw_event: dict) -> None:
            await forward_parsed_event(raw_event, on_message, parse_event)

        await self._listener.listen(_on_event)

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
        # Accept quote to satisfy PlatformAdapter, then omit it because the bridge has no reply
        # shape.
        return await self._sender.send(
            target, text, mentions=mentions, styles=styles, preview=preview,
            attachments=attachments,
        )

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_author: str,
        to_timestamp: int,
        # Address reactions by stanza ID because the bridge does not use Signal author and timestamp
        # pairs.
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult:
        return await self._reactor.react(
            target=target, emoji=emoji, to_message_id=to_message_id, remove=remove,
        )

    async def health(self) -> AdapterHealth:
        last = self._listener.last_event_at
        return AdapterHealth(
            platform=self.platform,
            connected=self._listener.connected,
            last_event_age_seconds=None if last is None else time.monotonic() - last,
        )
