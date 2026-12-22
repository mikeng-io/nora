"""Two Nora processes on one Postgres never fail each other's live compute jobs.

Each `SqlComputeJobStore` stands for one process: it owns the open rows it writes through a
session advisory lock, and a peer's boot recovery and ticks act only on rows whose lock they
hold or can take. One case runs the owner as a real OS process and kills it; others end an
owner by closing its store, or cut its lock connection from the server.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.app.compute_poller import ComputeJobPoller, recover
from nora.app.computer_queue import deliver_computer_task
from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.computer_tasks import ComputerTask
from nora.domain.ports import JobResult, JobStatus
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.compute_jobs import OWNER_NS, SqlComputeJobStore
from nora.infra.sql.computer_tasks import SqlComputerTaskStore
from nora.infra.sql.engine import create_sql_engine
from nora.obs.metrics import Metrics
from nora.policy import permissive_policy
from nora.testing import FakeBlobStore, FakeComputeBackend, FakeMediaObjectStore

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
LOST_PENDING = "swept at boot: lost track of this job across a restart"
LOST_FIRING = "swept at boot: process crashed mid-delivery"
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


def _store(url: str, **kwargs) -> SqlComputeJobStore:
    return SqlComputeJobStore(create_sql_engine(url), **kwargs)


async def _row(url: str, job_id: UUID) -> ComputeJob:
    reader = _store(url)
    try:
        row = await reader.get(job_id)
    finally:
        await reader.aclose()
    assert row is not None
    return row


async def _holder(url: str, job_id: UUID) -> int | None:
    """The backend pid holding a row's owner lock, or None when it is free."""
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(sa.text(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted"
                " AND objsubid = 2 AND classid = hashtext(:ns)::oid"
                " AND objid = hashtext(:k)::oid"), {"ns": OWNER_NS, "k": str(job_id)},
            )).scalar_one_or_none()
    finally:
        await engine.dispose()


async def _owner_locks(url: str) -> int:
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(sa.text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
                " AND objsubid = 2 AND classid = hashtext(:ns)::oid"), {"ns": OWNER_NS},
            )).scalar_one()
    finally:
        await engine.dispose()


async def _terminate(url: str, pid: int) -> None:
    """Cut one connection from the server, as a database closing it would."""
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    finally:
        await engine.dispose()


async def _until(check, *, seconds: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not await check():
        assert loop.time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.02)


async def _boot(store: SqlComputeJobStore, durable: frozenset[str] = frozenset()) -> set[UUID]:
    swept = await recover(store=store, metrics=Metrics(), now=NOW, durable_kinds=durable)
    return {job.id for job in swept}


def _poller(store, backend, spoken: list, blobs=None, durable=frozenset()) -> ComputeJobPoller:
    async def speak(occasion):
        spoken.append(occasion)
        return "sent"

    return ComputeJobPoller(
        policy=permissive_policy(), store=store, speak=speak, durable_kinds=durable,
        backends={"subagent": backend, **dict.fromkeys(durable, backend)},
        slots=ConversationSlots(maxlen=16, spawn=lambda coro: None), metrics=Metrics(),
        tick_seconds=1.0, clock=lambda: NOW,
        blobs=blobs, media=FakeMediaObjectStore() if blobs is not None else None,
    )


async def test_boot_recovery_leaves_a_live_peers_jobs_alone_and_sweeps_an_ownerless_one(
    clean_pg_url,
):
    a, b, gone = _store(clean_pg_url), _store(clean_pg_url), _store(clean_pg_url)
    try:
        running, delivering, orphan = _job(), _job(), _job()
        await a.create(running)
        await a.create(delivering)
        assert await a.claim(delivering.id)
        await gone.create(orphan)
        await gone.aclose()  # its process is gone: the lock is free

        assert await _boot(b) == {orphan.id}
        assert (await _row(clean_pg_url, running.id)).state is ComputeJobState.PENDING
        assert (await _row(clean_pg_url, delivering.id)).state is ComputeJobState.FIRING
    finally:
        await a.aclose()
        await b.aclose()


async def test_a_tick_neither_delivers_nor_fails_a_peers_in_memory_job(clean_pg_url):
    a, b = _store(clean_pg_url), _store(clean_pg_url)
    try:
        peers, own = _job(), _job()
        await a.create(peers)
        await b.create(own)
        backend = FakeComputeBackend()  # knows only B's handle; A's answers "unknown job_id"
        backend.set_result(
            job_id=own.backend_job_id,
            result=JobResult(status=JobStatus.SUCCEEDED, summary="ok"),
        )
        spoken: list = []

        await _poller(b, backend, spoken).tick()

        assert len(spoken) == 1
        assert (await _row(clean_pg_url, own.id)).state is ComputeJobState.DONE
        assert (await _row(clean_pg_url, peers.id)).state is ComputeJobState.PENDING
    finally:
        await a.aclose()
        await b.aclose()


