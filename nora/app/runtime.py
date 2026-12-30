"""Background task ownership and daemon maintenance loops."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .. import tag as tag_module
from ..obs.metrics import Metrics
from ..obs.tracing import poll_span

log = logging.getLogger("nora.app.runtime")


class BackgroundTasks:
    """Hold strong task references because asyncio keeps only weak references to background work.
    With `loops=False` nothing here outlives what asked for it, so `drain` ends."""

    def __init__(self, *, loops: bool = True) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._loops = loops

    def loop(self, coro: Coroutine[Any, Any, None]) -> None:
        """Spawn work that runs until it is stopped, unless this process runs no loops."""
        if self._loops:
            self.spawn(coro)
        else:
            coro.close()

    def spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("background task failed: %s", task.exception())

    def __len__(self) -> int:
        return len(self._tasks)

    async def drain(self) -> None:
        """Wait until every task has ended, those they spawn included."""
        while self._tasks:
            await asyncio.wait(tuple(self._tasks))

    async def cancel_all(self) -> None:
        """Cancel and drain tasks. Discard directly because completion callbacks can race
        cleanup."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
            self._tasks.discard(task)


async def event_loop_lag_loop(
    metrics: Metrics, *, interval_seconds: float = 0.25,
) -> None:
    """Sample how late the main asyncio loop wakes past its scheduled tick."""
    loop = asyncio.get_running_loop()
    while True:
        expected = loop.time() + interval_seconds
        await asyncio.sleep(interval_seconds)
        lag = max(0.0, loop.time() - expected)
        metrics.observe("nora_event_loop_lag_seconds", lag)


class _PrunableStore(Protocol):
    """Keep retention separate from the domain record interface."""

    async def prune_all(self) -> int: ...


async def prune_loop(store: _PrunableStore, metrics: Metrics, *, interval_seconds: float) -> None:
    """The retention sweep: sleep, prune, log a non-zero count,
    and on failure log + count `nora_errors_total{stage=prune}` and keep looping
    — a failing sweep must never take the loop, or the process, down with it.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            with poll_span("prune", **{"nora.store": type(store).__name__}):
                deleted = await store.prune_all()
            if deleted:
                log.info("pruned %d rows past the retention window", deleted)
        except Exception:
            log.exception("prune sweep failed")
            metrics.inc("nora_errors_total", stage="prune")


class _EmbedsGraphSearch(Protocol):
    async def run_once(self) -> int: ...


async def graph_embed_loop(
    worker: _EmbedsGraphSearch, metrics: Metrics, *, interval_seconds: float,
) -> None:
    """Refresh the Cognitive Graph's search vectors once per tick."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            with poll_span("graph.embed"):
                embedded = await worker.run_once()
            if embedded:
                log.info("graph search embedding tried %d rows", embedded)
        except Exception:
            log.exception("graph search embedding failed")
            metrics.inc("nora_errors_total", stage="memory_embed")


class _SweepsComputerSessions(Protocol):
    """The one method `computer_sweep_loop` needs
    (`nora.app.computer_sweeper.ComputerSessionSweeper`)."""

    async def sweep_once(self) -> int: ...


async def computer_sweep_loop(
    sweeper: _SweepsComputerSessions, metrics: Metrics, *, interval_seconds: float,
) -> None:
    """Sleep before sweeping idle sessions and continue after sweep failures."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            expired = await sweeper.sweep_once()
            if expired:
                log.info("expired %d computer sessions", expired)
        except Exception:
            log.exception("computer session sweep failed")
            metrics.inc("nora_errors_total", stage="computer_sweep")


class _TicksComputerQueue(Protocol):
    """The one method `computer_queue_loop` needs
    (`nora.app.computer_queue.ComputerQueueRunner`)."""

    async def tick(self) -> int: ...


async def computer_queue_loop(
    runner: _TicksComputerQueue, metrics: Metrics, *, tick_seconds: float = 1.0,
) -> None:
    """Continue FIFO grants and stale grant recovery after individual tick failures."""
    wait = getattr(runner, "wait", None)
    while True:
        try:
            await runner.tick()
        except Exception:
            log.exception("computer queue tick failed")
            metrics.inc("nora_errors_total", stage="computer_queue")
        if wait is not None:
            await wait(tick_seconds)
        else:
            await asyncio.sleep(tick_seconds)


class _SweepsBrowserTabs(Protocol):
    """The one method `computer_browser_sweep_loop` needs
    (`nora.infra.computer.manager.ScopeBrowserManager.sweep`)."""

    async def sweep(self, *, now: Any = None) -> int: ...


async def computer_browser_sweep_loop(
    manager: _SweepsBrowserTabs, metrics: Metrics, *, interval_seconds: float,
) -> None:
    """Expire idle task-owned tabs and stop idle browsers
    (`ScopeBrowserManager.sweep`), `computer_sweep_loop`'s discipline.
    Started only while `[computer.scoped] enabled`."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            expired = await manager.sweep()
            if expired:
                log.info("expired %d computer browser tabs", expired)
        except Exception:
            log.exception("computer browser sweep failed")
            metrics.inc("nora_errors_total", stage="computer_browser_sweep")


