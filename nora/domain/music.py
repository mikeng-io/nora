"""Persist guild queues separately from player state so a restarted process can rejoin and
resume playback.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from nora.domain.reminders import ensure_utc

__all__ = [
    "AUTOPLAY_PERSON_ID", "MusicQueueStore", "MusicSession", "MusicSessionStore",
    "QueuedTrack", "ensure_utc",
]

# Reserve a synthetic requester for autoplay so notifications can distinguish it from a person's
# request.
AUTOPLAY_PERSON_ID = "nora-autoplay"


@dataclass(frozen=True, slots=True)
class QueuedTrack:
    id: UUID
    guild_id: str
    position: int
    source: str
    url: str
    title: str
    added_by_person_id: str
    added_at: datetime


@runtime_checkable
class MusicQueueStore(Protocol):
    async def enqueue(
        self,
        *,
        guild_id: str,
        source: str,
        url: str,
        title: str,
        added_by_person_id: str,
        added_at: datetime,
    ) -> QueuedTrack:
        """Append at the next unique position, starting at zero. Concurrent READ COMMITTED
        requests can see the same maximum, so the store must resolve collisions.
        """
        ...

    async def pop_next(self, guild_id: str) -> QueuedTrack | None:
        """Atomically remove the head before returning it so a skip racing track completion
        cannot replay it. None means empty.
        """
        ...

    async def queue_for(self, guild_id: str) -> Sequence[QueuedTrack]:
        """`guild_id`'s queue, `position` ascending. Never includes whatever
        `MusicPlayer` currently holds as now-playing — that state is not in
        this store at all."""
        ...

    async def clear(self, guild_id: str) -> int:
        """Deletes every row for `guild_id` (`/music stop`). Returns how
        many rows were removed."""
        ...

    async def move_to_front(self, guild_id: str, *, position: int) -> QueuedTrack | None:
        """Move a one-based position to the front or return None if out of range. Reassign all
        positions atomically so concurrent callers never see a partial reorder or duplicate
        positions.
        """
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class MusicSession:
    """All now_playing fields become None together when idle because the voice session can
    outlive its track. Keep the original notification channel as a fallback when policy names no
    music channel.
    """

    guild_id: str
    voice_channel_id: str
    notify_channel_id: str
    now_playing_source: str | None
    now_playing_locator: str | None
    now_playing_title: str | None
    paused: bool
    volume: float
    updated_at: datetime
    # Update all three seed fields together when playback starts. Three None values mean no
    # track started, so resume cannot seed autoplay.
    last_played_source: str | None = None
    last_played_locator: str | None = None
    last_played_title: str | None = None


@runtime_checkable
class MusicSessionStore(Protocol):
    async def upsert(self, session: MusicSession) -> None:
        """Replaces `session.guild_id`'s row wholesale, or creates it if
        none exists yet."""
        ...

    async def get(self, guild_id: str) -> MusicSession | None: ...

    async def all(self) -> Sequence[MusicSession]:
        """Every persisted session -- the boot-time resume scan's input."""
        ...

    async def delete(self, guild_id: str) -> None:
        """A no-op, not an error, if `guild_id` has no row (`MusicPlayer.
        stop()` calls this unconditionally on the way out)."""
        ...

    async def aclose(self) -> None: ...


# Re-exported, not re-implemented (as `nora.domain.gatherings` does): a naive
# `added_at` names no instant for the same reason it names none for a
# reminder, and two copies of that check would have to be kept in sync.
