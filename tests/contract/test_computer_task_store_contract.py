"""Contract suite for `ComputerTaskStore` and `BrowserTabStore` (Postgres and fake).

Guards atomic one-slot FIFO `try_claim_head`, `open_scopes` breadth, and `expire_instance`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.browser_tasks import BrowserTab, BrowserTabStore
from nora.domain.computer_tasks import ComputerTask, ComputerTaskStore
from nora.infra.sql.browser_tabs import SqlBrowserTabStore
from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.computer_rooms import SqlRoomTasks
from nora.infra.sql.computer_tasks import SqlComputerTaskStore
from nora.infra.sql.engine import create_sql_engine
from nora.testing import FakeBrowserTabStore, FakeComputeJobStore, FakeComputerTaskStore

T0 = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
SCOPE = "ab" * 16
OTHER = "cd" * 16


@pytest.fixture(scope="module")
def _tasks_db(pg_module_url: str) -> str:
    return pg_module_url


@pytest.fixture(params=["fake", "sql"])
async def tasks(request: Any) -> AsyncIterator[Any]:
    if request.param == "fake":
        yield FakeComputerTaskStore()
        return
    engine = create_sql_engine(request.getfixturevalue("_tasks_db"))
    try:
        yield SqlComputerTaskStore(engine)
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            await conn.execute(sa.text("TRUNCATE computer_tasks"))
        await engine.dispose()


@pytest.fixture(params=["fake", "sql"])
async def delivery_stores(request: Any) -> AsyncIterator[Any]:
    if request.param == "fake":
        jobs = FakeComputeJobStore()
        yield FakeComputerTaskStore(outbox=jobs), jobs
        return
    engine = create_sql_engine(request.getfixturevalue("_tasks_db"))
    try:
        yield SqlComputerTaskStore(engine), SqlComputeJobStore(engine)
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            await conn.execute(sa.text("TRUNCATE computer_tasks, compute_jobs"))
        await engine.dispose()


@pytest.fixture(params=["fake", "sql"])
async def tabs(request: Any) -> AsyncIterator[Any]:
    if request.param == "fake":
        yield FakeBrowserTabStore()
        return
    engine = create_sql_engine(request.getfixturevalue("_tasks_db"))
    try:
        yield SqlBrowserTabStore(engine)
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            await conn.execute(sa.text("TRUNCATE browser_tasks"))
        await engine.dispose()


def _task(*, scope: str = SCOPE, created: datetime = T0,
          kind: str = "native", status: str = "queued",
          started_at: datetime | None = None) -> ComputerTask:
    return ComputerTask(
        id=uuid4(), scope=scope, kind=kind, status=status,
        payload={"tool": "computer_run", "args": {"command": "true"}},
        origin={"platform": "signal", "conversation_id": "room-a",
                "conversation_type": "group"},
        created_at=created, updated_at=created,
        started_at=created if status == "running" and started_at is None else started_at)


def _tab(*, scope: str = SCOPE, instance: str = "boot-1",
         task_id: Any = None, status: str = "open") -> BrowserTab:
    return BrowserTab(
        id=uuid4(), scope=scope, task_id=task_id or uuid4(),
        instance=instance, target_id=f"target-{uuid4().hex[:8]}",
        status=status, created_at=T0, last_activity_at=T0)


def test_both_satisfy_the_ports() -> None:
    assert isinstance(FakeComputerTaskStore(), ComputerTaskStore)
    assert isinstance(FakeBrowserTabStore(), BrowserTabStore)


# --- the one-slot FIFO --------------------------------------------------------


async def test_any_running_row_blocks_the_scope(tasks: Any) -> None:
    """A `running` row blocks EVERY later claim in its scope — the
    head-of-queue claim is refused, not just reordered."""
    first = _task(created=T0)
    second = _task(created=T0 + timedelta(seconds=1))
    await tasks.enqueue(first)
    await tasks.enqueue(second)
    claimed = await tasks.try_claim_head(first.id, now=T0)
    assert claimed is not None and claimed.status == "running"
    assert await tasks.try_claim_head(second.id, now=T0) is None


async def test_late_committed_older_row_cannot_overlap(tasks: Any) -> None:
    """The review's overlap: a row COMMITTED after the running one with an
    OLDER created_at is still refused — `running` excludes, not position."""
    running = _task(created=T0 + timedelta(seconds=5), status="running")
    older_queued = _task(created=T0)
    await tasks.enqueue(running)
    await tasks.enqueue(older_queued)
    assert await tasks.try_claim_head(older_queued.id, now=T0) is None


async def test_another_scopes_running_row_never_blocks(tasks: Any) -> None:
    running = _task(scope=OTHER, status="running")
    mine = _task()
    await tasks.enqueue(running)
    await tasks.enqueue(mine)
    claimed = await tasks.try_claim_head(mine.id, now=T0)
    assert claimed is not None and claimed.status == "running"


async def test_fifo_among_queued_rows(tasks: Any) -> None:
    older = _task(created=T0)
    newer = _task(created=T0 + timedelta(seconds=1))
    await tasks.enqueue(newer)
    await tasks.enqueue(older)
    assert await tasks.try_claim_head(newer.id, now=T0) is None  # not head
    assert await tasks.try_claim_head(older.id, now=T0) is not None


async def test_terminal_row_frees_the_head(tasks: Any) -> None:
    first = _task(created=T0)
    second = _task(created=T0 + timedelta(seconds=1))
    await tasks.enqueue(first)
    await tasks.enqueue(second)
    await tasks.try_claim_head(first.id, now=T0)
    await tasks.finish(first.id, status="done", result={"note": "ran"}, now=T0)
    assert await tasks.try_claim_head(second.id, now=T0) is not None


async def test_enqueue_and_try_claim_is_atomic_on_idle_and_busy_scopes(tasks: Any) -> None:
    first = _task(created=T0)
    claimed, granted = await tasks.enqueue_and_try_claim(first, now=T0)
    assert granted and claimed.status == "running" and claimed.started_at == T0
    # Busy scope with queue_if_busy=True inserts queued; queue_if_busy=False inserts nothing.
    queued_task = _task(created=T0 + timedelta(seconds=1))
    queued, q_granted = await tasks.enqueue_and_try_claim(queued_task, now=T0)
    assert not q_granted and queued.status == "queued"
    assert (await tasks.get(queued_task.id)) is not None
    maint = _task(kind="maintenance", created=T0 + timedelta(seconds=2))
    _, m_granted = await tasks.enqueue_and_try_claim(maint, now=T0, queue_if_busy=False)
    assert not m_granted
    assert await tasks.get(maint.id) is None
    # Concurrent callers on a fresh scope: exactly one wins the running slot.
    peers = [_task(scope=OTHER, created=T0 + timedelta(milliseconds=i)) for i in range(4)]
    results = await asyncio.gather(*(
        tasks.enqueue_and_try_claim(t, now=T0) for t in peers))
    assert sum(1 for _, won in results if won) == 1
    assert sum(1 for _, won in results if not won) == 3


# --- breadth and lifecycle ------------------------------------------------------


async def test_open_scopes_names_only_unfinished_scopes(tasks: Any) -> None:
    await tasks.enqueue(_task(scope=SCOPE))
    done = _task(scope=OTHER, status="running")
    await tasks.enqueue(done)
    await tasks.finish(done.id, status="done", result={}, now=T0)
    scopes = await tasks.open_scopes(limit=10)
    assert scopes == [SCOPE]


async def test_cancel_terminal_and_absent_task(tasks: Any) -> None:
    terminal = _task(status="done")
    await tasks.enqueue(terminal)
    assert await tasks.request_cancel(terminal.id, now=T0) == terminal
    assert await tasks.request_cancel(uuid4(), now=T0) is None


async def test_delivery_election_has_one_winner(tasks: Any) -> None:
    terminal = _task(status="done")
    await tasks.enqueue(terminal)
    winners = await asyncio.gather(*(
        tasks.elect_delivery(terminal.id, now=T0) for _ in range(3)))
    assert sum(row is not None for row in winners) == 1
    assert (await tasks.get(terminal.id)).delivered_at == T0


async def test_outbox_failure_rolls_back_election_and_allows_retry(delivery_stores):
    from tests.contract.test_compute_job_store_contract import _job

    tasks, jobs = delivery_stores
    terminal = _task(status="done")
    await tasks.enqueue(terminal)
    job = _job(kind="computer")
    await jobs.create(job)
    with pytest.raises((sa.exc.IntegrityError, ValueError)):
        await tasks.elect_delivery(terminal.id, now=T0, job=job)
    assert (await tasks.get(terminal.id)).delivered_at is None
    retry = replace(job, id=uuid4())
    assert await tasks.elect_delivery(terminal.id, now=T0, job=retry) is not None
    assert await jobs.get(retry.id) == retry


async def test_cancel_and_interrupt_close_the_row(tasks: Any) -> None:
    queued = _task()
    running = _task(status="running", started_at=T0)
    await tasks.enqueue(queued)
    await tasks.enqueue(running)
    cancelled = await tasks.request_cancel(queued.id, now=T0)
    assert cancelled is not None and cancelled.status == "cancelled"
    flagged = await tasks.request_cancel(running.id, now=T0)
    assert flagged is not None and flagged.status == "running"
    assert flagged.cancel_requested_at is not None
    await tasks.mark_interrupted(running.id, now=T0, reason="the owner was lost")
    row = await tasks.get(running.id)
    assert row is not None and row.status == "interrupted"
    assert not await tasks.open_scopes(limit=10)


# --- browser tab bindings ---------------------------------------------------------


async def test_expire_instance_retires_only_the_dead_vm(tabs: Any) -> None:
    dead = _tab(instance="boot-1")
    alive = _tab(instance="boot-2")
    other_scope = _tab(scope=OTHER, instance="boot-1")
    for tab in (dead, alive, other_scope):
        await tabs.bind(tab)
    assert await tabs.expire_instance(scope=SCOPE, instance="boot-2", now=T0) == 1
    assert (await tabs.get(dead.id)).status == "expired"
    assert (await tabs.get(alive.id)).status == "open"
    assert (await tabs.get(other_scope.id)).status == "open"  # another scope untouched


async def test_open_for_scope_filters_by_instance(tabs: Any) -> None:
    live = _tab(instance="boot-2")
    stale = _tab(instance="boot-1")
    closed = _tab(instance="boot-2", status="closed")
    for tab in (live, stale, closed):
        await tabs.bind(tab)
    rows = await tabs.open_for_scope(SCOPE, instance="boot-2")
    assert [r.id for r in rows] == [live.id]


async def test_tab_open_scopes_is_the_sweep_breadth(tabs: Any) -> None:
    await tabs.bind(_tab(scope=SCOPE))
    await tabs.bind(_tab(scope=OTHER, status="expired"))
    assert await tabs.open_scopes(limit=10) == [SCOPE]


# --- terminal rediscovery -------------------------------------------------------


async def test_undelivered_finds_terminal_rows_only(tasks: Any) -> None:
    """`undelivered` is the delivery watchdog's breadth read: terminal rows
    whose `delivered_at` never landed — a last row with no open siblings —
    and nothing else."""
    delivered = _task(status="done")
    await tasks.enqueue(delivered)
    await tasks.mark_delivered(delivered.id, now=T0)
    stranded = _task(status="done")
    await tasks.enqueue(stranded)
    running = _task(status="running")
    await tasks.enqueue(running)
    got = await tasks.undelivered(limit=10)
    assert [r.id for r in got] == [stranded.id]


async def test_claim_waits_on_an_uncommitted_running_row(
        _tasks_db: str) -> None:
    """The round-2 overlap on REAL Postgres: a claim transaction holding an
    uncommitted `running` row is still the scope's owner — a second claim
    for an OLDER-created row waits on the scope's advisory lock, then sees
    the committed `running` row and refuses. Without the lock both claims
    land: two `running` rows, one slot."""
    engine = create_sql_engine(_tasks_db)
    try:
        store = SqlComputerTaskStore(engine)
        older = _task(created=T0)
        newer = _task(created=T0 + timedelta(seconds=1))
        # The later-created row is committed `queued` first — it is head
        # alone. The earlier-created row is enqueued only AFTER the
        # in-flight claim has begun: the review's exact interleaving.
        await store.enqueue(newer)
        async with engine.connect() as held:
            # An in-flight claim of `newer`, held open like the real one:
            # the scope's advisory lock PLUS the uncommitted `running`
            # write — exactly `try_claim_head`'s transaction.
            await held.execute(sa.text(
                "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": newer.scope})
            await held.execute(sa.text(
                "UPDATE computer_tasks SET status='running', started_at=now(),"
                " updated_at=now() WHERE id = :id"), {"id": newer.id})
            await store.enqueue(older)
            # The second claim: the lock makes it WAIT for the first's
            # commit, then re-read — `NOT EXISTS (running)` is true now.
            raced = asyncio.ensure_future(
                store.try_claim_head(older.id, now=T0))
            await asyncio.sleep(0.3)  # reach the lock wait before committing
            await held.commit()
            assert await raced is None
        fresh = await store.get(older.id)
        assert fresh is not None and fresh.status == "queued"
    finally:
        await engine.dispose()


# --- the maintenance kind (migration 0148) ------------------------------------
# These use their OWN scope: tests above can leave committed rows (the
# uncommitted-claim probe commits a `running` one outside the fixture's
# truncate), and a third scope keeps this proof free of their leftovers.

MAINT_SCOPE = "fe" * 16


async def test_a_maintenance_row_is_a_real_claimable_row(tasks: Any) -> None:
    """`maintenance` passes the kind CHECK, claims the scope through the
    same `try_claim_head` election, and blocks successors while it runs —
    the sweep is an owner, not a second admission path."""
    sweep_row = _task(scope=MAINT_SCOPE, kind="maintenance")
    behind = _task(scope=MAINT_SCOPE, created=T0 + timedelta(seconds=1))
    await tasks.enqueue(sweep_row)
    await tasks.enqueue(behind)
    claimed = await tasks.try_claim_head(sweep_row.id, now=T0)
    assert claimed is not None and claimed.kind == "maintenance"
    # While cleanup owns the scope a real submit cannot be granted.
    assert await tasks.try_claim_head(behind.id, now=T0) is None
    await tasks.finish(sweep_row.id, status="done",
                       result={"expired": 0}, now=T0)
    assert await tasks.try_claim_head(behind.id, now=T0) is not None


async def test_a_running_row_blocks_the_cleanup_claim_too(tasks: Any) -> None:
    """The boundary holds the other way as well: a `running` row refuses
    the maintenance claim — cleanup cannot overlap a live owner."""
    running = _task(scope=MAINT_SCOPE, status="running")
    sweep_row = _task(scope=MAINT_SCOPE, kind="maintenance",
                      created=T0 + timedelta(seconds=1))
    await tasks.enqueue(running)
    await tasks.enqueue(sweep_row)
    assert await tasks.try_claim_head(sweep_row.id, now=T0) is None


async def test_tab_activity_preserves_latest_execution_segment(tabs: Any) -> None:
    tab = _tab()
    await tabs.bind(tab)
    first, second = uuid4(), uuid4()
    await tabs.touch(tab.id, now=T0, segment_id=first)
    await tabs.touch(tab.id, now=T0, url="https://example.invalid/")
    got = await tabs.get(tab.id)
    assert got.detail["segment_id"] == str(first)
    await tabs.touch(tab.id, now=T0, segment_id=second)
    got = await tabs.get(tab.id)
    assert got.detail["segment_id"] == str(second)
    assert got.last_url == "https://example.invalid/"


# --- what the readers of a room are shown of it -----------------------------------

FRIENDS, GAMES = "signal:friends", "signal:games"


def _asked_in(room: str | None, minute: int = 0, **origin: Any) -> ComputerTask:
    platform, _, key = (room or ":").partition(":")
    return replace(_task(created=T0 + timedelta(minutes=minute)), origin={
        "platform": platform, "conversation_id": key, "actor": "tag", **origin})


async def test_tasks_of_other_rooms_never_push_out_one_of_this_room(tasks: Any) -> None:
    reads = tasks if isinstance(tasks, FakeComputerTaskStore) else SqlRoomTasks(tasks._engine)
    unit_wide = {"actor": "dreamer:cognition"}
    games = _asked_in(GAMES, 9)
    of_both = _asked_in(FRIENDS, 8, rooms=[FRIENDS, GAMES], **unit_wide)
    for row in (*(_asked_in(FRIENDS, minute) for minute in range(3)), games, of_both,
                replace(_task(), origin={}), _asked_in(GAMES, **unit_wide),
                _asked_in(GAMES, rooms=[]), _asked_in(GAMES, rooms="signal:games")):
        await tasks.enqueue(row)

    async def found(*rooms: str, scope: str = SCOPE) -> list[Any]:
        return [t.id for t in await reads.open_in_rooms(
            scopes=(scope,), rooms=set(rooms), limit=2)]

    assert await found(GAMES) == [games.id]
    assert len(await found(FRIENDS)) == 2 and of_both.id not in await found(FRIENDS)
    assert await found() == await found(GAMES, scope=OTHER) == []
    assert len(await tasks.open_for_scope(SCOPE, limit=20)) == 9, "the queue sees everything"


async def test_a_tab_is_read_where_every_room_that_used_it_is_open(tabs: Any) -> None:
    def used_in(*rooms: str, minute: int = 0) -> BrowserTab:
        return replace(_tab(), detail={"rooms": list(rooms)},
                       last_activity_at=T0 + timedelta(minutes=minute))

    games, both, unknown = used_in(GAMES), used_in(FRIENDS, GAMES), _tab()
    friends = [used_in(FRIENDS, minute=minute) for minute in range(1, 4)]
    for tab in (games, both, unknown, used_in(), *friends):
        await tabs.bind(tab)

    async def found(*rooms: str) -> set[Any]:
        return {t.id for t in await tabs.for_rooms(scopes=(SCOPE,), rooms=set(rooms), limit=10)}

    assert await found(GAMES) == {games.id}
    assert await found(FRIENDS, GAMES) == {games.id, both.id, *(t.id for t in friends)}
    assert await found() == set()
    assert [t.id for t in await tabs.for_rooms(scopes=(SCOPE,), rooms={GAMES}, limit=1)] == [
        games.id], "newer tabs of other rooms never push it out"
    assert [t.id for t in await tabs.for_task(SCOPE, games.task_id)] == [games.id]
    assert await tabs.for_task(OTHER, games.task_id) == []
    await tabs.touch(games.id, now=T0, segment_id=uuid4(), rooms=[FRIENDS, GAMES])
    assert await found(GAMES) == set()
    assert (await tabs.get(games.id)).rooms == (FRIENDS, GAMES)
    await tabs.set_status(games.id, status="closed", now=T0)
    assert games.id in await found(FRIENDS, GAMES), "it keeps its rooms when it closes"
