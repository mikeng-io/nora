"""How much of what a running Nora holds her public door may use at once: her database pool and
her Ory HTTP session are a conversation's first, so each call the door makes into them holds one
of a few permits while it runs, and one that waits too long holds nothing and is unavailable."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from enum import Enum
from typing import Any, TypeVar, cast

from aiohttp import web

from nora.web.v1.responses import unavailable_auth

T = TypeVar("T")

#: Calls into what she holds the door runs at once. Each holds at most one of her database or Ory
#: connections at a time, as none of her parts runs two of its own at once, but a block of her
#: bindings' `mutation`: it holds its lock's connection and one more, and her store runs one such
#: block at a time. So the door holds at most 3 + 1 + `MESSAGE_WRITES` = 5 of her database
#: connections, a third of her pool's 15, and 3 of her Ory connections.
PERMITS = 3
#: Portal messages the door writes at once through her record store, apart from the permits:
#: one waits on her room's lock as long as a turn there writes.
MESSAGE_WRITES = 1
#: What a part hands out that is a value, not a way into her.
_PLAIN = (str, bytes, int, float, bool, type(None), Enum, tuple, list, dict, set, frozenset)
#: The share whose permit this task holds: a call made inside a gated call runs on that permit,
#: so none ever waits for a second one while holding the first.
_HELD: contextvars.ContextVar[Share | None] = contextvars.ContextVar(
    "nora_door_share_held", default=None)


class Unavailable(Exception):  # noqa: N818 — the door answers it as unavailable
    """No permit came within the wait: what she holds is busy, and nothing of hers was taken."""


class Share:
    """`permits` slots of what she holds; a call waits `wait_seconds` at most for one."""

    def __init__(self, *, permits: int, wait_seconds: float) -> None:
        self._slots = asyncio.Semaphore(permits)
        self._wait = wait_seconds

    @contextlib.asynccontextmanager
    async def held(self) -> AsyncIterator[None]:
        if _HELD.get() is self:
            yield
            return
        try:
            async with asyncio.timeout(self._wait):
                await self._slots.acquire()
        except TimeoutError:
            raise Unavailable from None
        token = _HELD.set(self)
        try:
            yield
        finally:
            _HELD.reset(token)
            self._slots.release()

    def gated(self, inner: T) -> T:
        """`inner`, one of her parts, whose every call into her holds a permit while it runs;
        a part it hands out, such as `ManagedServices.access`, is gated the same way."""
        return cast(T, _Gated(inner, self))


@web.middleware
async def answer_unavailable(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """A request one of whose calls got no permit in time is unavailable."""
    try:
        return await handler(request)
    except Unavailable:
        return unavailable_auth(no_store=True)


class _Gated:
    """One of her parts as the door sees it: a coroutine holds a permit while it runs; a value is
    as it is; anything else it hands out is gated in turn."""

    def __init__(self, inner: Any, share: Share) -> None:
        self._inner, self._share = inner, share

    def __getattr__(self, name: str) -> Any:
        return _gate(getattr(self._inner, name), self._share)


def _gate(found: Any, share: Share) -> Any:
    if isinstance(found, _PLAIN):
        return found
    if inspect.iscoroutinefunction(found):

        @functools.wraps(found)
        async def _held(*args: Any, **kwargs: Any) -> Any:
            async with share.held():
                return await found(*args, **kwargs)

        return _held
    if callable(found):

        @functools.wraps(found)
        def _handed(*args: Any, **kwargs: Any) -> Any:
            given = found(*args, **kwargs)
            if inspect.isawaitable(given):
                return _awaited(given, share)
            if isinstance(given, contextlib.AbstractAsyncContextManager):
                return _entered(given, share)
            return _gate(given, share)

        return _handed
    return _Gated(found, share)


async def _awaited(given: Awaitable[Any], share: Share) -> Any:
    async with share.held():
        return await given


@contextlib.asynccontextmanager
async def _entered(given: contextlib.AbstractAsyncContextManager[Any], share: Share) -> Any:
    # The calls made inside the block run on the block's permit.
    async with share.held(), given as value:
        yield value


class BoundedLines:
    """Portal lines over her record store: a read holds a permit of `share`; a write runs
    `MESSAGE_WRITES` at a time and one that waits past `wait_seconds` is never begun, so the
    message is unavailable with nothing recorded."""

    def __init__(self, lines: Any, *, share: Share, wait_seconds: float) -> None:
        self._lines, self._share = lines, share
        self._writes = Share(permits=MESSAGE_WRITES, wait_seconds=wait_seconds)

    async def find(self, *args: Any, **kwargs: Any) -> Any:
        async with self._share.held():
            return await self._lines.find(*args, **kwargs)

    async def record(self, *args: Any, **kwargs: Any) -> int:
        async with self._writes.held():
            row_id: int = await self._lines.record(*args, **kwargs)
            return row_id
