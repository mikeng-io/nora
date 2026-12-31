"""The bridge runtime outlives its database (nora-work#96): real Postgres refuses connections
and lets them in again, and nothing is restarted."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.app import bridge_outage, source_health, turn_access
from nora.app.bridge_queue import _LANES, BridgeRuntime
from nora.app.runtime import BackgroundTasks
from nora.app.source_health import AdapterHealthRecorder, record_messages_forever
from nora.infra.sql.bridge_store import WORK_UNFINISHED
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK, SOURCE_HEALTH
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.metrics import Metrics
from nora.platform.bridge.inspection import QueueInspector
from nora.testing import ScriptedTurn
from tests.infra.test_recorded_health_door import HEALTH
from tests.infra.test_recorded_health_door import door as door
from tests.integration.test_bridge_queue import (
    ACCOUNT,
    PLATFORM,
    _envelope,
    _register_event,
    _runner,
)
from tests.integration.test_bridge_queue import bridge as bridge

pytestmark = [pytest.mark.integration]

DEFERRED = "nora_bridge_deferred_work_entries"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_outage, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(turn_access, "_PAUSES", (0.05,) * len(turn_access._PAUSES))


async def _until(met: Callable[[], Awaitable[bool]], what: str) -> None:
    for _ in range(120):
        if await met():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never: {what}")


class Database:
    """The test's database, refused and let in again from the server's own `postgres`."""

    def __init__(self, url: str) -> None:
        self._name = make_url(url).database
        self._admin = create_sql_engine(
            make_url(url).set(database="postgres").render_as_string(hide_password=False)
        ).execution_options(isolation_level="AUTOCOMMIT")

    async def refuse(self) -> None:
        async with self._admin.connect() as conn:
            await conn.exec_driver_sql(f'ALTER DATABASE "{self._name}" ALLOW_CONNECTIONS false')
            await conn.execute(sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :name"),
                {"name": self._name})

    async def admit(self) -> None:
        async with self._admin.connect() as conn:
            await conn.exec_driver_sql(f'ALTER DATABASE "{self._name}" ALLOW_CONNECTIONS true')

    async def aclose(self) -> None:
        await self.admit()
        await self._admin.dispose()


@pytest.fixture
async def database(clean_pg_url: str) -> AsyncIterator[Database]:
    made = Database(clean_pg_url)
    yield made
    await made.aclose()


@asynccontextmanager
async def _running(
    bridge: Any, harness: Any, *, extra_accounts: dict[str, str] | None = None,
) -> AsyncIterator[Any]:
    store = bridge
    metrics = Metrics()
    runtime = BridgeRuntime(
        store=store,
        runner=_runner(store, harness),
        accounts={PLATFORM: ACCOUNT, **(extra_accounts or {})},
        inspector=QueueInspector(engine=store._engine, metrics=metrics))
    background = BackgroundTasks()
    background.spawn(runtime.run())
    background.spawn(runtime.inspect_forever(interval_seconds=0.05))
    try:
        yield runtime, metrics, background
    finally:
        runtime.stop()
        await background.cancel_all()


async def _finished(store: Any, event_id: str) -> bool:
    """Asked outside the store's pool, which may still hold connections the outage ended."""
    engine = create_sql_engine(store._engine.url.render_as_string(hide_password=False))
    try:
        async with engine.connect() as conn:
            states = (await conn.scalars(sa.select(BRIDGE_WORK.c.state).where(
                BRIDGE_WORK.c.event_id == event_id))).all()
    finally:
        await engine.dispose()
    return bool(states) and not set(states) & set(WORK_UNFINISHED)


async def _held(store: Any) -> tuple[int, int]:
    """The one piece of work that is under way, and which try of it."""
    async with store._engine.connect() as conn:
        work = (await conn.execute(sa.select(BRIDGE_WORK.c.id, BRIDGE_WORK.c.generation).where(
            BRIDGE_WORK.c.state == "running"))).one()
    return work.id, work.generation


async def _lapse(store: Any, held: tuple[int, int]) -> None:
    """The lease of that try has run out. No later try loses the one it works under."""
    engine = create_sql_engine(store._engine.url.render_as_string(hide_password=False))
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == held[0], BRIDGE_WORK.c.generation == held[1],
                BRIDGE_WORK.c.state == "running",
            ).values(leased_until=sa.func.now() - sa.text("interval '1 second'")))
    finally:
        await engine.dispose()


async def _tried_again(store: Any, held: tuple[int, int]) -> bool:
    async with store._engine.connect() as conn:
        return bool(await conn.scalar(sa.select(BRIDGE_WORK.c.generation).where(
            BRIDGE_WORK.c.id == held[0])) > held[1])


async def _well(runtime: BridgeRuntime) -> bool:
    return bool((await runtime.health())["ok"])


async def _unwell(runtime: BridgeRuntime) -> bool:
    return not await _well(runtime)


