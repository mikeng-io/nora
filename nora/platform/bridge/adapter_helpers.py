"""Small forwarding operations shared by the Instagram and WhatsApp adapters."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from ...domain.identity import Identifier
from ...domain.models import NormalizedMessage
from ...domain.ports import PlatformIdentity


async def resolve_cached_identity(
    cached: PlatformIdentity | None,
    *,
    platform: str,
    base_url: str,
    derive: Callable[[str], Awaitable[tuple[str, frozenset[Identifier]]]],
) -> PlatformIdentity:
    """Return the successful identity cache, preserving retry-on-failure."""
    if cached is not None:
        return cached
    primary, identifiers = await derive(base_url)
    return PlatformIdentity(platform=platform, primary=primary, identifiers=identifiers)


async def forward_parsed_event(
    raw_event: dict[str, Any],
    on_message: Callable[[NormalizedMessage], Awaitable[None]],
    parser: Callable[[dict[str, Any]], NormalizedMessage | None],
) -> None:
    message = parser(raw_event)
    if message is not None:
        await on_message(message)
