"""`ComputeJobStore` over SQLAlchemy Core — the Nora Compute outbox's SQL
implementation. Shaped like `nora.infra.sql.reminders`, minus everything
recurrence-related: a compute job never repeats.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ensure_utc_job,
    normalise_compute_job,
)
from nora.infra.sql.schema import COMPUTE_JOBS

log = logging.getLogger("nora.infra.sql.compute_jobs")

#: The first key of a row's owner lock (two-int form: this namespace, the row id). A hash
#: collision only makes a free row look owned, so it waits for a later sweep.
OWNER_NS = "nora.compute_job.owner"
_TRY = sa.text("SELECT pg_try_advisory_lock(hashtext(:ns), hashtext(:k))")
_UNLOCK = sa.text("SELECT pg_advisory_unlock(hashtext(:ns), hashtext(:k))")
_LIVE = sa.text("SELECT true")
#: While any lock is held its connection runs a query this often, so no server closes it as
#: idle; with none held it runs nothing.
KEEPALIVE_SECONDS = 60.0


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


class SqlComputeJobStore:
    """Satisfies `nora.domain.compute.ComputeJobStore`. The store that writes an open row owns it
    while it lives: one session advisory lock per row, all on one connection, taken before the
    row is visible and released when it ends. Postgres frees them when the process dies, so a
    free lock means no live owner; sweeps and ticks act only on rows held here or taken."""

    def __init__(
        self, engine: AsyncEngine, *, keepalive_seconds: float = KEEPALIVE_SECONDS,
    ) -> None:
        self._engine = engine
        self._owner: AsyncConnection | None = None
        self._held: set[UUID] = set()
        # One statement at a time on the owner connection.
        self._owner_turn = asyncio.Lock()
        self._keepalive_seconds = keepalive_seconds
        self._keepalive: asyncio.Task[None] | None = None

    async def _turn(self, step: Callable[[], Awaitable[bool]]) -> bool:
        """One step on the owner connection; it stays open only while a lock is held."""
        async with self._owner_turn:
            try:
                return await step()
            finally:
                if not self._held:
                    await self._close_owner()

    async def _run(self, stmt: sa.TextClause, job_id: UUID | None = None) -> bool:
        # A dropped owner connection lost its locks: reconnect, take each held row again, retry
        # once. Any other error leaves the session and its locks as they are, and is raised.
        params = {"ns": OWNER_NS, "k": str(job_id)}
        try:
            return bool((await (await self._owner_conn()).execute(stmt, params)).scalar())
        except (sa.exc.DBAPIError, OSError) as exc:
            if isinstance(exc, sa.exc.DBAPIError) and not exc.connection_invalidated:
                raise
            log.warning("compute job owner connection lost; taking its locks again")
            await self._reconnect()
            return bool((await (await self._owner_conn()).execute(stmt, params)).scalar())

    async def _owner_conn(self) -> AsyncConnection:
        if self._owner is None:
            conn = await self._engine.connect()
            # Autocommit: a session lock outlives no transaction, and none is left idle open.
            self._owner = await conn.execution_options(isolation_level="AUTOCOMMIT")
        return self._owner

    async def _reconnect(self) -> None:
        # A row not taken again was taken meanwhile (a peer's boot swept it): no longer this
        # store's; the claim guard and `owned` keep it from being told a second time.
        await self._close_owner()
        conn = await self._owner_conn()
        for job_id in list(self._held):
            params = {"ns": OWNER_NS, "k": str(job_id)}
            if not (await conn.execute(_TRY, params)).scalar():
                self._held.discard(job_id)
                log.error("compute job %s: owner lock taken by another process", job_id)

    async def _close_owner(self) -> None:
        """End the owner session: invalidated, never returned to the pool with locks on it."""
        old, self._owner = self._owner, None
        if old is not None:
            with contextlib.suppress(Exception):
                await old.invalidate()
            with contextlib.suppress(Exception):
                await old.close()

    async def _take(self, job_id: UUID) -> bool:
        """This store holds the row: already, or by taking its free lock now."""
        async def take() -> bool:
            if job_id not in self._held and await self._run(_TRY, job_id):
                self._held.add(job_id)
            return job_id in self._held

        if not await self._turn(take):
            return False
        if self._keepalive is None or self._keepalive.done():
            self._keepalive = asyncio.create_task(self._keep_alive())
        return True

    async def _keep_alive(self) -> None:
        # Beat while a lock is held, so a lost connection is noticed and its locks taken
        # again; ends with the last lock, so an idle database can sleep.
        while self._held:
            await asyncio.sleep(self._keepalive_seconds)
            if self._held:
                try:
                    await self._turn(lambda: self._run(_LIVE))
                except Exception:  # the database is away; the next beat retries
                    log.exception("compute job owner keepalive failed")

    async def _prove(self) -> None:
        """Prove the owner connection, or take its locks again, before acting on a held row."""
        if self._held:
            await self._turn(lambda: self._run(_LIVE))

    async def hold(self, job_id: UUID) -> None:
        if not await self._take(job_id):
            raise RuntimeError(f"compute job {job_id}: another process holds its owner lock")

    async def release(self, job_id: UUID) -> None:
        # A written row keeps its owner. A check that fails or is cancelled keeps the lock:
        # a stray hold beats an open row with no owner.
        if job_id in self._held and await self.get(job_id) is None:
            await self._release(job_id)

    async def _release(self, job_id: UUID) -> None:
        async def unlock() -> bool:
            if job_id in self._held:
                self._held.discard(job_id)
                if self._owner is not None:
                    await self._owner.execute(_UNLOCK, {"ns": OWNER_NS, "k": str(job_id)})
            return True

        with contextlib.suppress(sa.exc.DBAPIError, OSError):  # a dead session freed it
            await self._turn(unlock)

    async def create(self, job: ComputeJob) -> None:
        open_row = job.state in (ComputeJobState.PENDING, ComputeJobState.FIRING)
        if open_row:
            await self.hold(job.id)
        try:
            async with self._engine.begin() as conn:
                await conn.execute(sa.insert(COMPUTE_JOBS).values(**_job_values(job)))
        except BaseException:
            if open_row:
                await self.release(job.id)
            raise

    async def get(self, job_id: UUID) -> ComputeJob | None:
        stmt = sa.select(COMPUTE_JOBS).where(COMPUTE_JOBS.c.id == job_id)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        return None if row is None else _row_to_job(row)

    async def pending(
        self, *, limit: int, adopt_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        await self._prove()
        mine = [COMPUTE_JOBS.c.id.in_(sorted(self._held, key=str))] if self._held else []
        if adopt_kinds:
            mine.append(COMPUTE_JOBS.c.kind.in_(sorted(adopt_kinds)))
        if not mine:
            return []
        # ponytail: a peer's live durable rows fill `limit` before being dropped below; a
        # handful a day.
        stmt = (
            sa.select(COMPUTE_JOBS)
            .where(COMPUTE_JOBS.c.state == ComputeJobState.PENDING.value, sa.or_(*mine))
            .order_by(COMPUTE_JOBS.c.created_at.asc(), COMPUTE_JOBS.c.id.asc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        taken = [job for job in map(_row_to_job, rows) if await self._take(job.id)]
        await self._release_ended()
        return [job for job in taken if job.id in self._held]

    async def _release_ended(self) -> None:
        """Give up held rows that already ended; one held before its insert has no row and stays."""
        if not self._held:
            return
        stmt = sa.select(COMPUTE_JOBS.c.id).where(
            COMPUTE_JOBS.c.id.in_(sorted(self._held, key=str)),
            COMPUTE_JOBS.c.state.notin_(
                (ComputeJobState.PENDING.value, ComputeJobState.FIRING.value)),
        )
        async with self._engine.connect() as conn:
            ended = (await conn.execute(stmt)).scalars().all()
        for job_id in ended:
            await self._release(job_id)

    async def owned(self, job_ids: list[UUID]) -> set[UUID]:
        await self._prove()
        mine = [job_id for job_id in job_ids if job_id in self._held]
        if not mine:
            return set()
        stmt = sa.select(COMPUTE_JOBS.c.id).where(
            COMPUTE_JOBS.c.id.in_(mine), COMPUTE_JOBS.c.state == ComputeJobState.FIRING.value,
        )
        async with self._engine.connect() as conn:
            return set((await conn.execute(stmt)).scalars().all())

    async def room_jobs(
        self, *, platform: str, conversation_id: str, kind: str, limit: int,
    ) -> list[ComputeJob]:
        # ponytail: no (platform, conversation_id) index; the table holds a handful of rows a
        # day. Add one if `subagent_list` ever shows up in a slow-query read-back.
        stmt = (
            sa.select(COMPUTE_JOBS)
            .where(
                COMPUTE_JOBS.c.platform == platform,
                COMPUTE_JOBS.c.conversation_id == conversation_id,
                COMPUTE_JOBS.c.kind == kind,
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
        stmt = (
            sa.update(COMPUTE_JOBS)
            .where(
                COMPUTE_JOBS.c.backend_job_id == backend_job_id,
                COMPUTE_JOBS.c.state == ComputeJobState.PENDING.value,
            )
            .values(
                checkpoint=dict(checkpoint),
                checkpoint_at=ensure_utc_job(at, field="checkpoint_at"),
            )
        )
        async with self._engine.begin() as conn:
            result = await conn.execute(stmt)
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
            result = await conn.execute(stmt)
        await self._release(job_id)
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
        stamp = ensure_utc_job(now, field="now")
        async with self._engine.connect() as conn:
            ids = (await conn.execute(sa.select(COMPUTE_JOBS.c.id).where(*where))).scalars().all()
        # A row whose owner lives keeps its lock and is left alone.
        taken = [job_id for job_id in ids if await self._take(job_id)]
        if not taken:
            return []
        stmt = (
            sa.update(COMPUTE_JOBS)
            .where(*where, COMPUTE_JOBS.c.id.in_(taken))
            .values(
                state=ComputeJobState.FAILED.value, completed_at=stamp,
                error=error, failure_reason=reason,
            )
        )
        try:
            # Return rows before terminal state hides pending requests because recovery must
            # identify each requester.
            async with self._engine.begin() as conn:
                rows = (await conn.execute(stmt.returning(*COMPUTE_JOBS.c))).all()
        finally:
            for job_id in taken:
                await self._release(job_id)
        return [_row_to_job(r) for r in rows]

    async def aclose(self) -> None:
        if self._keepalive is not None:
            self._keepalive.cancel()
            await asyncio.gather(self._keepalive, return_exceptions=True)
        self._held = set()
        await self._close_owner()
        await self._engine.dispose()