_OWNER_PROCESS = """
import asyncio, sys
from nora.domain.compute import ComputeJobState
from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.engine import create_sql_engine
from tests.infra.test_compute_job_ownership import _job

async def main(url):
    store = SqlComputeJobStore(create_sql_engine(url))
    jobs = [_job(), _job(state=ComputeJobState.FIRING), _job(kind="video")]
    for job in jobs:
        await store.create(job)
    print(" ".join(str(job.id) for job in jobs), flush=True)
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)

asyncio.run(main(sys.argv[1]))
"""


async def test_a_killed_owner_process_is_recovered_at_the_next_boot_as_before(clean_pg_url):
    owner = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _OWNER_PROCESS, clean_pg_url, cwd=ROOT,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    b = _store(clean_pg_url)
    try:
        assert owner.stdout is not None
        line = (await owner.stdout.readline()).decode()
        pending, firing, video = (UUID(part) for part in line.split())

        assert await _boot(b, frozenset({"video"})) == set()

        os.kill(owner.pid, signal.SIGKILL)  # no clean shutdown
        await owner.wait()

        async def freed() -> bool:
            return await _holder(clean_pg_url, firing) is None

        await _until(freed)
        assert await _boot(b, frozenset({"video"})) == {pending, firing}
        for job_id, error in ((pending, LOST_PENDING), (firing, LOST_FIRING)):
            row = await _row(clean_pg_url, job_id)
            assert (row.state, row.error, row.failure_reason) == (
                ComputeJobState.FAILED, error, "lost")
        assert [j.id for j in await b.pending(limit=10, adopt_kinds=frozenset({"video"}))] == [
            video]  # the durable row is adopted, not lost
    finally:
        if owner.returncode is None:
            owner.kill()
            await owner.wait()
        await b.aclose()


async def test_a_durable_row_waits_for_its_live_owner_then_one_process_adopts_it(clean_pg_url):
    a, b, c = _store(clean_pg_url), _store(clean_pg_url), _store(clean_pg_url)
    durable = frozenset({"video"})
    try:
        clip = _job(kind="video")
        await a.create(clip)
        assert await b.pending(limit=10, adopt_kinds=durable) == []

        await a.aclose()  # the owner dies
        picked = await asyncio.gather(
            b.pending(limit=10, adopt_kinds=durable), c.pending(limit=10, adopt_kinds=durable),
        )

        assert sorted(len(p) for p in picked) == [0, 1]
        adopter = b if picked[0] else c
        assert [await s.claim(clip.id) for s in (adopter, b if adopter is c else c)] == [
            True, False]
    finally:
        for store in (a, b, c):
            await store.aclose()


async def test_an_owner_whose_lock_connection_is_cut_takes_its_locks_again(clean_pg_url):
    a, b = _store(clean_pg_url), _store(clean_pg_url)
    try:
        job = _job()
        await a.create(job)
        await _terminate(clean_pg_url, await _holder(clean_pg_url, job.id))

        assert [j.id for j in await a.pending(limit=10)] == [job.id]  # noticed, taken again
        assert await _boot(b) == set()
    finally:
        await a.aclose()
        await b.aclose()


async def test_a_job_a_peer_recovered_while_the_owner_was_cut_off_is_told_once(clean_pg_url):
    a, b = _store(clean_pg_url), _store(clean_pg_url)
    told: list[set[UUID]] = []

    class _CutOffMidDelivery(FakeBlobStore):
        """Keeping the result runs after A's claim: there A's lock connection is cut and B
        boots, telling the room."""

        async def put(self, *, data: bytes) -> str:
            await _terminate(clean_pg_url, await _holder(clean_pg_url, job.id))
            told.append(await _boot(b))
            return await super().put(data=data)

    try:
        job = _job()
        await a.create(job)
        backend = FakeComputeBackend()
        backend.set_result(job_id=job.backend_job_id, result=JobResult(
            status=JobStatus.SUCCEEDED, summary="ok", media=b"clip", media_type="video/mp4"))
        spoken: list = []

        await _poller(a, backend, spoken, blobs=_CutOffMidDelivery()).tick()

        assert told == [{job.id}]  # B's boot told it once ...
        assert spoken == []  # ... and A does not tell it again
        row = await _row(clean_pg_url, job.id)
        assert (row.state, row.error) == (ComputeJobState.FAILED, LOST_FIRING)
    finally:
        await a.aclose()
        await b.aclose()


