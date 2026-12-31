"""One speaking slot per room, held in the shared store so every process sees it, with this
process's FIFO of direct turns behind it. Each acquisition is its own holder: it renews while its
work runs, and its work is cancelled when the hold is lost or cannot be confirmed."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from time import monotonic
from typing import Any, TypeVar
from uuid import uuid4

from nora.domain.lineage import room_key
from nora.domain.room_hold import CURRENT_HOLD, HoldLost, RoomHolds
from nora.policy import Policy

from .queue import ConversationQueues
from .slot_keys import resolve_slot_room

log = logging.getLogger("nora.engagement.slots")

Key = tuple[str, str]
Factory = Callable[[], Coroutine[Any, Any, None]]
T = TypeVar("T")

#: Seconds between a direct turn's attempts to take a room a peer holds.
WAIT_SECONDS = 0.5
#: How often a hold is renewed within its lease: three missed renewals still leave a live holder
#: its room.
_RENEWALS = 4


class RoomHold:
    """One acquisition of a room. With no store it is this process's alone and never expires."""

    def __init__(self, room: str, holds: RoomHolds | None) -> None:
        self.room, self.holder = room, uuid4().hex
        self._holds = holds
        self._valid_until = 0.0
        self._task: asyncio.Task[Any] | None = None
        self.ended = self.lost = self.spoke = False
        self.gives_way = False  # what runs under it ends when a turn that is owed wants the room

    async def take(self, replaces: str | None) -> bool:
        if self._holds is None:
            return True
        issued = monotonic()
        if not await self._holds.take(self.room, self.holder, replaces=replaces):
            return False
        self._valid_until = issued + self._holds.seconds
        return True

    def alive(self) -> bool:
        live = self._holds is None or monotonic() < self._valid_until
        return live and not (self.ended or self.lost)

    async def _renew(self) -> bool | None:
        """True renewed, False lost, None unknown."""
        if self._holds is None or not self.alive():
            return self.alive()
        issued = monotonic()
        try:
            ok = await self._holds.renew(self.room, self.holder)
        except Exception as exc:  # noqa: BLE001 — an unreadable hold is unknown, never held
            log.warning("room hold renewal failed (%s)", type(exc).__name__)
            return None
        if ok:
            self._valid_until = issued + self._holds.seconds
        return ok

    async def confirm(self) -> bool:
        if await self._renew():
            return True
        self.lose()
        return False

    async def release(self) -> None:
        """End this hold and delete its row; a row that cannot be deleted expires."""
        self.ended = True
        if self._holds is None:
            return
        try:
            await asyncio.shield(self._holds.release(self.room, self.holder))
        except Exception as exc:  # noqa: BLE001 — the row expires on its own
            log.warning("hold release failed (%s); it expires", type(exc).__name__)

    def lose(self) -> None:
        """End the work under this hold: it may no longer speak or renew."""
        self.lost = True
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def _keep(self) -> None:
        """Renew the hold for as long as its work runs."""
        if self._holds is None:
            return
        while not self.ended:
            await asyncio.sleep(self._holds.seconds / _RENEWALS)
            if await self._renew() is False or not self.alive():
                if not self.ended:
                    self.lose()
                return

    async def run(self, work: Awaitable[T]) -> T:
        """Run `work` in its own task under this hold. Work that finishes returns its own result,
        even past a lost hold; `HoldLost` when losing the hold cancelled it."""
        async def bound() -> T:
            CURRENT_HOLD.set(self)
            return await work

        outer = CURRENT_HOLD.get()
        task: asyncio.Task[T] = asyncio.ensure_future(bound())
        self._task = task
        keeper = asyncio.ensure_future(self._keep())
        try:
            result = await task
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if self.lost and (caller is None or caller.cancelling() == 0):
                raise HoldLost from None  # no room id: a traceback is logged
            raise
        finally:
            if outer is not None and self.spoke:
                outer.spoke = True  # a relay's words were heard: its caller must not repeat them
            keeper.cancel()
            await asyncio.gather(keeper, return_exceptions=True)
        return result


