"""`ComputeJobStore` over SQLAlchemy Core — the Nora Compute outbox's SQL
implementation. Each open job has an owning process and a lease in `compute_job_lease`, compared
on Postgres's clock: the owner renews it, and only a job whose lease expired, or that has none,
is recovered or adopted. Every write on an owned job first renews, and so locks, its lease.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ensure_utc_job,
    normalise_compute_job,
)
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.schema import COMPUTE_JOB_LEASE, COMPUTE_JOBS
from nora.infra.sql.schema_runtime import JOB_ENDED_AT
from nora.infra.sql.work_nudges import nudge_after_commit

#: Seconds a lease lasts unrenewed, so a crashed owner's jobs wait at most this long. The keeper
#: renews every quarter of it, so three missed renewals still leave a live owner its jobs.
LEASE_SECONDS = 60.0
RENEW_SECONDS = LEASE_SECONDS / 4

#: One owner per process: every store in a process shares its jobs.
PROCESS_OWNER = uuid4().hex

_OPEN = (ComputeJobState.PENDING.value, ComputeJobState.FIRING.value)
_ENDED = frozenset({ComputeJobState.DONE, ComputeJobState.FAILED, ComputeJobState.CANCELLED})
_LEASE = COMPUTE_JOB_LEASE.c


@dataclass(frozen=True)
class JobLease:
    """Who this store writes as the owner of the jobs it opens, and for how long a lease lasts."""

    owner: str = PROCESS_OWNER
    seconds: float = LEASE_SECONDS


def _until(lease: JobLease) -> Any:
    # The statement's time, not the transaction's: a lease written after an earlier statement
    # waited on a lock (the filing inside `elect_delivery`) would otherwise start before the wait.
    return sa.func.clock_timestamp() + sa.literal(timedelta(seconds=lease.seconds), sa.Interval)


def _row_to_job(r: Row[*tuple[Any, ...]]) -> ComputeJob:
    return normalise_compute_job(
        ComputeJob(
            id=r.id, backend_job_id=r.backend_job_id, task=r.task,
            artifact_id=r.artifact_id, platform=r.platform,
            conversation_id=r.conversation_id,
            conversation_type=r.conversation_type,
            requester_person_id=r.requester_person_id,
            created_at=r.created_at, state=ComputeJobState(r.state),
            completed_at=r.completed_at, result_url=r.result_url,
            result_summary=r.result_summary, error=r.error,
            task_sha256=r.task_sha256, context_sha256=r.context_sha256,
            kind=r.kind, tag_id=r.tag_id, failure_reason=r.failure_reason,
            payload=r.payload, result_report=r.result_report,
            result_document_ids=tuple(r.result_document_ids or ()), trace_id=r.trace_id,
            checkpoint=r.checkpoint, checkpoint_at=r.checkpoint_at,
        )
    )


def _job_values(job: ComputeJob) -> dict[str, Any]:
    """Share insert fields so deferred delivery can enqueue within its election transaction."""
    row = normalise_compute_job(job)
    return {
        "id": row.id, "backend_job_id": row.backend_job_id, "task": row.task,
        "artifact_id": row.artifact_id, "platform": row.platform,
        "conversation_id": row.conversation_id,
        "conversation_type": row.conversation_type,
        "requester_person_id": row.requester_person_id,
        "created_at": row.created_at, "state": row.state.value,
        "task_sha256": row.task_sha256, "context_sha256": row.context_sha256,
        "kind": row.kind, "tag_id": row.tag_id,
        "failure_reason": row.failure_reason,
        "payload": dict(row.payload), "result_report": row.result_report,
        "result_document_ids": (
            list(row.result_document_ids) if row.result_document_ids else None
        ),
        "trace_id": row.trace_id,
        "checkpoint": None if row.checkpoint is None else dict(row.checkpoint),
        "checkpoint_at": row.checkpoint_at,
    }


async def insert_owned(conn: AsyncConnection, job: ComputeJob, lease: JobLease) -> None:
    """Insert a job and, when it is open, its owner's lease in the caller's transaction, so no
    peer ever sees it without an owner."""
    values = _job_values(job)
    await conn.execute(sa.insert(COMPUTE_JOBS).values(**values))
    if values["state"] in _OPEN:
        await conn.execute(sa.insert(COMPUTE_JOB_LEASE).values(
            job_id=values["id"], owner=lease.owner, leased_until=_until(lease)))
        # Its result may be ready before its row is, and only the row is looked for.
        nudge_after_commit(conn, WorkKind.JOB_RESULT, values["backend_job_id"])


async def _hold(conn: AsyncConnection, lease: JobLease, *where: Any) -> set[UUID]:
    """Renew, and so lock, this owner's leases matching `where`; the ids still ours."""
    stmt = (
        sa.update(COMPUTE_JOB_LEASE).where(_LEASE.owner == lease.owner, *where)
        .values(leased_until=_until(lease)).returning(_LEASE.job_id)
    )
    return set((await conn.execute(stmt)).scalars())


