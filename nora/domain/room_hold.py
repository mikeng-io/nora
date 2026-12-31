"""The hold on a room's one speaking slot: the store every process shares, and the hold a speaking
pass runs under, which the outbound path confirms before each message leaves."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Protocol


class HoldLost(Exception):  # noqa: N818
    """The hold ended under its work, so a peer may hold the room now."""


class RoomHolds(Protocol):
    """One row per held room: its holder and an expiry compared on the store's own clock."""

    #: Seconds a hold lasts unrenewed.
    seconds: float

    async def take(self, room: str, holder: str, *, replaces: str | None = None) -> bool: ...

    async def renew(self, room: str, holder: str) -> bool: ...

    async def release(self, room: str, holder: str) -> None: ...

    async def held(self, room: str) -> bool: ...


class HeldRoom(Protocol):
    room: str
    lost: bool
    #: A message reached the wire under this hold, so it may have been heard.
    spoke: bool
    #: Asked before each message, where the work may speak only while it is so; None asks nothing.
    still: Callable[[], Awaitable[bool]] | None

    def lose(self) -> None:
        """End the work under this hold: it may no longer speak or renew."""
        ...

    async def confirm(self) -> bool:
        """Renew the hold before a message leaves; False ends the work under it."""
        ...

    def alive(self) -> bool:
        """Whether the last confirmed lease still runs, by this process's monotonic clock."""
        ...


#: The hold the current task's work runs under; a hold binds it in the task it runs that work in.
CURRENT_HOLD: ContextVar[HeldRoom | None] = ContextVar("room_hold", default=None)
