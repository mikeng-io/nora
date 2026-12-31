"""Two Nora processes on one Postgres never act on each other's live compute jobs.

Each `SqlComputeJobStore` stands for one process, named by its lease owner. A lease running out
is time passing on Postgres's clock: `_age` moves an owner's expiry into the past instead of
sleeping for it. One case runs the owner as a real OS process and kills it.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command

from nora.app.compute_poller import ComputeJobPoller, keep_leases, recover
from nora.app.computer_delivery import deliver_computer_task
from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.computer_tasks import ComputerTask
from nora.domain.ports import JobResult, JobStatus
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.compute_jobs import JobLease, SqlComputeJobStore
from nora.infra.sql.computer_tasks import SqlComputerTaskStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import alembic_config, sync_url_for
from nora.obs.metrics import Metrics
from nora.policy import permissive_policy
from nora.testing import FakeBlobStore, FakeComputeBackend, FakeMediaObjectStore
from tests.fakes import ANYBODY

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
LOST_PENDING = "swept at boot: lost track of this job across a restart"
LOST_FIRING = "swept at boot: process crashed mid-delivery"
VIDEO = frozenset({"video"})
ROOT = Path(__file__).resolve().parents[2]


def _job(kind: str = "subagent", **overrides) -> ComputeJob:
    job_id = overrides.pop("id", uuid4())
    defaults = {
        "id": job_id, "backend_job_id": f"handle-{job_id}", "task": "compare two options",
        "artifact_id": None, "platform": "signal", "conversation_id": "conv-1",
        "conversation_type": "group", "requester_person_id": "person-1", "created_at": NOW,
        "state": ComputeJobState.PENDING, "completed_at": None, "result_url": None,
        "result_summary": None, "error": None, "task_sha256": "t", "context_sha256": "c",
        "kind": kind,
    }
    defaults.update(overrides)
    return ComputeJob(**defaults)


def _store(url: str, owner: str) -> SqlComputeJobStore:
    return SqlComputeJobStore(create_sql_engine(url), lease=JobLease(owner=owner))


async def _sql(url: str, statement: str, **params) -> list:
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(sa.text(statement), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def _age(url: str, owner: str) -> None:
    """The owner's lease runs out: its expiry moves past Postgres's now."""
    await _sql(url, "UPDATE compute_job_lease SET leased_until = now() - interval '1 second'"
                    " WHERE owner = :owner", owner=owner)


async def _owner(url: str, job_id: UUID) -> str | None:
    rows = await _sql(url, "SELECT owner FROM compute_job_lease WHERE job_id = :id", id=job_id)
    return rows[0][0] if rows else None


async def _row(url: str, job_id: UUID) -> ComputeJob:
    reader = _store(url, "reader")
    try:
        row = await reader.get(job_id)
    finally:
        await reader.aclose()
    assert row is not None
    return row


async def _until(check, *, seconds: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not await check():
        assert loop.time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.01)


async def _boot(store, durable: frozenset[str] = frozenset()) -> set[UUID]:
    swept = await recover(store=store, metrics=Metrics(), now=NOW, durable_kinds=durable)
    return {job.id for job in swept}


def _poller(store, backend, spoken: list, blobs=None, durable=frozenset()) -> ComputeJobPoller:
    async def speak(occasion):
        spoken.append(occasion)
        return "sent"

    return ComputeJobPoller(
        sending=ANYBODY,
        policy=permissive_policy(), store=store, speak=speak, durable_kinds=durable,
        backends={"subagent": backend, **dict.fromkeys(durable, backend)},
        slots=ConversationSlots(maxlen=16, spawn=lambda coro: None), metrics=Metrics(),
        tick_seconds=1.0, clock=lambda: NOW,
        blobs=blobs, media=FakeMediaObjectStore() if blobs is not None else None,
    )


def _succeeded(*jobs: ComputeJob, **extra) -> FakeComputeBackend:
    backend = FakeComputeBackend()
    for job in jobs:
        backend.set_result(job_id=job.backend_job_id,
                           result=JobResult(status=JobStatus.SUCCEEDED, summary="ok", **extra))
    return backend


async def test_a_starting_process_leaves_a_live_peers_jobs_alone(clean_pg_url):
    a, b, gone = (_store(clean_pg_url, name) for name in ("a", "b", "gone"))
    try:
        running, delivering, orphan = _job(), _job(), _job()
        await a.create(running)
        await a.create(delivering)
        assert await a.claim(delivering.id)
        await gone.create(orphan)
        await gone.release()  # its process stopped

        assert await _boot(b) == {orphan.id}
        assert (await _row(clean_pg_url, running.id)).state is ComputeJobState.PENDING
        assert (await _row(clean_pg_url, delivering.id)).state is ComputeJobState.FIRING
    finally:
        for store in (a, b, gone):
            await store.aclose()


class _Asked(FakeComputeBackend):
    """Records every handle it is polled for: a real in-memory backend asked about a handle it
    never launched answers FAILED, lost, and records the launch's outcome as uncertain."""

    def __init__(self) -> None:
        super().__init__()
        self.polled: list[str] = []

    async def poll(self, *, job_id: str) -> JobResult:
        self.polled.append(job_id)
        return await super().poll(job_id=job_id)


