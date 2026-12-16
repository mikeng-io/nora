"""Queue concurrent tags per conversation so a busy room loses no turn within the bound. Build
context at dequeue so each turn sees the preceding reply. Remove drained entries so quiet rooms
retain no state. No staleness rule: dropping a tag someone still waits on is the failure this
prevents. A full queue refuses the newest tag."""

from __future__ import annotations

from collections import deque
from collections.abc import Hashable
from typing import Generic, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class ConversationQueues(Generic[K, V]):
    def __init__(self, *, maxlen: int) -> None:
        if maxlen < 1:
            raise ValueError(f"queue maxlen must be >= 1, got {maxlen}")
        self._maxlen = maxlen
        self._queues: dict[K, deque[V]] = {}

    @property
    def maxlen(self) -> int:
        return self._maxlen

    def depth(self, key: K) -> int:
        """How many tags are already waiting behind `key`'s in-flight turn."""
        q = self._queues.get(key)
        return len(q) if q is not None else 0

    def enqueue(self, key: K, item: V) -> None:
        """Check admission and flood limits before appending because this queue does not decide
        admission."""
        self._queues.setdefault(key, deque()).append(item)

    def dequeue(self, key: K) -> V | None:
        """Pop the FRONT of `key`'s queue (FIFO), or None if empty. The entry is
        deleted once its last waiting tag is removed, so a drained conversation
        retains nothing."""
        q = self._queues.get(key)
        if not q:
            return None
        item = q.popleft()
        if not q:
            del self._queues[key]
        return item

    def __len__(self) -> int:
        """The number of conversations with at least one waiting tag — for
        assertions that nothing is retained after every queue drains."""
        return len(self._queues)
