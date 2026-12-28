"""Where somebody can write to Nora in private, from what each running bridge says of her account
now: never from the settings, which may name another."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger("nora.app.own_reach")

#: How often a wait is looked for, and how long one bridge may take to answer.
_LOOK_SECONDS, _ANSWER_SECONDS = 1.0, 3.0


async def reached_at(registry: Any) -> dict[str, str | None]:
    """By platform, her number or public name there. None where that cannot be told now; one on
    which she has no account is left out."""
    names = [name for name, adapter in registry.adapters.items()
             if hasattr(adapter, "answering") and registry.states.get(name) in ("live", "degraded")]
    return dict(zip(names, await asyncio.gather(*(
        _address(registry, name) for name in names)), strict=True))


async def _address(registry: Any, name: str) -> str | None:
    if not registry.is_live(name):
        return None
    try:
        async with asyncio.timeout(_ANSWER_SECONDS):
            told: str | None = await registry.adapters[name].own_address()
            return told
    except Exception as exc:  # noqa: BLE001 — unknown; its text may quote the account
        log.warning("%s: her own address is not told (%s)", name, type(exc).__name__)
        return None


async def say_where(deps: Any) -> None:
    """Answer the waits for a first account that were not answered yet."""
    first = None if deps.link_holder is None else deps.link_holder.first
    if first is not None:
        await first.say_where(lambda: reached_at(deps.registry))


async def say_where_forever(
    deps: Any, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    failing = False
    while True:
        try:
            await say_where(deps)
            failing = False
        except Exception as exc:  # noqa: BLE001 — the next look tries again
            if not failing:
                log.error("waits for a first account are unread (%s)", type(exc).__name__)
            failing = True
        await sleep(_LOOK_SECONDS)
