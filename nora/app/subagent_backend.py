"""Run jobs as process-local tasks. A restart loses the worker, so boot recovery fails the row and
the room is told. `launch` never raises: a bad brief or unknown requester is an already failed
job."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from nora.agent.subagent_progress import SubagentProgress
from nora.app.subagent_runner import REASON_TEXT, SubagentOutcome, SubagentRunner
from nora.domain.checkpoint import Checkpoint
from nora.domain.compute import ComputeJobStore
from nora.domain.lineage import room_key
from nora.domain.ports import JobResult, JobStatus, LaunchRequest
from nora.domain.work_nudges import WorkKind, WorkNudges, send_nudge
from nora.memory import Act, ActAuthority, ActEnvelope, ActInvocation, Outcome, declare_act
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.app.subagent_backend")

#: How long a finished job stays in memory. The poller reads a result on its next tick and
#: writes it to the row, which is what `subagent_read` serves afterwards, so this only has to
#: outlast a few ticks.
FINISHED_TTL_SECONDS = 3600.0


@dataclass
class _Job:
    id: str
    request: LaunchRequest
    started_at: datetime
    progress: SubagentProgress = field(default_factory=SubagentProgress)
    task: asyncio.Task[None] | None = None
    outcome: SubagentOutcome | None = None
    cancelled: bool = False
    finished_at: datetime | None = None
    # The queue segment this job holds, when it was admitted through the
    # scoped computer's FIFO: `cancel` drains it there first.
    segment_id: uuid.UUID | None = None
    act: Act | None = None


@dataclass(frozen=True)
class SubagentStatus:
    """What `subagent_read` shows of a running job: from memory, never from the worker."""

    job_id: str
    running: bool
    started_at: datetime
    rounds: int
    last_tool: str | None
    trace_id: str | None
    # The worker's last checkpoint and what code recorded, from memory:
    # fresher than the row, which a failed or not-yet-possible write can lag.
    checkpoint: Checkpoint | None = None
    document_ids: tuple[str, ...] = ()
    kept_files: tuple[str, ...] = ()
    # What the worker had looked into when it last wrote of its work.
    sources: Any = None


class SubagentBackend:
    def __init__(
        self, *, runner: SubagentRunner, metrics: Metrics, clock: Callable[[], datetime],
        requester_name: Callable[[str], str], jobs: ComputeJobStore | None = None,
        admission: Any = None,
        scope_for: Callable[[str, str, str], str] | None = None,
        worker_seconds: float = 960.0,
        acts: ActEnvelope | None = None,
        room_unit: Callable[[str, str], str | None] | None = None,
        nudges: WorkNudges | None = None,
    ) -> None:
        self._nudges = nudges
        self._store = jobs
        self._runner = runner
        self._metrics = metrics
        self._clock = clock
        self._requester_name = requester_name
        # Use a queued worker segment only when both collaborators resolve a scope for the room.
        self._admission = admission
        self._scope_for = scope_for
        self._worker_seconds = worker_seconds
        self._acts = acts
        self._room_unit = room_unit
        self._jobs: dict[str, _Job] = {}

    async def launch(self, *, request: LaunchRequest) -> str:
        self._prune()
        job_id = uuid.uuid4().hex
        job = _Job(
            id=job_id, request=request, started_at=self._clock(),
            progress=SubagentProgress(
                persist=lambda payload, at: self._persist(job_id, payload, at),
            ),
        )
        if self._acts is None:
            self._start(job)
        else:
            unit = (
                self._room_unit(request.platform, request.conversation_id)
                if self._room_unit is not None else None
            )
            room = (room_key(request.platform, request.conversation_id)
                    if request.platform and request.conversation_id else None)
            job.act = declare_act(
                "subagent.launch", f"subagent:{job_id}", event=job_id,
                authority=ActAuthority(unit, request.requester_person_id, room=room),
            )
            if await self._acts.invoke(job.act, lambda _key: self._dispatch(job)) is None:
                raise RuntimeError("the sub-agent launch was already invoked")
        return job.id

    def _start(self, job: _Job) -> None:
        self._jobs[job.id] = job
        job.task = asyncio.create_task(self._work(job), name=f"subagent-{job.id}")

    async def _dispatch(self, job: _Job) -> ActInvocation[None]:
        self._start(job)
        return ActInvocation(None, Outcome("uncertain"))

    async def _persist(self, backend_job_id: str, payload: Mapping[str, Any], at: datetime) -> None:
        """Keep early checkpoints in memory because the job row follows launch."""
        if self._store is not None and not await self._store.set_checkpoint(
            backend_job_id, payload, at,
        ):
            # A checkpoint can precede row creation. Retain it in memory for the terminal write.
            log.info("sub-agent %s: checkpoint not written, no pending row", backend_job_id)
            self._metrics.inc("nora_subagent_checkpoint_unwritten_total")

    async def _work(self, job: _Job) -> None:
        try:
            job.outcome = await self._run_admitted(job)
        except asyncio.CancelledError:
            self._mark_cancelled(job)
            await self._ended(job)
            raise
        except Exception:
            log.exception("sub-agent %s raised outside its run", job.id)
            job.outcome = SubagentOutcome(
                document_ids=job.progress.document_ids, failure_reason="error",
            )
        job.finished_at = self._clock()
        await self._ended(job)
        self._metrics.inc(
            "nora_subagent_jobs_total", outcome=job.outcome.failure_reason or "done",
        )

    async def _ended(self, job: _Job) -> None:
        """Record how the job ended, then say that its result waits to be delivered."""
        await self._observe_job(job)
        send_nudge(self._nudges, WorkKind.JOB_RESULT, job.id)

    async def _observe_job(self, job: _Job) -> None:
        if self._acts is None or job.act is None:
            return
        out = job.outcome
        if job.cancelled:
            outcome = Outcome("failed", {"reason": "cancelled"})
        elif out is not None and out.failure_reason is not None:
            outcome = Outcome("failed", {"reason": out.failure_reason})
        elif out is not None:
            outcome = Outcome("done", {"report": out.report, "document_ids": out.document_ids})
        else:
            outcome = Outcome("uncertain")
        try:
            await self._acts.record_act_outcome(job.act, outcome)
        except Exception:
            log.exception("sub-agent act outcome could not be recorded (job=%s)", job.id)

    async def _run_admitted(self, job: _Job) -> SubagentOutcome:
        """Use the job's own worker segment as its FIFO slot when scoped."""
        request = job.request

        async def run() -> SubagentOutcome:
            return await self._runner.run(
                job_id=job.id, request=request,
                requester_name=self._requester_name(request.requester_person_id),
                progress=job.progress,
            )

        scope = ""
        if self._admission is not None and self._scope_for is not None:
            try:
                scope = self._scope_for(
                    str(request.platform), str(request.conversation_id),
                    str(request.conversation_type or "group")) or ""
            except Exception:
                log.exception("sub-agent %s scope resolution failed", job.id)
                scope = ""
        if not scope:
            return await run()
        submitted = await self._admission.submit(
            scope=scope, kind="worker",
            payload={"job": job.id},
            origin={
                "platform": request.platform,
                "conversation_id": request.conversation_id,
                "conversation_type": request.conversation_type or "group",
                "actor": "subagent",
                "requester_person_id": request.requester_person_id,
                "deliver": "job",
            },
            wait_seconds=0.0,
            deadline_at=self._clock() + timedelta(seconds=self._worker_seconds))
        task = submitted.task
        if submitted.inherited:
            return await run()
        job.segment_id = task.id
        if not submitted.granted:
            granted = await self._admission.wait_for_grant(
                task.id, until=task.deadline_at or self._clock())
            if granted is None or granted.status != "running":
                return SubagentOutcome(
                    document_ids=(), failure_reason="cancelled")
            task = granted
        outcome_holder: dict[str, SubagentOutcome] = {}

        async def segment() -> dict[str, Any]:
            outcome = await run()
            outcome_holder["outcome"] = outcome
            return {
                "status": "ok" if outcome.failure_reason is None else "failed",
                "job": job.id,
                "note": outcome.error or "the worker segment finished",
                "report": (outcome.report or "")[:2000],
            }

        await self._admission.run_segment(task, segment())
        outcome = outcome_holder.get("outcome")
        if outcome is None:
            return SubagentOutcome(
                document_ids=job.progress.document_ids,
                failure_reason="cancelled",
            )
        return outcome

    def _prune(self) -> None:
        """Drop jobs that finished more than `FINISHED_TTL_SECONDS` ago (the row keeps them)."""
        now = self._clock()
        for job_id in [
            j.id for j in self._jobs.values()
            if j.finished_at is not None
            and (now - j.finished_at).total_seconds() > FINISHED_TTL_SECONDS
        ]:
            del self._jobs[job_id]

    def _mark_cancelled(self, job: _Job) -> None:
        """Record cancellation once even if the task never started."""
        if job.cancelled or job.outcome is not None:
            return
        job.cancelled = True
        job.finished_at = self._clock()
        self._metrics.inc("nora_subagent_jobs_total", outcome="cancelled")

    async def poll(self, *, job_id: str) -> JobResult:
        self._prune()
        job = self._jobs.get(job_id)
        if job is None:
            if self._acts is not None:
                act = await self._acts.by_destination("subagent.launch", f"subagent:{job_id}")
                if act is not None:
                    await self._acts.record_act_outcome(act, Outcome("uncertain"))
            return JobResult(
                status=JobStatus.FAILED, error="unknown job_id", failure_reason="lost",
            )
        if job.cancelled:
            return JobResult(
                status=JobStatus.FAILED, error="it was cancelled", failure_reason="cancelled",
                document_ids=job.progress.document_ids, trace_id=job.progress.trace_id,
                sources=job.progress.sources,
            )
        out = job.outcome
        if out is None:
            return JobResult(status=JobStatus.RUNNING)
        if out.failure_reason is not None:
            return JobResult(
                status=JobStatus.FAILED, error=out.error or REASON_TEXT["error"],
                failure_reason=out.failure_reason, document_ids=out.document_ids,
                trace_id=job.progress.trace_id, checkpoint=job.progress.checkpoint_payload(),
                checkpoint_at=job.progress.stamp(), sources=job.progress.sources,
            )
        return JobResult(
            status=JobStatus.SUCCEEDED, summary=out.report, report=out.report,
            document_ids=out.document_ids, trace_id=job.progress.trace_id,
            checkpoint=job.progress.checkpoint_payload(),
            checkpoint_at=job.progress.stamp(), sources=job.progress.sources,
        )

    async def cancel(self, *, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None or job.task is None or job.task.done():
            return
        # Drain the queue segment FIRST when one is held: the executor
        # registry cancels the worker's computer effects and the row closes
        # `cancelled`/`interrupted`, never left `running` behind a dead job.
        if job.segment_id is not None and self._admission is not None:
            try:
                await self._admission.cancel(job.segment_id)
            except Exception:
                log.exception("sub-agent %s segment drain failed", job.id)
        job.task.cancel()
        await asyncio.gather(job.task, return_exceptions=True)
        self._mark_cancelled(job)
        await self._ended(job)

    def status(self, job_id: str) -> SubagentStatus | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        return SubagentStatus(
            job_id=job.id, running=job.outcome is None and not job.cancelled,
            started_at=job.started_at, rounds=job.progress.rounds,
            last_tool=job.progress.last_tool, trace_id=job.progress.trace_id,
            checkpoint=job.progress.checkpoint, document_ids=job.progress.document_ids,
            kept_files=job.progress.kept_files, sources=job.progress.sources,
        )

    async def shutdown(self) -> None:
        """Cancel every job still running (a process stop). Their rows are failed by the next
        boot's recovery."""
        tasks = [j.task for j in self._jobs.values() if j.task is not None and not j.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for job in self._jobs.values():
            self._mark_cancelled(job)