async def test_a_peers_ticks_neither_deliver_nor_fail_a_live_owners_job(clean_pg_url):
    a, b = _store(clean_pg_url, "a"), _store(clean_pg_url, "b")
    try:
        peers, own = _job(), _job()
        await a.create(peers)
        await b.create(own)
        backend = _Asked()
        backend.set_result(job_id=own.backend_job_id,
                           result=JobResult(status=JobStatus.SUCCEEDED, summary="ok"))
        spoken: list = []

        await _poller(b, backend, spoken).tick()
        assert await b.renew() == set()  # B's own job ended; nothing else is B's
        assert await _boot(b) == set()

        assert backend.polled == [own.backend_job_id]  # never A's handle
        assert len(spoken) == 1  # positive control: B delivers its own
        assert (await _row(clean_pg_url, own.id)).state is ComputeJobState.DONE
        assert (await _row(clean_pg_url, peers.id)).state is ComputeJobState.PENDING
        assert await _owner(clean_pg_url, peers.id) == "a"
    finally:
        await a.aclose()
        await b.aclose()


_OWNER_PROCESS = """
import asyncio, sys
from nora.domain.compute import ComputeJobState
from nora.infra.sql.compute_jobs import JobLease, SqlComputeJobStore
from nora.infra.sql.engine import create_sql_engine
from tests.infra.test_compute_job_ownership import _job

async def main(url):
    store = SqlComputeJobStore(create_sql_engine(url), lease=JobLease(owner="killed"))
    jobs = [_job(), _job(), _job(kind="video")]
    for job in jobs:
        await store.create(job)
    assert await store.claim(jobs[1].id)
    print(" ".join(str(job.id) for job in jobs), flush=True)
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)

asyncio.run(main(sys.argv[1]))
"""


async def test_a_killed_owner_process_is_recovered_once_its_lease_expires(clean_pg_url):
    owner = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _OWNER_PROCESS, clean_pg_url, cwd=ROOT,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    b = _store(clean_pg_url, "b")
    try:
        assert owner.stdout is not None
        line = (await owner.stdout.readline()).decode()
        pending, firing, video = (UUID(part) for part in line.split())
        assert await _boot(b, VIDEO) == set()

        os.kill(owner.pid, signal.SIGKILL)  # no clean shutdown
        await owner.wait()
        assert await _boot(b, VIDEO) == set()  # its lease still runs

        await _age(clean_pg_url, "killed")
        assert await _boot(b, VIDEO) == {pending, firing}
        assert await _boot(b, VIDEO) == set()  # recovered once
        for job_id, error in ((pending, LOST_PENDING), (firing, LOST_FIRING)):
            row = await _row(clean_pg_url, job_id)
            assert (row.state, row.error, row.failure_reason) == (
                ComputeJobState.FAILED, error, "lost")
        assert [j.id for j in await b.pending(limit=10, adopt_kinds=VIDEO)] == [video]
    finally:
        if owner.returncode is None:
            owner.kill()
            await owner.wait()
        await b.aclose()


class _Counted:
    """B's store, counting keeper passes; its first renewal fails as a dropped database would."""

    def __init__(self, store: SqlComputeJobStore) -> None:
        self._store, self.passes = store, 0

    async def renew(self, job_ids=None):
        self.passes += 1
        if self.passes == 1:
            raise ConnectionResetError("the database went away")
        return await self._store.renew(job_ids)

    def __getattr__(self, name):
        return getattr(self._store, name)


