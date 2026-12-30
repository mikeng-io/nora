"""Atomic submitter admission and runner wake-up tests for PostgreSQL computer tasks."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from nora.app.computer_queue import ComputerAdmission, ComputerQueueRunner
from nora.domain.computer_tasks import ComputerTask
from nora.infra.computer.manager import ScopeBrowserManager
from nora.testing import FakeBrowserTabStore, FakeComputerTaskStore

NOW = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
SCOPE = "a1b2c3d4e5f6a7b8"


def _clock():
    return lambda: NOW


async def test_runner_cannot_steal_idle_submit_or_cancel_idle_maintenance(monkeypatch) -> None:
    store = FakeComputerTaskStore()
    runner_ran: list[str] = []

    async def runner_exec(row: ComputerTask) -> dict:
        runner_ran.append(str(row.id))
        return {"status": "ok"}

    runner = ComputerQueueRunner(
        tasks=store, clock=_clock(), watch_seconds=0.01,
        dispatch={"native": runner_exec},
        reconcile=lambda _scope: asyncio.sleep(0, "quiet"))
    admission = ComputerAdmission(
        tasks=store, clock=_clock(),
        reconcile=lambda _scope: asyncio.sleep(0, "quiet"),
        on_change=runner.nudge)

    original = store.enqueue_and_try_claim

    async def tick_around(*args, **kwargs):
        result = await original(*args, **kwargs)
        await runner.tick()
        return result

    monkeypatch.setattr(store, "enqueue_and_try_claim", tick_around)
    native = await admission.submit(scope=SCOPE, kind="native", payload={}, origin={})
    assert native.granted and native.task.status == "running"
    assert runner_ran == []
    await admission.finish(native.task.id, status="done", result={})

    manager = ScopeBrowserManager(
        runtime=None, tabs=FakeBrowserTabStore(), tasks=store, segments=admission,
        token="t",  # noqa: S106 - test token
        clock=_clock(), idle_after=timedelta(minutes=10))
    claimed = await manager._claim_maintenance(SCOPE)
    assert claimed is not None and claimed.status == "running"
    await admission.finish(claimed.id, status="done", result={})


async def test_runner_wait_wakes_immediately_on_enqueue_and_finish() -> None:
    store = FakeComputerTaskStore()
    runner = ComputerQueueRunner(
        tasks=store, clock=_clock(),
        reconcile=lambda _scope: asyncio.sleep(0, "quiet"))
    admission = ComputerAdmission(
        tasks=store, clock=_clock(),
        reconcile=lambda _scope: asyncio.sleep(0, "quiet"),
        on_change=runner.nudge)
    await runner.tick()
    blocker = await admission.submit(scope=SCOPE, kind="native", payload={}, origin={})
    assert blocker.granted
    waiter = asyncio.create_task(runner.wait(5.0))
    await asyncio.sleep(0)
    queued = await admission.submit(scope=SCOPE, kind="native", payload={}, origin={})
    assert not queued.granted
    await asyncio.wait_for(waiter, timeout=0.5)
    await runner.tick()
    waiter2 = asyncio.create_task(runner.wait(5.0))
    await asyncio.sleep(0)
    await admission.finish(blocker.task.id, status="done", result={})
    await asyncio.wait_for(waiter2, timeout=0.5)
