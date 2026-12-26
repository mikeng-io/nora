"""The rooms of the servers that are allowed as a whole, as their bridge lists them to the
publisher."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Mapping

from nora.platform.bridge.calls import BridgeCalls, server_listing

__all__ = ["ASK_SECONDS", "BridgeChannelDirectory"]

log = logging.getLogger("nora.bridge.projection")

#: Bounded well under POLL_SECONDS so a hung bridge cannot stall a reload tick.
ASK_SECONDS = 2.0
# Expire old snapshots so stale directory data cannot appear current.
_DIRECTORY_TTL_SECONDS = 30.0


class BridgeChannelDirectory:
    """A local monotonic stamp proves read time only, so refresh within the TTL. Drop failed guild
    reads and return None for stale snapshots to deny access without inventing a roster."""

    def __init__(
        self, *, calls: BridgeCalls | None = None,
        ttl_seconds: float = _DIRECTORY_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.calls = calls
        self._ttl, self._clock = ttl_seconds, clock
        self._fetched_at = self._asked_at = 0.0
        self._channels: dict[str, dict[str, str]] = {}
        self._threads: dict[str, str] = {}
        self._needed: set[str] = set()
        self._failed: set[str] = set()
        self._told: set[str] = set()

    def _live(self) -> bool:
        return self._fetched_at > 0 and self._clock() - self._fetched_at < self._ttl

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        if not self._live():
            return None                      # stale == unavailable, deny
        return self._channels.get(guild_id)  # absent == unread/denied guild

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        """Not known here: a category only words a room's label, and no label is published."""
        return None

    def listing_age(self, *, guild_id: str) -> float:
        return self._clock() - self._asked_at

    def parent_channel(self, *, channel_id: str) -> str | None:
        if not self._live():
            return None
        return self._threads.get(channel_id)

    @property
    def needed(self) -> set[str]:
        return set(self._needed)

    @property
    def unread(self) -> set[str]:
        """The needed servers the bridge has told nothing of since this process began. What it told
        once, the policy keeps through an outage."""
        return self._needed - self._told

    @property
    def stale(self) -> bool:
        """Health truth: a needed guild whose last read failed, a snapshot
        past TTL, or a guild never enumerated at all."""
        if not self._needed:
            return False
        return (
            bool(self._failed & self._needed)
            or not self._live()
            or bool(self._needed - set(self._channels))
        )

    async def refresh(self, guild_ids: Iterable[str]) -> None:
        """One read per needed guild → one swapped snapshot. Runs on the
        publisher tick cadence (~3s), far inside the TTL."""
        self._needed = {str(g) for g in guild_ids}
        if not self._needed or self.calls is None:
            self._failed = set(self._needed) if self.calls is None else set()
            return
        asked = self._clock()
        channels: dict[str, dict[str, str]] = {}
        threads: dict[str, str] = {}
        failed: set[str] = set()
        for guild_id in self._needed:
            try:
                async with asyncio.timeout(ASK_SECONDS):
                    told = await self.calls.all_of("rooms", within=guild_id)
            except TimeoutError:
                told = None
            if told is not None:
                self._told.add(guild_id)
            if told is None or not told.found:
                failed.add(guild_id)
                log.warning("channel directory read failed for a guild")
                continue
            listing = server_listing(told.items)
            channels[guild_id] = listing.channels
            threads.update(listing.threads)
        self._channels, self._threads, self._failed = channels, threads, failed
        self._asked_at, self._fetched_at = asked, self._clock()
