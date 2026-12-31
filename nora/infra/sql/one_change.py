"""One transaction that several stores of one database write in, each by its own methods.

Inside `one_change` every store built over `Joining` reads and writes on that transaction's
connection. It belongs to the task that opened it: another task goes on with connections of its own.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.engine import reading

_open: ContextVar[tuple[asyncio.Task[Any] | None, AsyncEngine, AsyncConnection] | None] = (
    ContextVar("one_change", default=None))


def _held(engine: AsyncEngine) -> AsyncConnection | None:
    """The connection of the change this task has open; never another engine's beside it."""
    found = _open.get()
    if found is None or found[0] is not asyncio.current_task():
        return None
    if found[1] is not engine:
        raise RuntimeError("a store of another engine cannot join the change that is open")
    return found[2]


@asynccontextmanager
async def one_change(engine: AsyncEngine) -> AsyncIterator[None]:
    """All that is written on `engine` inside is committed together, or none of it where the block
    raises. One inside another is undone by itself, and committed with the outer one."""
    if (outer := _held(engine)) is not None:
        async with outer.begin_nested():
            yield
        return
    async with engine.begin() as connection:
        token = _open.set((asyncio.current_task(), engine, connection))
        try:
            yield
        finally:
            _open.reset(token)


class Joining:
    """`engine` as a store uses it: its own connections, or that of the change that is open."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine, self._reads = engine, reading(engine)

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[AsyncConnection]:
        """A transaction, or a part of the open change that can fail without the rest."""
        if (held := _held(self.engine)) is not None:
            async with held.begin_nested():
                yield held
            return
        async with self.engine.begin() as connection:
            yield connection

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[AsyncConnection]:
        """For reads whose statements each stand alone; in an open change they see its writes."""
        if (held := _held(self.engine)) is not None:
            yield held
            return
        async with self._reads.connect() as connection:
            yield connection