class ComputerLifecycle:
    """Start queue and tab maintenance once and coordinate scoped shutdown."""

    def __init__(self, *, runner: Any = None, manager: Any = None,
                 metrics: Metrics, sweep_seconds: float,
                 tick_seconds: float = 1.0, sessions: Any = None,
                 session_seconds: float = 300.0) -> None:
        self._runner = runner
        self._manager = manager
        self._metrics = metrics
        self._sweep_seconds = sweep_seconds
        self._tick_seconds = tick_seconds
        self._sessions = sessions
        self._session_seconds = session_seconds
        self._spawned = False
        self._closed = False
        self._loops: list[asyncio.Task[None]] = []
        self._close_lock = asyncio.Lock()

    def start(self, background: BackgroundTasks) -> None:
        """Spawn the two maintenance loops, once. A `start` on a closed
        lifecycle spawns nothing — a reopened app composes a new one."""
        if self._spawned or self._closed:
            return
        self._spawned = True
        if self._sessions is not None:
            self._loops.append(background.spawn(computer_sweep_loop(
                self._sessions, self._metrics, interval_seconds=self._session_seconds)))
        if self._runner is not None:
            self._loops.append(background.spawn(computer_queue_loop(
                self._runner, self._metrics, tick_seconds=self._tick_seconds)))
        if self._manager is not None:
            self._loops.append(background.spawn(computer_browser_sweep_loop(
                self._manager, self._metrics,
                interval_seconds=self._sweep_seconds)))

    async def close(self, *, settle_seconds: float = 3.0) -> None:
        """Close only after executors drain; timeout leaves dependencies owned."""
        async with self._close_lock:
            if self._closed:
                return
            if self._runner is not None:
                self._runner.stop_admission()
            for task in self._loops:
                task.cancel()
            await asyncio.gather(*self._loops, return_exceptions=True)
            if self._runner is not None:
                await self._runner.stop(drain_seconds=settle_seconds)
            if self._manager is not None:
                await self._manager.aclose()
            if self._runner is not None:
                await self._runner.close()
            self._closed = True


class _ProbesComputerd(Protocol):
    """The one method `computer_probe_loop` needs
    (`nora.infra.computer.probe.ComputerdProbe`)."""

    async def probe_once(self) -> bool: ...


async def computer_probe_loop(
    probe: _ProbesComputerd, metrics: Metrics, *, interval_seconds: float,
) -> None:
    """Probe immediately because the series has no initial value, then use the configured
    interval."""
    while True:
        try:
            await probe.probe_once()
        except Exception:
            log.exception("computer probe failed")
            metrics.inc("nora_errors_total", stage="computer_probe")
        await asyncio.sleep(interval_seconds)


async def debounce_sweep_loop(
    debounce: tag_module.Debounce,
    metrics: Metrics,
    *,
    interval_seconds: float,
    ttl_seconds: float,
) -> None:
    """Expire idle debounce keys to bound growth across conversations."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            dropped = debounce.sweep(ttl_seconds)
            if dropped:
                log.info("debounce sweep dropped %d stale entries", dropped)
        except Exception:
            log.exception("debounce sweep failed")
            metrics.inc("nora_errors_total", stage="debounce_sweep")


@dataclass(frozen=True)
class SupervisedAdapter:
    """Pair each platform with a restartable listener factory independent of adapter type."""

    platform: str
    listen: Callable[[], Awaitable[None]]


async def supervise_adapter(
    adapter: SupervisedAdapter,
    metrics: Metrics,
    *,
    base_delay_seconds: float = 1.0,
    max_delay_seconds: float = 60.0,
) -> None:
    """Restart failed listeners independently with capped backoff so one failure cannot stop other
    platforms."""
    delay = base_delay_seconds
    while True:
        try:
            await adapter.listen()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("adapter %s listen() failed; restarting", adapter.platform)
            metrics.inc("nora_adapter_restarts_total", platform=adapter.platform)
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay_seconds)


def start_adapters(
    background: BackgroundTasks,
    adapters: Sequence[SupervisedAdapter],
    metrics: Metrics,
) -> list[asyncio.Task[None]]:
    """Spawns one supervised task per adapter, tracked by `background` like
    every other fire-and-forget coroutine — the strong-reference requirement
    applies here too."""
    return [background.spawn(supervise_adapter(a, metrics)) for a in adapters]
