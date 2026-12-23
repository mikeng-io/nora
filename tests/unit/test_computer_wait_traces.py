"""A turn that waits for the computer asks every quarter second; its trace holds the wait's end."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from opentelemetry.instrumentation.utils import is_instrumentation_enabled

from nora.app.computer_queue import ComputerAdmission
from nora.testing import FakeComputerTaskStore, FakeStreamRedis

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SCOPE = "ab" * 32


async def test_waiting_for_the_computer_records_no_poll() -> None:
    class Watched(FakeComputerTaskStore):
        recorded: list[bool]

        async def get(self, task_id):
            self.recorded.append(is_instrumentation_enabled())
            return await super().get(task_id)

    store = Watched()
    store.recorded = []
    now = [NOW]

    def ticking() -> datetime:
        now[0] += timedelta(seconds=1)
        return now[0]

    admission = ComputerAdmission(
        tasks=store, redis=FakeStreamRedis(), clock=ticking, poll_seconds=0.001)
    await admission.submit(scope=SCOPE, kind="native", payload={}, origin={})
    held = await admission.submit(scope=SCOPE, kind="native", payload={}, origin={},
                                  wait_seconds=0.05)
    polls, last = store.recorded[:-1], store.recorded[-1]
    assert polls and not any(polls) and last  # the read after the wait is told
    store.recorded.clear()
    await admission.wait_for_grant(held.task.id, until=now[0] + timedelta(seconds=9))
    assert store.recorded[:-1] and not any(store.recorded[:-1]) and store.recorded[-1]