class SqlComputeJobStore:
    """Satisfies `nora.domain.compute.ComputeJobStore`."""

    def __init__(self, engine: AsyncEngine, *, lease: JobLease | None = None) -> None:
        self._engine = engine
        self.lease = lease or JobLease()

    async def create(self, job: ComputeJob) -> None:
        async with self._engine.begin() as conn:
            await insert_owned(conn, job, self.lease)

    async def get(self, job_id: UUID) -> ComputeJob | None:
        stmt = sa.select(COMPUTE_JOBS).where(COMPUTE_JOBS.c.id == job_id)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        return None if row is None else _row_to_job(row)

    async def pending(
        self, *, limit: int, adopt_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        pending = COMPUTE_JOBS.c.state == ComputeJobState.PENDING.value
        mine = sa.exists().where(
            _LEASE.job_id == COMPUTE_JOBS.c.id, _LEASE.owner == self.lease.owner)
        stmt = (
            sa.select(COMPUTE_JOBS).where(pending, mine)
            .order_by(COMPUTE_JOBS.c.created_at.asc(), COMPUTE_JOBS.c.id.asc())
            .limit(limit)
        )
        async with self._engine.begin() as conn:
            if adopt_kinds:
                await conn.execute(self._adopt(pending, adopt_kinds))
            rows = (await conn.execute(stmt)).all()
        return [_row_to_job(r) for r in rows]

    def _adopt(self, pending: Any, kinds: frozenset[str]) -> Any:
        """Take free or expired leases of pending `kinds`; racing peers conflict on the key."""
        # Skipping live leases keeps a peer's poll from waiting on their owners' locks.
        live = sa.exists().where(
            _LEASE.job_id == COMPUTE_JOBS.c.id, _LEASE.leased_until >= sa.func.now())
        free = sa.select(
            COMPUTE_JOBS.c.id, sa.literal(self.lease.owner), _until(self.lease),
        ).where(pending, COMPUTE_JOBS.c.kind.in_(sorted(kinds)), ~live)
        stmt = pg.insert(COMPUTE_JOB_LEASE).from_select(["job_id", "owner", "leased_until"], free)
        return stmt.on_conflict_do_update(
            index_elements=[_LEASE.job_id],
            set_={"owner": stmt.excluded.owner, "leased_until": stmt.excluded.leased_until},
            where=_LEASE.leased_until < sa.func.now(),
        )

    async def job_open(self, backend_job_id: str = "") -> bool:
        named = COMPUTE_JOBS.c.backend_job_id == backend_job_id if backend_job_id else sa.true()
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.select(sa.exists().where(
                COMPUTE_JOBS.c.state.in_(_OPEN), named))))

    async def renew(self, job_ids: Collection[UUID] | None = None) -> set[UUID]:
        where = [_LEASE.job_id == COMPUTE_JOBS.c.id, COMPUTE_JOBS.c.state.in_(_OPEN)]
        if job_ids is not None:
            where.append(_LEASE.job_id.in_(list(job_ids)))
        # Lock in one order: the keeper and a delivery renew overlapping leases at once.
        mine = (
            sa.select(_LEASE.job_id).where(_LEASE.owner == self.lease.owner, *where)
            .order_by(_LEASE.job_id).with_for_update(of=COMPUTE_JOB_LEASE)
        )
        async with self._engine.begin() as conn:
            held = (await conn.execute(mine)).scalars().all()
            return await _hold(conn, self.lease, _LEASE.job_id.in_(held))

    async def release(self) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(COMPUTE_JOB_LEASE).where(_LEASE.owner == self.lease.owner))

    async def room_jobs(
        self, *, rooms: Collection[str], kind: str, since: datetime, limit: int,
        after: ComputeJob | None = None,
    ) -> list[ComputeJob]:
        place = sa.tuple_(COMPUTE_JOBS.c.created_at, COMPUTE_JOBS.c.id)
        # The time is what narrows it, by an index of its own beside the one of the open states.
        stmt = (
            sa.select(COMPUTE_JOBS)
            .where(
                (COMPUTE_JOBS.c.platform + ":" + COMPUTE_JOBS.c.conversation_id).in_(rooms),
                COMPUTE_JOBS.c.kind == kind,
                sa.or_(COMPUTE_JOBS.c.state.in_(_OPEN),
                       ensure_utc_job(since, field="since") <= JOB_ENDED_AT),
                sa.true() if after is None else place.op("<")(sa.tuple_(
                    sa.literal(after.created_at, sa.DateTime(timezone=True)),
                    sa.literal(after.id, pg.UUID(as_uuid=True)))),
            )
            .order_by(COMPUTE_JOBS.c.created_at.desc(), COMPUTE_JOBS.c.id.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_job(r) for r in rows]

    async def kind_since(self, *, kind: str, since: Any) -> list[ComputeJob]:
        # ponytail: no (kind, created_at) index; a day holds a handful of rows of any kind.
        stmt = (
            sa.select(COMPUTE_JOBS)
            .where(
                COMPUTE_JOBS.c.kind == kind,
                COMPUTE_JOBS.c.created_at >= ensure_utc_job(since, field="since"),
            )
            .order_by(COMPUTE_JOBS.c.created_at.asc(), COMPUTE_JOBS.c.id.asc())
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_row_to_job(r) for r in rows]

    async def set_checkpoint(self, backend_job_id: str, checkpoint: Any, at: Any) -> bool:
        # ponytail: matched by `backend_job_id` with no index; the table holds a handful of
        # rows a day and only pending ones are touched.
        stamp = ensure_utc_job(at, field="checkpoint_at")
        async with self._engine.begin() as conn:
            held = await _hold(
                conn, self.lease, _LEASE.job_id == COMPUTE_JOBS.c.id,
                COMPUTE_JOBS.c.backend_job_id == backend_job_id,
                COMPUTE_JOBS.c.state == ComputeJobState.PENDING.value)
            if not held:
                return False
            result = await conn.execute(
                sa.update(COMPUTE_JOBS)
                .where(COMPUTE_JOBS.c.id.in_(list(held)),
                       COMPUTE_JOBS.c.state == ComputeJobState.PENDING.value)
                .values(checkpoint=dict(checkpoint), checkpoint_at=stamp))
        return bool(result.rowcount)

    async def claim(self, job_id: UUID) -> bool:
        stmt = (
            sa.update(COMPUTE_JOBS)
            .where(
                COMPUTE_JOBS.c.id == job_id,
                COMPUTE_JOBS.c.state == ComputeJobState.PENDING.value,
            )
            .values(state=ComputeJobState.FIRING.value)
        )
        async with self._engine.begin() as conn:
            if not await _hold(conn, self.lease, _LEASE.job_id == job_id):
                return False
            result = await conn.execute(stmt)
        return bool(result.rowcount)

    async def mark(
        self, job_id: UUID, state: ComputeJobState, *,
        completed_at: Any = None, result_url: str | None = None,
        result_summary: str | None = None, error: str | None = None,
        failure_reason: str | None = None, result_report: str | None = None,
        result_document_ids: tuple[str, ...] | None = None,
        trace_id: str | None = None,
        checkpoint: Any = None, checkpoint_at: Any = None,
    ) -> bool:
        values: dict[str, Any] = {"state": state.value}
        if completed_at is not None:
            values["completed_at"] = ensure_utc_job(completed_at, field="completed_at")
        if result_url is not None:
            values["result_url"] = result_url
        if result_summary is not None:
            values["result_summary"] = result_summary
        if error is not None:
            values["error"] = error
        if failure_reason is not None:
            values["failure_reason"] = failure_reason
        if result_report is not None:
            values["result_report"] = result_report
        if result_document_ids:
            values["result_document_ids"] = list(result_document_ids)
        if trace_id is not None:
            values["trace_id"] = trace_id
        if checkpoint is not None:
            values["checkpoint"] = dict(checkpoint)
            if checkpoint_at is not None:
                values["checkpoint_at"] = ensure_utc_job(checkpoint_at, field="checkpoint_at")
        stmt = sa.update(COMPUTE_JOBS).where(COMPUTE_JOBS.c.id == job_id).values(**values)
        async with self._engine.begin() as conn:
            if not await _hold(conn, self.lease, _LEASE.job_id == job_id):
                return False
            result = await conn.execute(stmt)
            if state in _ENDED:
                await conn.execute(sa.delete(COMPUTE_JOB_LEASE).where(_LEASE.job_id == job_id))
        return bool(result.rowcount)

    async def sweep_firing(self, *, now: Any) -> list[ComputeJob]:
        return await self._sweep(
            ComputeJobState.FIRING, now, "swept at boot: process crashed mid-delivery", "lost",
        )

    async def sweep_pending(
        self, *, now: Any, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        return await self._sweep(
            ComputeJobState.PENDING, now,
            "swept at boot: lost track of this job across a restart", "lost",
            keep_kinds=keep_kinds,
        )

    async def _sweep(
        self, state: ComputeJobState, now: Any, error: str, reason: str,
        *, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        where = [COMPUTE_JOBS.c.state == state.value]
        if keep_kinds:
            where.append(COMPUTE_JOBS.c.kind.notin_(sorted(keep_kinds)))
        where.append(~sa.exists().where(_LEASE.job_id == COMPUTE_JOBS.c.id))
        stmt = (
            sa.update(COMPUTE_JOBS)
            .where(*where)
            .values(
                state=ComputeJobState.FAILED.value,
                completed_at=ensure_utc_job(now, field="now"),
                error=error, failure_reason=reason,
            )
        )
        # Return rows before terminal state hides pending requests because recovery must
        # identify each requester.
        async with self._engine.begin() as conn:
            # Deleting an expired lease waits on its owner's lock and re-checks the expiry, so a
            # renewal that commits first keeps the job.
            await conn.execute(
                sa.delete(COMPUTE_JOB_LEASE).where(_LEASE.leased_until < sa.func.now()))
            rows = (await conn.execute(stmt.returning(*COMPUTE_JOBS.c))).all()
        return [_row_to_job(r) for r in rows]

    async def aclose(self) -> None:
        await self._engine.dispose()
