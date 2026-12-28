"""Running a process of Nora's until a stop signal, then through its shutdown."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from collections.abc import Awaitable, Sequence
from typing import Protocol

from nora.domain.usage import note_stop, observe_stop

log = logging.getLogger("nora.__main__")

#: The signals that stop the process gracefully. `docker stop` (and so a compose
#: recreate) sends SIGTERM; a terminal's Ctrl-C sends SIGINT.
STOP_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT)


class _Serving(Protocol):
    async def run(self) -> None: ...

    async def shutdown(self) -> None: ...


async def until_stopped(
    running: Awaitable[None], *, signals: Sequence[signal.Signals] = STOP_SIGNALS,
) -> bool:
    """Cancel `running` on the first stop signal and wait until it has unwound: True then. As
    process 1 of a container nothing else ends it. Restore default handlers so a second signal can
    force exit."""
    loop = asyncio.get_running_loop()
    stopped = False
    stop = asyncio.Event()
    with observe_stop(stop):
        serving = asyncio.ensure_future(running)

    def _stop(received: signal.Signals) -> None:
        nonlocal stopped
        stopped = True
        stop.set()
        log.warning("received %s: stopping (a second signal ends the process at once)",
                    received.name)
        for sig in signals:
            loop.remove_signal_handler(sig)
        serving.cancel()

    for sig in signals:
        loop.add_signal_handler(sig, _stop, sig)
    try:
        await serving
    except asyncio.CancelledError:
        if not stopped:
            raise
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)
    return stopped


async def run_until_stopped(
    app: _Serving, *, signals: Sequence[signal.Signals] = STOP_SIGNALS,
) -> bool:
    """On the first stop signal, cancel new work and unwind through shutdown. True where a signal
    stopped it, False where it ended by itself."""
    try:
        return await until_stopped(app.run(), signals=signals)
    finally:
        await app.shutdown()


async def serve_until(over: asyncio.Event, serving: Awaitable[object]) -> None:
    """Until `serving` ends, or `over` is set; whichever is left is cancelled and unwound."""
    tasks = (asyncio.ensure_future(serving), asyncio.ensure_future(over.wait()))
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[0].done():
            tasks[0].result()
        else:
            note_stop()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def begin_again() -> None:
    """Replace this process with the command it was started by, once it has shut down. It keeps
    its number, so nothing that watches it sees it end."""
    log.warning("starting again to take up what was set")
    logging.shutdown()
    os.execv(sys.executable, sys.orig_argv)  # noqa: S606 — its own command line
