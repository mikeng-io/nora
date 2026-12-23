"""Threads of its own for one kind of blocking work, so that kind can never take the threads
another needs: the process's default ones look up every host name.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import ParamSpec, Protocol, TypeVar

from nora.domain.asker import asker_is_there

P = ParamSpec("P")
T = TypeVar("T")


class NoThreadFreeError(Exception):
    """Every thread of the pool stayed busy for as long as work may wait for one."""


class RunBlocking(Protocol):
    """Runs a blocking call in a thread, as `asyncio.to_thread` does."""

    async def __call__(
        self, work: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs,
    ) -> T: ...


class BlockingPool:
    """At most `threads` calls at once. One that finds no thread free within `longest_wait`
    seconds is not run and raises `NoThreadFreeError`."""

    def __init__(self, name: str, *, threads: int, longest_wait: float) -> None:
        self._threads = ThreadPoolExecutor(threads, thread_name_prefix=name)
        self._free = asyncio.Semaphore(threads)
        self._longest_wait = longest_wait

    async def run(self, work: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
        """`work`'s result. Work whose asker has left when its turn comes is not started: its
        caller is cancelled. A thread is free only when its work has ended."""
        try:
            async with asyncio.timeout(self._longest_wait):
                await self._free.acquire()
        except TimeoutError:
            raise NoThreadFreeError from None
        if not asker_is_there.get()():
            self._free.release()
            raise asyncio.CancelledError
        loop = asyncio.get_running_loop()

        def _freed(_done: Future[T]) -> None:
            with contextlib.suppress(RuntimeError):  # the loop closed while the work went on
                loop.call_soon_threadsafe(self._free.release)

        try:
            running = self._threads.submit(
                contextvars.copy_context().run, functools.partial(work, *args, **kwargs))
        except RuntimeError:  # the pool was closed
            self._free.release()
            raise
        running.add_done_callback(_freed)
        return await asyncio.wrap_future(running)

    async def aclose(self) -> None:
        """Take no more work. It does not wait for a call that still runs."""
        self._threads.shutdown(wait=False, cancel_futures=True)
