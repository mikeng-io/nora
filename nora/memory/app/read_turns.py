"""How many graph reads one person has under way at once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary


class ReadTurns:
    """Lets `each` graph reads of one person hold a connection at once; their others wait in
    order, so one page never takes every connection. Nobody waits for another person."""

    def __init__(self, each: int) -> None:
        if each < 1:
            raise ValueError("a person has at least one turn")
        self._each = each
        #: Only of those with a read under way or waiting: each read keeps its person's.
        self._turns: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()

    @asynccontextmanager
    async def of(self, person: str) -> AsyncIterator[None]:
        turn = self._turns.setdefault(person, asyncio.Semaphore(self._each))
        async with turn:
            yield