async def test_the_keeper_tells_about_an_expired_job_once_and_outlives_a_failed_pass(
    clean_pg_url,
):
    gone, b = _store(clean_pg_url, "gone"), _store(clean_pg_url, "b")
    counted, told = _Counted(b), []
    keeper = asyncio.create_task(keep_leases(
        store=counted, metrics=Metrics(), clock=lambda: NOW, tell=told.append, seconds=0.01))
    try:
        job = _job()
        await gone.create(job)  # then the owner dies without a word
        await _age(clean_pg_url, "gone")

        async def was_told() -> bool:
            return bool(told)

        await _until(was_told)
        seen = counted.passes

        async def three_more_passes() -> bool:
            return counted.passes >= seen + 3

        await _until(three_more_passes)
        assert [[j.id for j in lost] for lost in told] == [[job.id]]
    finally:
        keeper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await keeper
        await gone.aclose()
        await b.aclose()


async def test_a_keeper_that_cannot_tell_anyone_only_renews(clean_pg_url):
    gone, b = _store(clean_pg_url, "gone"), _store(clean_pg_url, "b")
    counted = _Counted(b)
    keeper = asyncio.create_task(keep_leases(
        store=counted, metrics=Metrics(), clock=lambda: NOW, tell=None, seconds=0.01))
    try:
        own, lost = _job(), _job()
        await b.create(own)
        await gone.create(lost)  # then its owner dies
        await _age(clean_pg_url, "gone")
        await _age(clean_pg_url, "b")

        async def three_passes() -> bool:
            return counted.passes >= 3

        await _until(three_passes)
        assert (await _row(clean_pg_url, lost.id)).state is ComputeJobState.PENDING
        assert await _sql(clean_pg_url, "SELECT leased_until > now() FROM compute_job_lease"
                                        " WHERE job_id = :id", id=own.id) == [(True,)]
    finally:
        keeper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await keeper
        await gone.aclose()
        await b.aclose()


def _waiting(url: str, prefix: str):
    """A check that some statement starting with `prefix` waits on a lock."""
    async def check() -> bool:
        return bool(await _sql(url, "SELECT 1 FROM pg_stat_activity WHERE"
                               " datname = current_database() AND wait_event_type = 'Lock'"
                               " AND query LIKE :p", p=prefix + "%"))
    return check


async def test_a_peer_never_adopts_a_job_its_stalled_owner_is_claiming(clean_pg_url):
    a, b = _store(clean_pg_url, "a"), _store(clean_pg_url, "b")
    locker = create_sql_engine(clean_pg_url)
    try:
        clip = _job(kind="video")
        await a.create(clip)
        await _age(clean_pg_url, "a")  # A stalls past its lease and nobody sweeps it
        async with locker.connect() as held:
            await held.execute(sa.text(
                "SELECT 1 FROM compute_jobs WHERE id = :id FOR UPDATE"), {"id": clip.id})
            claim = asyncio.create_task(a.claim(clip.id))  # holds A's lease, waits on the job
            await _until(_waiting(clean_pg_url, "UPDATE compute_jobs"))
            adopt = asyncio.create_task(b.pending(limit=10, adopt_kinds=VIDEO))  # sees it expired
            await _until(_waiting(clean_pg_url, "INSERT INTO compute_job_lease"))
            await held.rollback()

        assert await claim
        assert await adopt == []
        assert await _owner(clean_pg_url, clip.id) == "a"
        assert await a.mark(clip.id, ComputeJobState.DONE, completed_at=NOW)
    finally:
        await a.aclose()
        await b.aclose()
        await locker.dispose()


async def test_a_peers_poll_never_waits_on_a_live_owners_lease(clean_pg_url):
    a = _store(clean_pg_url, "a")
    b = SqlComputeJobStore(create_sql_engine(
        clean_pg_url, session_settings={"lock_timeout": "2s"}), lease=JobLease(owner="b"))
    locker = create_sql_engine(clean_pg_url)
    try:
        clip = _job(kind="video")
        await a.create(clip)
        async with locker.connect() as held:  # A is mid-renewal
            await held.execute(sa.text(
                "SELECT 1 FROM compute_job_lease WHERE job_id = :id FOR UPDATE"), {"id": clip.id})
            assert await b.pending(limit=10, adopt_kinds=VIDEO) == []
            await held.rollback()
    finally:
        await a.aclose()
        await b.aclose()
        await locker.dispose()


