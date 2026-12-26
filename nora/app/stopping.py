"""Running a process of Nora's until a stop signal, then through its shutdown."""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Sequence
from typing import Protocol

log = logging.getLogger("nora.__main__")

#: The signals that stop the process gracefully. `docker stop` (and so a compose
#: recreate) sends SIGTERM; a terminal's Ctrl-C sends SIGINT.
STOP_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT)


class _Serving(Protocol):
    async def run(self) -> None: ...

    async def shutdown(self) -> None: ...


async def until_stopped(
    running: Awaitable[None], *, signals: Sequence[signal.Signals] = STOP_SIGNALS,
) -> None:
    """Cancel `running` on the first stop signal and wait until it has unwound. As process 1 of a
    container nothing else ends it. Restore default handlers so a second signal can force exit."""
    loop = asyncio.get_running_loop()
    serving = asyncio.ensure_future(running)
    stopping: list[signal.Signals] = []

    def _stop(received: signal.Signals) -> None:
        stopping.append(received)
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
        if not stopping:
            raise
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)


async def run_until_stopped(
    app: _Serving, *, signals: Sequence[signal.Signals] = STOP_SIGNALS,
) -> None:
    """On the first stop signal, cancel new work and unwind through shutdown."""
    try:
        await until_stopped(app.run(), signals=signals)
    finally:
        await app.shutdown()
