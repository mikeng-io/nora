"""Nora's own surface, where the portal and the command line speak with her
(docs/design/web/chat.md «One conversation»). Nora owns both ends, so nothing is sent: her
reply is recorded in the person's portal room by the deliverer, and this surface only says who
she is there and what it cannot carry. Reactions (the working indicator too), edits, media,
mentions and one-time codes are not offered: each answers as where a platform lacks it."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from nora.domain.actions import ActionOwner
from nora.domain.identity import PlatformIdentity
from nora.domain.lineage import PORTAL
from nora.domain.ports import AdapterHealth, ReactionResult, SendResult

#: Nora's fixed sender on her own surface: no account stands between.
NORA_ON_PORTAL = "nora"


@dataclass(frozen=True)
class PortalSurface:
    """Bound to the durable turn that answers, so her line's handle names that turn."""

    platform: str = PORTAL
    action_owner: ActionOwner | None = None

    def bind_owner(self, owner: ActionOwner) -> PortalSurface:
        return replace(self, action_owner=owner)

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform=PORTAL, primary=NORA_ON_PORTAL)

    async def send(self, **_: Any) -> SendResult:
        return SendResult(ok=False)  # her line is recorded, never sent

    async def react(self, **_: Any) -> ReactionResult:
        return ReactionResult(ok=False, supported=False)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(platform=PORTAL, connected=True)