class ConversationSlots:
    def __init__(
        self, *, maxlen: int, spawn: Callable[[Coroutine[Any, Any, None]], Any],
        policy: Policy | None = None, holds: RoomHolds | None = None,
    ) -> None:
        # A room here is reserved (None) or held (its hold); a handed-off room keeps its last
        # holder's row until the next turn replaces it.
        self._in_flight: dict[Key, RoomHold | None] = {}
        self._handoff: dict[Key, str] = {}
        self._queues: ConversationQueues[Key, Factory] = ConversationQueues(maxlen=maxlen)
        self._spawn = spawn
        self._policy = policy
        self._holds = holds

    def key(self, key: Key) -> Key:
        if self._policy is None:
            return key
        candidate = resolve_slot_room(self._policy.rooms(), room_key(*key))
        return key if candidate is None else (candidate.platform, candidate.primary_id)

    @property
    def maxlen(self) -> int:
        return self._queues.maxlen

    def depth(self, key: Key) -> int:
        return self._queues.depth(self.key(key))

    def held(self, key: Key) -> bool:
        """Whether this process holds or has reserved the room: a direct turn queues behind it."""
        return self.key(key) in self._in_flight

    async def taken(self, key: Key) -> bool:
        """Whether this process has the room or any process holds it now. Raises when the store
        cannot be read."""
        key = self.key(key)
        if key in self._in_flight or self._holds is None:
            return key in self._in_flight
        return await self._holds.held(room_key(*key))

    def acquire(self, key: Key) -> None:
        """Reserve the room for a direct turn, which then waits to `take` it."""
        self._in_flight.setdefault(self.key(key), None)

    async def _take(self, key: Key) -> RoomHold | None:
        hold = RoomHold(room_key(*key), self._holds)
        try:
            if self._policy is not None:
                await self._policy.refresh()  # the room may be gone, or of another unit, by now
            taken = await hold.take(self._handoff.get(key))
        except Exception as exc:  # noqa: BLE001 — an unreadable slot is busy, never free
            log.warning("room hold take failed (%s)", type(exc).__name__)
            return None
        if not taken:
            return None
        self._in_flight[key] = hold
        self._handoff.pop(key, None)
        return hold

    async def take(self, key: Key, *, within: float) -> RoomHold | None:
        """Wait up to `within` seconds for the room this process reserved; None frees it here."""
        key = self.key(key)
        deadline = monotonic() + within
        try:
            while True:
                hold = await self._take(key)
                if hold is not None or monotonic() >= deadline:
                    break
                await asyncio.sleep(min(WAIT_SECONDS, max(0.0, deadline - monotonic())))
        except BaseException:
            self._free(key)
            raise
        if hold is None:
            await self.release_and_dispatch(key)
        return hold

    async def try_acquire(self, key: Key) -> RoomHold | None:
        """Hold the room iff no process holds it; never queues and never waits."""
        key = self.key(key)
        if key in self._in_flight:
            return None
        self._in_flight[key] = None
        try:
            hold = await self._take(key)
        except BaseException:
            self._free(key)
            raise
        if hold is None:
            await self.release_and_dispatch(key)
        return hold

    def make_way(self, key: Key) -> None:
        """End what holds the room here, where it gives way and has said nothing."""
        hold = self._in_flight.get(self.key(key))
        if hold is not None and hold.gives_way and not hold.spoke:
            hold.lose()

    def enqueue(self, key: Key, factory: Factory) -> None:
        self._queues.enqueue(self.key(key), factory)

    def _free(self, key: Key) -> str | None:
        """Free the room here, handing it on at once; the holder whose row is left to delete."""
        entry = self._in_flight.pop(key, None)
        holder = self._handoff.pop(key, None)
        if entry is not None:
            entry.ended = True
            holder = entry.holder
        factory = self._queues.dequeue(key)
        if factory is None:
            return holder
        self._in_flight[key] = None
        if holder is not None and self._holds is not None:
            self._handoff[key] = holder
        self._spawn(factory())
        return None

    async def release_and_dispatch(self, key: Key) -> None:
        key = self.key(key)
        holder = self._free(key)
        if holder is None or self._holds is None:
            return
        try:
            await asyncio.shield(self._holds.release(room_key(*key), holder))
        except Exception as exc:  # noqa: BLE001 — the row expires on its own
            log.warning("room hold release failed (%s); it expires", type(exc).__name__)

    def __len__(self) -> int:
        """Conversations with at least one waiting turn — for the
        nothing-is-retained assertions."""
        return len(self._queues)