async def test_work_and_inspection_go_on_after_the_database_was_away(
    bridge, harness, database,
):
    store = bridge
    before, after = _envelope("before", 1000), _envelope("after", 2000)
    async with _running(bridge, harness) as (runtime, metrics, background):
        async def measured() -> bool:
            return any(name == DEFERRED for name, _ in metrics.snapshot())

        async def forgotten() -> bool:
            return not await measured()

        await _register_event(store, before)
        await _until(lambda: _finished(store, before.event_id), "the first message is worked")
        await _until(measured, "the backlog is measured")
        assert await _well(runtime)

        await database.refuse()
        await _until(lambda: _unwell(runtime), "health says so")

        await _until(forgotten, "the old backlog is gone from the gauges")
        # Every worker has failed at least once, and none has ended.
        await _until(lambda: _lanes_failing(runtime), "every lane met the outage")
        assert len(background) == 2

        await database.admit()
        await _until(lambda: _well(runtime), "health is well again")
        await _register_event(store, after)
        await _until(lambda: _finished(store, after.event_id), "the next message is worked")

        await _until(measured, "the backlog is measured again")
    assert (await runtime.health())["detail"] == "not running"
    assert not any(name == DEFERRED for name, _ in metrics.snapshot())


async def _lanes_failing(runtime: BridgeRuntime) -> bool:
    return len(runtime.runner.outage._failing) == sum(workers for *_, workers in _LANES)


async def test_work_held_when_the_database_went_is_done_after_its_lease(
    bridge, harness, database, monkeypatch,
):
    store = bridge
    held, go, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()
    ingest = harness.handler._dispatcher._ingest
    run = ingest.run

    async def waits(**kwargs: Any) -> Any:
        held.set()
        await go.wait()
        try:
            return await run(**kwargs)
        finally:
            ended.set()

    monkeypatch.setattr(ingest, "run", waits)
    message = _envelope("held", 1000)
    async with _running(bridge, harness) as (runtime, _, background):
        await _register_event(store, message)
        await held.wait()
        lost = await _held(store)
        await database.refuse()
        go.set()
        await ended.wait()
        await _until(lambda: _unwell(runtime), "health says so")
        await database.admit()
        await _lapse(store, lost)
        await _until(lambda: _finished(store, message.event_id), "it is claimed again and done")
        assert await _tried_again(store, lost)
        assert len(background) == 2


async def test_a_conversation_goes_on_when_the_database_went_as_it_took_its_room(
    bridge, harness_factory, database, monkeypatch,
):
    harness = await harness_factory(script=[
        ScriptedTurn(tool_calls=[("message_send", {"text": "answer"})], final_text="answer")])
    store = bridge
    message = _envelope("nora synthetic", 1000)
    async with _running(bridge, harness) as (runtime, _, _background):
        slots = runtime.runner._slots
        acquire, met, lost = slots.try_acquire, asyncio.Event(), []

        async def refused_once(key: tuple[str, str]) -> Any:
            if not met.is_set():
                lost.append(await _held(store))
                await database.refuse()
                # Its next connection is then refused: a dead pooled one fails later, on use.
                await store._engine.dispose()
                try:
                    return await acquire(key)
                finally:
                    met.set()
            return await acquire(key)

        monkeypatch.setattr(slots, "try_acquire", refused_once)
        await _register_event(store, message)
        await met.wait()
        await _until(lambda: _unwell(runtime), "health says so")
        await database.admit()
        await _lapse(store, lost[0])
        await _until(lambda: _finished(store, message.event_id), "the held turn is answered")
        assert await _tried_again(store, lost[0])
        assert harness.sink.texts == ["answer"]


async def test_a_tag_whose_admission_was_not_stored_is_answered_and_its_repeat_is_not(
    bridge, harness_factory, monkeypatch,
):
    """nora-work#103: the retry comes at once, so what the lost try left behind would refuse it."""
    harness = await harness_factory(script=[
        ScriptedTurn(tool_calls=[("message_send", {"text": "answer"})], final_text="answer")])
    store = bridge
    tag, repeat = _envelope("nora synthetic", 1000), _envelope("nora synthetic", 2000)
    record, killed = store.record_admission, asyncio.Event()

    async def killed_once(conn: Any, *args: Any, **kwargs: Any) -> bool:
        if not killed.is_set():
            killed.set()
            await conn.execute(sa.text("SELECT pg_terminate_backend(pg_backend_pid())"))
        return await record(conn, *args, **kwargs)

    monkeypatch.setattr(store, "record_admission", killed_once)
    async with _running(bridge, harness):
        await _register_event(store, tag)
        await _until(lambda: _finished(store, tag.event_id), "the tag is worked")
        assert killed.is_set() and harness.sink.texts == ["answer"]

        await _register_event(store, repeat)
        await _until(lambda: _finished(store, repeat.event_id), "the repeat is worked")
    assert harness.sink.texts == ["answer"]
    async with store._engine.connect() as conn:
        ended = (await conn.execute(sa.select(BRIDGE_WORK.c.state, BRIDGE_WORK.c.result).where(
            BRIDGE_WORK.c.event_id == repeat.event_id, BRIDGE_WORK.c.kind == "turn"))).one()
    assert (ended.state, ended.result["admission"]) == ("intentional_skip", "rejected")