async def test_one_owners_renewals_lock_leases_in_one_order(clean_pg_url):
    """The keeper and a delivery renew overlapping leases at once; taken in different orders,
    each would wait on the other."""
    a, locker = _store(clean_pg_url, "a"), create_sql_engine(clean_pg_url)
    try:
        low, high = sorted((_job(), _job()), key=lambda job: job.id)
        await a.create(high)  # so table order is not key order
        await a.create(low)
        lock = "SELECT 1 FROM compute_job_lease WHERE job_id = :id FOR UPDATE"
        async with locker.connect() as held:
            await held.execute(sa.text(lock), {"id": low.id})
            renewal = asyncio.create_task(a.renew())
            await _until(_waiting(clean_pg_url, "%compute_job_lease%"))
            await held.execute(sa.text(f"{lock} NOWAIT"), {"id": high.id})
            await held.rollback()
        assert await renewal == {low.id, high.id}
    finally:
        await a.aclose()
        await locker.dispose()


async def test_a_lease_filed_after_a_wait_runs_from_when_it_was_written(clean_pg_url):
    """The deferred filing's election may wait on its task row; the lease it then writes
    counts from that moment, not from when the transaction began."""
    a = _store(clean_pg_url, "a")
    engine, locker = create_sql_engine(clean_pg_url), create_sql_engine(clean_pg_url)
    tasks = SqlComputerTaskStore(engine, job_lease=JobLease(owner="a"))
    try:
        task = _computer_task()
        await tasks.enqueue(task)
        async with locker.connect() as held:
            await held.execute(sa.text(
                "SELECT 1 FROM computer_tasks WHERE id = :id FOR UPDATE"), {"id": task.id})
            filing = asyncio.create_task(
                deliver_computer_task(task, jobs=a, tasks=tasks, clock=lambda: NOW))
            await _until(_waiting(clean_pg_url, "UPDATE computer_tasks"))
            [(waited_until,)] = await _sql(clean_pg_url, "SELECT clock_timestamp()")
            await held.rollback()
        await filing

        [(until,)] = await _sql(clean_pg_url, "SELECT leased_until FROM compute_job_lease")
        assert until > waited_until + timedelta(seconds=a.lease.seconds)
    finally:
        await a.aclose()
        await engine.dispose()
        await locker.dispose()


async def test_a_durable_job_waits_for_its_live_owner_then_is_delivered_once(clean_pg_url):
    a, b, c = (_store(clean_pg_url, name) for name in ("a", "b", "c"))
    try:
        clip = _job(kind="video")
        await a.create(clip)
        backend, spoken = _succeeded(clip), []
        pollers = [_poller(s, backend, spoken, durable=VIDEO) for s in (b, c)]
        for poller in pollers:
            await poller.tick()
        assert spoken == []  # its owner lives

        await _age(clean_pg_url, "a")
        await asyncio.gather(*(poller.tick() for poller in pollers))

        assert len(spoken) == 1
        assert (await _row(clean_pg_url, clip.id)).state is ComputeJobState.DONE
    finally:
        for store in (a, b, c):
            await store.aclose()


async def test_a_job_is_left_until_it_has_ended(clean_pg_url):
    store = _store(clean_pg_url, "a")
    try:
        running, ended = _job(), _job()
        for job in (running, ended):
            await store.create(job)
        backend = _succeeded(ended)
        backend.set_result(job_id=running.backend_job_id, polls_before_done=99,
                           result=JobResult(status=JobStatus.SUCCEEDED))
        poller = _poller(store, backend, [])
        await poller.tick()
        assert await poller.left(ended.backend_job_id) is None
        for named in (running.backend_job_id, ""):
            assert await poller.left(named) == NOW + timedelta(seconds=1)
    finally:
        await store.aclose()


async def test_an_owner_that_stalled_past_its_lease_never_touches_what_a_peer_took(
    clean_pg_url,
):
    a, b = _store(clean_pg_url, "a"), _store(clean_pg_url, "b")
    try:
        job, clip = _job(), _job(kind="video")
        await a.create(job)
        await a.create(clip)
        await _age(clean_pg_url, "a")  # A stalls
        assert await _boot(b, VIDEO) == {job.id}
        assert [j.id for j in await b.pending(limit=10, adopt_kinds=VIDEO)] == [clip.id]

        spoken: list = []  # A resumes
        await _poller(a, _succeeded(job, clip), spoken, durable=VIDEO).tick()
        assert await a.renew() == set()
        assert not await a.claim(clip.id)
        assert not await a.set_checkpoint(clip.backend_job_id, {"done": ["x"]}, NOW)
        assert not await a.mark(job.id, ComputeJobState.DONE, completed_at=NOW)

        assert spoken == []
        row = await _row(clean_pg_url, job.id)
        assert (row.state, row.error) == (ComputeJobState.FAILED, LOST_PENDING)
        row = await _row(clean_pg_url, clip.id)
        assert (row.state, row.checkpoint) == (ComputeJobState.PENDING, None)
        assert await _owner(clean_pg_url, clip.id) == "b"
    finally:
        await a.aclose()
        await b.aclose()


