"""How much of what a running Nora holds her public door may use at once: her database pool and
her Ory HTTP session are a conversation's first, so the door gets a few permits and waits for one
holding nothing of hers, then answers unavailable."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar, cast

from aiohttp import web
from aiohttp.typedefs import Middleware

from nora.web.v1.responses import unavailable_auth

T = TypeVar("T")

#: Calls into what she holds the door makes at once; each holds at most one of her database or
#: HTTP connections at a time, except an operation's read-back, which asks two owners at once.
PERMITS = 2
#: Portal messages the door writes at once through her record store.
MESSAGE_WRITES = 1


class Unavailable(Exception):  # noqa: N818 — the door answers it as unavailable
    """No permit came within the wait: what she holds is busy, and nothing of hers was taken."""


class Share:
    """`permits` slots of what she holds; a call waits `wait_seconds` at most for one."""

    def __init__(self, *, permits: int, wait_seconds: float) -> None:
        self._slots = asyncio.Semaphore(permits)
        self._wait = wait_seconds

    @contextlib.asynccontextmanager
    async def held(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(self._wait):
                await self._slots.acquire()
        except TimeoutError:
            raise Unavailable from None
        try:
            yield
        finally:
            self._slots.release()

    def gated(self, inner: T) -> T:
        """`inner` with each of its coroutine methods holding a permit while it runs."""
        return cast(T, _Gated(inner, self))

    def middleware(self, skip: frozenset[str]) -> Middleware:
        """Each request's handler holds a permit, except on `skip`'s paths, whose calls into
        what she holds are gated one by one; one that gets none in time is unavailable."""

        @web.middleware
        async def _gate(
            request: web.Request,
            handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        ) -> web.StreamResponse:
            if request.path in skip:
                return await handler(request)
            try:
                async with self.held():
                    return await handler(request)
            except Unavailable:
                return unavailable_auth(no_store=True)

        return _gate


class _Gated:
    """A part of hers whose coroutine methods each hold a permit of `share` while they run."""

    def __init__(self, inner: Any, share: Share) -> None:
        self._inner, self._share = inner, share

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._inner, name)
        if not inspect.iscoroutinefunction(found):
            return found

        @functools.wraps(found)
        async def _held(*args: Any, **kwargs: Any) -> Any:
            async with self._share.held():
                return await found(*args, **kwargs)

        return _held


class BoundedLines:
    """Portal lines whose writes run `MESSAGE_WRITES` at a time; a write that waits past
    `wait_seconds` is never begun, and the message is unavailable with nothing recorded."""

    def __init__(self, lines: Any, *, wait_seconds: float) -> None:
        self._lines = lines
        self._writes = Share(permits=MESSAGE_WRITES, wait_seconds=wait_seconds)

    async def find(self, *args: Any, **kwargs: Any) -> Any:
        return await self._lines.find(*args, **kwargs)

    async def record(self, *args: Any, **kwargs: Any) -> int:
        async with self._writes.held():
            row_id: int = await self._lines.record(*args, **kwargs)
            return row_id
