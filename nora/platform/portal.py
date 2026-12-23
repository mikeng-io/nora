"""Nora's own surface, where the portal and the command line speak with her
(docs/design/web/chat.md «One conversation»). Nora owns both ends, so nothing is sent: her
reply is recorded in the person's portal room by the deliverer, and this surface only says who
she is there and what it cannot carry. A file she sends is put into custody, where the line names
it. Reactions (the working indicator too), edits, mentions and one-time codes are not offered:
each answers as where a platform lacks it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from nora.domain.actions import ActionOwner
from nora.domain.identity import PlatformIdentity
from nora.domain.lineage import PORTAL
from nora.domain.media import MediaBlob
from nora.domain.ports import AdapterHealth, OutboundAttachment, ReactionResult, SendResult

#: Nora's fixed sender on her own surface: no account stands between.
NORA_ON_PORTAL = "nora"


@dataclass(frozen=True)
class PortalSurface:
    """Bound to the durable turn that answers, so her line's handle names that turn, and numbers
    it after the lines that turn already wrote: its gate leaves that number in `next_line`."""

    platform: str = PORTAL
    action_owner: ActionOwner | None = None
    first_line: int = 0
    next_line: dict[str, int] = field(default_factory=dict, compare=False, repr=False)
    #: Puts files into custody; None where nothing is kept, and then no file is sent.
    hold_files: Callable[[Sequence[OutboundAttachment]], Awaitable[tuple[MediaBlob, ...]]] | None \
        = field(default=None, compare=False, repr=False)

    def bind_owner(self, owner: ActionOwner) -> PortalSurface:
        return replace(self, action_owner=owner, first_line=self.next_line.pop(owner.id, 0))

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform=PORTAL, primary=NORA_ON_PORTAL)

    async def hold(self, files: Sequence[OutboundAttachment]) -> tuple[MediaBlob, ...]:
        """The files as they are held; raises when they cannot be."""
        if self.hold_files is None:
            raise LookupError("no store keeps files here")
        return await self.hold_files(files)

    async def send(self, **_: Any) -> SendResult:
        return SendResult(ok=False)  # her line is recorded, never sent

    async def react(self, **_: Any) -> ReactionResult:
        return ReactionResult(ok=False, supported=False)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(platform=PORTAL, connected=True)