async def test_a_lock_taken_again_on_a_row_a_peer_swept_is_given_up(clean_pg_url):
    a, b = _store(clean_pg_url), _store(clean_pg_url)
    try:
        job, unwritten = _job(), uuid4()
        await a.create(job)
        await a.hold(unwritten)  # held before its insert, like a filing mid-election
        await _terminate(clean_pg_url, await _holder(clean_pg_url, job.id))
        assert await _boot(b) == {job.id}  # B swept it and freed its lock

        assert await a.pending(limit=10) == []  # A reconnects and takes the free lock again ...

        assert await _holder(clean_pg_url, job.id) is None  # ... then gives it up
        assert await _holder(clean_pg_url, unwritten) is not None
    finally:
        await a.aclose()
        await b.aclose()
    assert await _owner_locks(clean_pg_url) == 0


async def test_a_durable_row_that_ended_before_its_lock_was_taken_is_given_up(clean_pg_url):
    owner = _store(clean_pg_url)
    clip = _job(kind="video")

    class _EndsFirst(SqlComputeJobStore):
        """The live owner ends the row between this store's read and its lock."""

        async def _take(self, job_id):
            if job_id == clip.id and await owner.claim(job_id):
                await owner.mark(job_id, ComputeJobState.DONE, completed_at=NOW)
            return await super()._take(job_id)

    adopter = _EndsFirst(create_sql_engine(clean_pg_url))
    try:
        await owner.create(clip)

        assert await adopter.pending(limit=10, adopt_kinds=frozenset({"video"})) == []
        assert await _owner_locks(clean_pg_url) == 0
    finally:
        await owner.aclose()
        await adopter.aclose()


async def test_a_refused_lock_leaves_no_owner_connection_open(clean_pg_url):
    a, engine = _store(clean_pg_url), create_sql_engine(clean_pg_url)
    b = SqlComputeJobStore(engine)
    try:
        clip = _job(kind="video")
        await a.create(clip)

        assert await b.pending(limit=10, adopt_kinds=frozenset({"video"})) == []
        assert await _boot(b, frozenset()) == set()
        with pytest.raises(RuntimeError):
            await b.hold(clip.id)

        assert engine.sync_engine.pool.checkedout() == 0  # no lock held, no session kept
    finally:
        await a.aclose()
        await b.aclose()