async def test_an_owner_that_stalls_mid_delivery_stays_silent_for_a_job_a_peer_took(
    clean_pg_url,
):
    a, b = _store(clean_pg_url, "a"), _store(clean_pg_url, "b")
    told: list[set[UUID]] = []

    class _StallsAfterClaim(FakeBlobStore):
        """Keeping the result runs after A's claim: there A stalls past its lease and B's
        recovery tells the room."""

        async def put(self, *, data: bytes) -> str:
            await _age(clean_pg_url, "a")
            told.append(await _boot(b))
            return await super().put(data=data)

    try:
        job = _job()
        await a.create(job)
        spoken: list = []
        backend = _succeeded(job, media=b"clip", media_type="video/mp4")

        await _poller(a, backend, spoken, blobs=_StallsAfterClaim()).tick()

        assert told == [{job.id}]  # B told it once ...
        assert spoken == []  # ... and A does not tell it again
        row = await _row(clean_pg_url, job.id)
        assert (row.state, row.error) == (ComputeJobState.FAILED, LOST_FIRING)
    finally:
        await a.aclose()
        await b.aclose()


async def _cut_every_other_connection(url: str) -> None:
    await _sql(url, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND pid <> pg_backend_pid()")


async def test_a_cut_connection_leaves_the_owner_able_to_renew_poll_and_create(clean_pg_url):
    a, b = _store(clean_pg_url, "a"), _store(clean_pg_url, "b")
    try:
        first, second = _job(), _job()
        await a.create(first)
        await _cut_every_other_connection(clean_pg_url)

        with pytest.raises(sa.exc.DBAPIError):  # the pooled connection is gone: one call fails
            await a.renew()
        await a.create(second)
        assert await a.renew() == {first.id, second.id}
        assert {j.id for j in await a.pending(limit=10)} == {first.id, second.id}
        assert await _boot(b) == set()
    finally:
        await a.aclose()
        await b.aclose()


async def test_a_statement_cancelled_mid_flight_leaves_the_owner_able_to_renew_poll_and_create(
    clean_pg_url,
):
    engine = create_sql_engine(clean_pg_url)
    a = SqlComputeJobStore(engine, lease=JobLease(owner="a"))
    locker = create_sql_engine(clean_pg_url)
    try:
        first, second = _job(), _job()
        await a.create(first)
        async with locker.connect() as held:
            await held.execute(sa.text(
                "SELECT 1 FROM compute_job_lease WHERE job_id = :id FOR UPDATE"), {"id": first.id})
            renewal = asyncio.create_task(a.renew())
            await _until(_waiting(clean_pg_url, "%compute_job_lease%"))
            renewal.cancel()
            with pytest.raises(asyncio.CancelledError):
                await renewal
            await held.rollback()

        await a.create(second)
        assert await a.renew() == {first.id, second.id}
        assert {j.id for j in await a.pending(limit=10)} == {first.id, second.id}
        assert engine.sync_engine.pool.checkedout() == 0
    finally:
        await a.aclose()
        await locker.dispose()


def _computer_task() -> ComputerTask:
    return ComputerTask(
        id=uuid4(), scope="ab" * 16, kind="native", status="done", payload={"tool": "x"},
        origin={"platform": "signal", "conversation_id": "conv-1",
                "conversation_type": "group", "requester_person_id": "person-1"},
        created_at=NOW, updated_at=NOW,
    )


async def test_a_deferred_computer_delivery_is_filed_with_its_owners_lease(clean_pg_url):
    a, b = _store(clean_pg_url, "a"), _store(clean_pg_url, "b")
    tasks_engine = create_sql_engine(clean_pg_url)
    tasks = SqlComputerTaskStore(tasks_engine, job_lease=JobLease(owner="a"))
    try:
        task = _computer_task()
        await tasks.enqueue(task)
        await deliver_computer_task(task, jobs=a, tasks=tasks, clock=lambda: NOW)
        [filed] = await a.kind_since(kind="computer", since=NOW)

        assert await _owner(clean_pg_url, filed.id) == "a"
        assert await _boot(b) == set()
        await a.release()  # the filer stops
        assert await _boot(b) == {filed.id}
    finally:
        await a.aclose()
        await b.aclose()
        await tasks_engine.dispose()


def _refuse_lease_writes(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith("INSERT INTO compute_job_lease"):
        return "SELECT 1/0", parameters
    return statement, parameters


@pytest.mark.parametrize("path", ["create", "elect_delivery"])
async def test_a_job_whose_lease_cannot_be_written_is_not_written_either(clean_pg_url, path):
    engine = create_sql_engine(clean_pg_url)
    a = SqlComputeJobStore(engine, lease=JobLease(owner="a"))
    tasks = SqlComputerTaskStore(engine, job_lease=JobLease(owner="a"))
    task, job = _computer_task(), _job()
    try:
        await tasks.enqueue(task)
        sa.event.listen(engine.sync_engine, "before_cursor_execute", _refuse_lease_writes,
                        retval=True)
        with pytest.raises(sa.exc.DBAPIError):
            if path == "create":
                await a.create(job)
            else:
                await deliver_computer_task(task, jobs=a, tasks=tasks, clock=lambda: NOW)

        assert await _sql(clean_pg_url, "SELECT id FROM compute_jobs") == []
        assert (await tasks.get(task.id)).delivered_at is None
    finally:
        await a.aclose()


async def test_renewing_a_lease_adds_no_history_version(clean_pg_url):
    a = _store(clean_pg_url, "a")

    async def versions() -> int:
        return (await _sql(clean_pg_url, "SELECT count(*) FROM row_history"
                                         " WHERE table_name = 'compute_jobs'"))[0][0]

    try:
        job = _job()
        await a.create(job)
        before = await versions()
        for _ in range(3):
            assert await a.renew() == {job.id}
        assert await versions() == before
        assert await a.claim(job.id)
        assert await versions() == before + 1  # positive control: a state change is versioned
    finally:
        await a.aclose()


async def test_one_process_restart_recovers_and_delivers_as_before(clean_pg_url):
    """One process: its rows deliver; at a clean stop the keeper gives up its leases, so the next
    start sweeps memory-bound rows at once and its ticks adopt durable ones."""
    first = _store(clean_pg_url, "first")
    keeper = asyncio.create_task(keep_leases(
        store=first, metrics=Metrics(), clock=lambda: NOW, tell=lambda lost: None, seconds=60))
    lost, clip, done = _job(), _job(kind="video"), _job()
    for job in (lost, clip, done):
        await first.create(job)
    backend = _succeeded(done)
    backend.set_result(job_id=lost.backend_job_id, result=JobResult(status=JobStatus.RUNNING))
    spoken: list = []
    await _poller(first, backend, spoken).tick()
    assert len(spoken) == 1 and (await _row(clean_pg_url, done.id)).state is ComputeJobState.DONE
    keeper.cancel()  # a clean stop
    with pytest.raises(asyncio.CancelledError):
        await keeper
    await first.aclose()

    second = _store(clean_pg_url, "second")
    try:
        assert await _boot(second, VIDEO) == {lost.id}
        assert (await _row(clean_pg_url, lost.id)).error == LOST_PENDING
        backend.set_result(job_id=clip.backend_job_id,
                           result=JobResult(status=JobStatus.SUCCEEDED, summary="clip"))
        await _poller(second, backend, spoken, durable=VIDEO).tick()
        assert len(spoken) == 2  # the durable row is adopted and delivered once
        assert (await _row(clean_pg_url, clip.id)).state is ComputeJobState.DONE
    finally:
        await second.aclose()


async def test_rows_from_before_the_lease_table_are_recovered_at_the_first_start(
    before_the_drop_url,
):
    cfg = alembic_config(before_the_drop_url)
    command.downgrade(cfg, "0183_portal_operation")
    old = sa.create_engine(sync_url_for(before_the_drop_url))
    job = uuid4()
    try:
        with old.begin() as conn:
            assert not sa.inspect(conn).has_table("compute_job_lease")
            conn.execute(sa.text(
                "INSERT INTO compute_jobs (id, backend_job_id, task, platform, conversation_id,"
                " conversation_type, requester_person_id, kind, payload) VALUES (:id, 'h', 't',"
                " 'signal', 'conv-1', 'group', 'person-1', 'subagent', '{}')"), {"id": job})
    finally:
        old.dispose()
    command.upgrade(cfg, "head")
    b = _store(before_the_drop_url, "b")
    try:
        assert await _boot(b) == {job}
    finally:
        await b.aclose()