async def _stops(background: BackgroundTasks) -> None:
    """One cancel ends every worker; the limit only ends a test that hangs."""
    stopping = asyncio.ensure_future(background.cancel_all())
    done, _ = await asyncio.wait({stopping}, timeout=10)
    assert done and len(background) == 0


async def test_a_stop_while_the_database_is_away_ends_every_worker(bridge, harness, database):
    async with _running(bridge, harness) as (runtime, _, background):
        await _until(lambda: _well(runtime), "it runs")
        await database.refuse()
        await _until(lambda: _lanes_failing(runtime), "every lane met the outage")
        await _stops(background)


async def test_work_held_when_stopped_during_the_outage_still_stops(
    bridge, harness, database, monkeypatch,
):
    """Giving the claim back fails then; that failure must not pass for one to wait out."""
    store = bridge
    held = asyncio.Event()

    async def waits(**_: Any) -> Any:
        held.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(harness.handler._dispatcher._ingest, "run", waits)
    async with _running(bridge, harness) as (_, _, background):
        await _register_event(store, _envelope("held", 1000))
        await held.wait()
        await database.refuse()
        await _stops(background)


async def test_a_start_with_a_backlog_and_a_platform_not_live_yet_is_well(
    bridge, harness, monkeypatch,
):
    """A deploy starts the app only once she is healthy: what still waits is no fault."""
    store = bridge
    held = asyncio.Event()

    async def waits(**_: Any) -> Any:
        held.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(harness.handler._dispatcher._ingest, "run", waits)
    waiting = [_envelope(f"waiting {n}", 1000 + n) for n in range(10)]
    for message in waiting:
        await _register_event(store, message)
    async with _running(
        bridge, harness, extra_accounts={"discord": "synthetic"},
    ) as (runtime, _, background):
        assert await _well(runtime)
        await held.wait()
        assert await _well(runtime) and len(background) == 2


def test_a_platform_without_a_reading_has_no_backlog():
    metrics = Metrics()
    metrics.gauge(DEFERRED, 7, platform=PLATFORM, state="pending")
    metrics.gauge(DEFERRED, 3, platform="discord", state="pending")
    QueueInspector(engine=None, metrics=metrics).forget(PLATFORM)
    kept = {labels for name, labels in metrics.snapshot() if name == DEFERRED}
    assert kept == {(("platform", "discord"), ("state", "pending"))}


async def test_health_names_what_is_away(bridge, harness, database, caplog):
    async with _running(bridge, harness) as (runtime, _, _background):
        await _until(lambda: _well(runtime), "it runs")
        await database.refuse()
        await _until(lambda: _unwell(runtime), "the database is away")
        assert (await runtime.health())["detail"] == "work unavailable"
        await database.admit()
        await _until(lambda: _well(runtime), "it recovers")
    # Only this one needs a restart, whatever else is away.
    assert (await runtime.health())["detail"] == "not running"


@pytest.mark.parametrize(("work", "at_last"), [("ended", "unavailable"), ("goes_on", "ok")])
async def test_the_status_page_never_says_ok_of_work_that_ended_in_an_outage(
    bridge, harness, database, door, clean_pg_url, monkeypatch, work, at_last,
):
    """20 to 23 December: her process lived and her database came back, and nobody was answered."""
    if work == "ended":  # as it was before `Outage`
        async def ends(_self: Any, _worker: object, error: Exception) -> None:
            raise error

        monkeypatch.setattr(bridge_outage.Outage, "wait", ends)
    monkeypatch.setattr(source_health, "SAMPLE_SECONDS", 0.05)
    engine, behind = create_sql_engine(clean_pg_url), 600.0  # the outage lasts ten minutes
    recorder = AdapterHealthRecorder(
        log=SqlSourceHealthLog(engine), metrics=Metrics(), clock=lambda: time.time() - behind)

    async def said() -> tuple[str, str | None]:
        """What everyone signed in is told of her work: the outcome, and the state."""
        answer = json.loads((await door.get(f"{HEALTH}/messages", "viewer"))[1])
        return answer["outcome"], (answer["payload"] or {}).get("state")

    async def recorded(outcome: str) -> bool:
        async with engine.connect() as conn:
            return await conn.scalar(sa.select(SOURCE_HEALTH.c.outcome).where(
                SOURCE_HEALTH.c.source == "messages").order_by(
                SOURCE_HEALTH.c.id.desc()).limit(1)) == outcome

    try:
        async with _running(bridge, harness) as (runtime, _, background):
            background.spawn(record_messages_forever(runtime.health, recorder))
            await _until(lambda: recorded("up"), "it is recorded as working")
            await database.refuse()
            await _until(lambda: _unwell(runtime), "health says so")
            assert (await said())[0] == "unavailable", "the record itself is away"
            behind = 0.0
            await database.admit()
            told = []

            async def told_at_last() -> bool:
                told.append(await said())
                return told[-1] == ("ok", at_last)

            await _until(told_at_last, f"the page says {at_last}")
            if work == "ended":
                told += [await said() for _ in range(5)]
                assert ("ok", "ok") not in told and told[-1] == ("ok", "unavailable")
                assert (await runtime.health())["detail"] == "not running"
    finally:
        await engine.dispose()
