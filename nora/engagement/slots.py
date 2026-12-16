"""Coordinate the speaking lock and FIFO so queued turns cannot be overtaken during handoff."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from nora.domain.lineage import room_key
from nora.policy import Policy

from .queue import ConversationQueues
from .slot_keys import resolve_slot_room

Key = tuple[str, str]
Factory = Callable[[], Coroutine[Any, Any, None]]


class ConversationSlots:
    def __init__(
        self, *, maxlen: int, spawn: Callable[[Coroutine[Any, Any, None]], Any],
        policy: Policy | None = None,
    ) -> None:
        self._in_flight: set[Key] = set()
        self._queues: ConversationQueues[Key, Factory] = ConversationQueues(maxlen=maxlen)
        self._spawn = spawn
        self._policy = policy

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
        return self.key(key) in self._in_flight

    def acquire(self, key: Key) -> None:
        """Pair acquisition with release_and_dispatch."""
        self._in_flight.add(self.key(key))

    def try_acquire(self, key: Key) -> bool:
        """Acquire iff free. The heartbeat's entry point: it never queues and
        never waits — a tick that cannot get the slot leaves its rows `pending`
        and retries next tick."""
        key = self.key(key)
        if key in self._in_flight:
            return False
        self._in_flight.add(key)
        return True

    def enqueue(self, key: Key, factory: Factory) -> None:
        self._queues.enqueue(self.key(key), factory)

    def release_and_dispatch(self, key: Key) -> None:
        """Release and reacquire synchronously for the next queued turn so a new tag cannot slip
        between them."""
        key = self.key(key)
        self._in_flight.discard(key)
        factory = self._queues.dequeue(key)
        if factory is None:
            return
        self._in_flight.add(key)
        self._spawn(factory())

    def __len__(self) -> int:
        """Conversations with at least one waiting turn — for the
        nothing-is-retained assertions."""
        return len(self._queues)
