"""How much of what a running Nora holds her public door may use at once: her database pool and
her Ory HTTP session are a conversation's first, so each call the door makes into them holds one
of a few permits while it runs, and one that waits too long holds nothing and is unavailable."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from enum import Enum
from typing import Any, TypeVar, cast

from aiohttp import web

from nora.web.v1.responses import unavailable_auth

T = TypeVar("T")

#: Calls into her at once, each holding one of her connections at a time; a block of her bindings'
#: `mutation` holds one more, and she runs one at a time. So the door holds at most 3 + 1 +
#: `MESSAGE_WRITES` = 5 of her 15 database connections, a third, and 3 of her Ory connections.
PERMITS = 3
#: Portal messages the door writes at once through her record store, apart from the permits:
#: one waits on her room's lock as long as a turn there writes.
MESSAGE_WRITES = 1
#: File reads the door runs in her media store at once, on a share of their own: each holds one
#: of her default thread pool's threads, and her S3 client, until its read has ended.
FILE_READS = 2
#: What a part hands out that is a value, not a way into her.
_PLAIN = (str, bytes, int, float, bool, type(None), Enum, tuple, list, dict, set, frozenset)


class Unavailable(Exception):  # noqa: N818 — the door answers it as unavailable
    """No permit came within the wait: what she holds is busy, and nothing of hers was taken."""


class Share:
    """`permits` slots of what she holds; a call waits `wait_seconds` at most for one."""

    def __init__(self, *, permits: int, wait_seconds: float) -> None:
        self._slots = asyncio.Semaphore(permits)
        self._wait = wait_seconds
        #: The tasks holding a permit: a call such a task makes inside a gated call runs on it,
        #: so none waits for a second while holding one; a task it starts asks for its own.
        self._holders: set[asyncio.Task[Any] | None] = set()

    @contextlib.asynccontextmanager
    async def held(self) -> AsyncIterator[None]:
        task = asyncio.current_task()
        if task in self._holders:
            yield
            return
        await self._acquire()
        self._holders.add(task)
        try:
            yield
        finally:
            self._holders.discard(task)
            self._slots.release()

    async def _acquire(self) -> None:
        try:
            async with asyncio.timeout(self._wait):
                await self._slots.acquire()
        except TimeoutError:
            raise Unavailable from None

    def gated(self, inner: T) -> T:
        """`inner`, one of her parts, whose every call into her holds a permit while it runs;
        a part it hands out, such as `ManagedServices.access`, is gated the same way."""
        return cast(T, _Gated(inner, self))

    def until_ended(self, inner: T) -> T:
        """`inner`, whose coroutines are all the door reaches: each runs in a task of its own
        holding a permit until that task ends, so a caller cancelled while a thread still
        reads stops waiting, and the permit is freed only when the read is over."""
        return cast(T, _UntilEnded(inner, self))

    async def run_until_ended(self, call: Awaitable[Any]) -> Any:
        try:
            await self._acquire()
        except BaseException:
            _close(call)
            raise
        task = asyncio.ensure_future(call)
        task.add_done_callback(self._ended)
        return await asyncio.shield(task)

    def _ended(self, task: asyncio.Future[Any]) -> None:
        self._slots.release()
        if not task.cancelled():
            task.exception()  # its caller may be gone: the failure is not left unretrieved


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


class _UntilEnded:
    """One of her parts reached only through coroutines that each hold a permit to the end."""

    def __init__(self, inner: Any, share: Share) -> None:
        self._inner, self._share = inner, share

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._inner, name)
        if not inspect.iscoroutinefunction(found):
            raise AttributeError(f"{name} is not reached through the door")
        share = self._share

        @functools.wraps(found)
        async def _held(*args: Any, **kwargs: Any) -> Any:
            return await share.run_until_ended(found(*args, **kwargs))

        return _held


def _close(call: Awaitable[Any]) -> None:
    if inspect.iscoroutine(call):
        call.close()  # never begun, so never awaited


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