async def test_a_statement_error_on_the_owner_connection_keeps_its_locks(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    a, b = SqlComputeJobStore(engine), _store(clean_pg_url)
    broken: list[str] = []

    def fail_once(conn, cursor, statement, parameters, context, executemany):
        if statement == "SELECT true" and not broken:
            broken.append(statement)
            return "SELECT 1/0", parameters  # a real error on a live session
        return statement, parameters

    try:
        job = _job()
        await a.create(job)
        owner = await _holder(clean_pg_url, job.id)
        sa.event.listen(engine.sync_engine, "before_cursor_execute", fail_once, retval=True)
        with pytest.raises(sa.exc.DBAPIError):
            await a.pending(limit=10)

        assert await _holder(clean_pg_url, job.id) == owner
        assert [j.id for j in await a.pending(limit=10)] == [job.id]
        assert await _boot(b) == set()
    finally:
        await a.aclose()
        await b.aclose()


async def test_the_last_release_ends_the_owner_session(clean_pg_url):
    a = _store(clean_pg_url)
    try:
        job = _job()
        await a.create(job)
        owner = await _holder(clean_pg_url, job.id)
        assert await a.claim(job.id)
        await a.mark(job.id, ComputeJobState.DONE, completed_at=NOW)
        engine = create_sql_engine(clean_pg_url)

        async def ended() -> bool:
            async with engine.connect() as conn:
                return not (await conn.execute(sa.text(
                    "SELECT 1 FROM pg_stat_activity WHERE pid = :pid"), {"pid": owner},
                )).first()

        try:
            await _until(ended)  # ended, not parked in the pool
        finally:
            await engine.dispose()
    finally:
        await a.aclose()


async def test_a_filing_cancelled_after_its_election_committed_keeps_its_owner(clean_pg_url):
    a, b = _store(clean_pg_url), _store(clean_pg_url)
    tasks_engine = create_sql_engine(clean_pg_url)

    class _CancelledAfterCommit(SqlComputerTaskStore):
        async def elect_delivery(self, task_id, *, now, job=None):
            await super().elect_delivery(task_id, now=now, job=job)
            raise asyncio.CancelledError

    task = ComputerTask(
        id=uuid4(), scope="ab" * 16, kind="native", status="done", payload={"tool": "x"},
        origin={"platform": "signal", "conversation_id": "conv-1",
                "conversation_type": "group", "requester_person_id": "person-1"},
        created_at=NOW, updated_at=NOW,
    )
    try:
        await SqlComputerTaskStore(tasks_engine).enqueue(task)
        with pytest.raises(asyncio.CancelledError):
            await deliver_computer_task(
                task, jobs=a, tasks=_CancelledAfterCommit(tasks_engine), clock=lambda: NOW)
        [filed] = await a.kind_since(kind="computer", since=NOW)

        assert await _holder(clean_pg_url, filed.id) is not None
        assert await _boot(b) == set()
    finally:
        await a.aclose()
        await b.aclose()
        await tasks_engine.dispose()


async def test_the_keepalive_retakes_a_cut_lock_and_stops_with_the_last_lock(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    a, b = SqlComputeJobStore(engine, keepalive_seconds=0.01), _store(clean_pg_url)
    beats: list[str] = []

    def count(conn, cursor, statement, *_):
        if statement == "SELECT true":
            beats.append(statement)

    sa.event.listen(engine.sync_engine, "before_cursor_execute", count)
    try:
        job = _job()
        await a.create(job)
        first = await _holder(clean_pg_url, job.id)
        await _terminate(clean_pg_url, first)

        async def retaken() -> bool:
            return await _holder(clean_pg_url, job.id) not in (None, first)

        await _until(retaken)  # no call on A: the keepalive noticed and took it again
        assert await _boot(b) == set()

        assert await a.claim(job.id)
        await a.mark(job.id, ComputeJobState.DONE, completed_at=NOW)  # the last lock goes
        settled = len(beats)
        await asyncio.sleep(0.2)  # twenty beats' worth
        assert len(beats) == settled
    finally:
        await a.aclose()
        await b.aclose()


async def test_a_deferred_computer_delivery_is_owned_by_the_process_that_filed_it(clean_pg_url):
    a, b = _store(clean_pg_url), _store(clean_pg_url)
    tasks_engine = create_sql_engine(clean_pg_url)
    tasks = SqlComputerTaskStore(tasks_engine)

    class _Refusing(SqlComputerTaskStore):
        async def elect_delivery(self, task_id, *, now, job=None):
            raise RuntimeError("store down")

    task = ComputerTask(
        id=uuid4(), scope="ab" * 16, kind="native", status="done", payload={"tool": "x"},
        origin={"platform": "signal", "conversation_id": "conv-1",
                "conversation_type": "group", "requester_person_id": "person-1"},
        created_at=NOW, updated_at=NOW,
    )
    try:
        await tasks.enqueue(task)
        with pytest.raises(RuntimeError):  # a failed election files nothing and holds nothing
            await deliver_computer_task(
                task, jobs=a, tasks=_Refusing(tasks_engine), clock=lambda: NOW)
        assert await _owner_locks(clean_pg_url) == 0
        await deliver_computer_task(task, jobs=a, tasks=tasks, clock=lambda: NOW)
        filed = await a.kind_since(kind="computer", since=NOW)
        assert [j.backend_job_id for j in filed] == [str(task.id)]

        assert await _boot(b) == set()
        await a.aclose()  # the filer dies
        assert await _boot(b) == {filed[0].id}
    finally:
        await a.aclose()
        await b.aclose()
        await tasks_engine.dispose()


async def test_one_process_restart_recovers_and_delivers_as_before(clean_pg_url):
    """One process: its rows deliver; after it dies a new boot sweeps memory-bound rows and
    keeps durable ones, which its ticks then adopt."""
    first = _store(clean_pg_url)
    lost, clip, done = _job(), _job(kind="video"), _job()
    for job in (lost, clip, done):
        await first.create(job)
    backend = FakeComputeBackend()
    backend.set_result(job_id=done.backend_job_id,
                       result=JobResult(status=JobStatus.SUCCEEDED, summary="ok"))
    backend.set_result(job_id=lost.backend_job_id, result=JobResult(status=JobStatus.RUNNING))
    spoken: list = []
    await _poller(first, backend, spoken).tick()
    assert len(spoken) == 1 and (await _row(clean_pg_url, done.id)).state is ComputeJobState.DONE
    await first.aclose()

    second = _store(clean_pg_url)
    try:
        assert await _boot(second, frozenset({"video"})) == {lost.id}
        assert (await _row(clean_pg_url, lost.id)).error == LOST_PENDING
        backend.set_result(job_id=clip.backend_job_id,
                           result=JobResult(status=JobStatus.SUCCEEDED, summary="clip"))
        await _poller(second, backend, spoken, durable=frozenset({"video"})).tick()
        assert len(spoken) == 2  # the durable row is adopted and delivered once
        assert (await _row(clean_pg_url, clip.id)).state is ComputeJobState.DONE
    finally:
        await second.aclose()
