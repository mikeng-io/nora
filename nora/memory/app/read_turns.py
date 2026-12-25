"""How many graph reads one person has under way at once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from nora.memory.domain.retrieval import RetrievalUnavailableError

#: A page asks for about forty at once. Past this many somebody only fills the queue.
MOST_WAITING = 200


class _Turn(asyncio.Semaphore):
    """One person's turns, and how many of their reads hold or wait for one."""

    asked = 0


class ReadTurns:
    """Lets `each` graph reads of one person hold a connection at once; their others wait in
    order, so one page never takes every connection. Nobody waits for another person, and past
    `MOST_WAITING` a read is refused at once."""

    def __init__(self, each: int) -> None:
        if each < 1:
            raise ValueError("a person has at least one turn")
        self._each = each
        #: Only of those with a read under way or waiting: each read keeps its person's.
        self._turns: WeakValueDictionary[str, _Turn] = WeakValueDictionary()

    @asynccontextmanager
    async def of(self, person: str) -> AsyncIterator[None]:
        turn = self._turns.setdefault(person, _Turn(self._each))
        if turn.asked >= MOST_WAITING:
            raise RetrievalUnavailableError("too_many_reads_waiting")
        turn.asked += 1
        try:
            async with turn:
                yield
        finally:
            turn.asked -= 1
