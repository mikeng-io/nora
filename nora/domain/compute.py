"""One-shot compute outbox. Each job permits one delivery and has no recurrence successor. All
times crossing the port are UTC-aware.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from nora.domain.clearance import Clearance
from nora.domain.lineage import ROW, Lineage, room_key, unresolved


class NaiveComputeJobDatetimeError(ValueError):
    """A datetime reached `ComputeJobStore` without a timezone."""


def ensure_utc_job(value: datetime, *, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveComputeJobDatetimeError(
            f"{field} must be timezone-aware; got naive {value!r}."
        )
    return value.astimezone(UTC)


class ComputeJobState(StrEnum):
    PENDING = "pending"
    FIRING = "firing"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ComputeJob:
    """A deferred delivery polled by its backend handle. An artifact id identifies an existing
    output to revise.
    """

    id: UUID
    backend_job_id: str
    task: str
    artifact_id: str | None
    platform: str
    conversation_id: str
    conversation_type: str
    requester_person_id: str
    created_at: datetime
    state: ComputeJobState
    completed_at: datetime | None
    result_url: str | None
    result_summary: str | None
    error: str | None
    # SHA-256 of task/context as sent, computed once by the producer, never by a backend.
    task_sha256: str
    context_sha256: str
    # Which backend owns the row: the poller resolves `ComputeBackend` by it.
    # Required, no default: a producer names its kind. `legacy` rows are
    # terminal.
    kind: str
    # The launching turn's tag id, for the trace link.
    tag_id: str | None = None
    # Why a failed row failed (`lost`, a limit stop, a timeout); `error` stays
    # the human-readable text.
    failure_reason: str | None = None
    # The launch payload as stored, in full (JSON-shaped); `{}` for a row that had none.
    payload: Mapping[str, Any] = field(default_factory=dict)
    # What a finished result carried, kept so a job can be read back after delivery.
    result_report: str | None = None
    result_document_ids: tuple[str, ...] = ()
    # The worker's Langfuse trace id, written by the backend when known.
    trace_id: str | None = None
    # The sub-agent's checkpoint as last written (`nora.domain.checkpoint.row_payload`) and
    # when; `None` for a job that wrote none.
    checkpoint: Mapping[str, Any] | None = None
    checkpoint_at: datetime | None = None


def job_sources(job: ComputeJob, ended_with: Any = None) -> tuple[Lineage, ...]:
    """What a job's result was made from: what the pass that launched it had looked into, which its
    payload keeps, and what its worker had, which stands with its checkpoint. One that says
    neither, or keeps a report without the second, stays in its room."""
    room = room_key(job.platform, job.conversation_id)
    worked_with = (job.checkpoint or {}).get("sources")
    kept = [Lineage.from_json(raw, origin=room)
            for raw in (job.payload.get("sources"), worked_with, ended_with) if raw is not None]
    told = worked_with is not None or ended_with is not None
    if not kept or (job.result_report and not told):
        kept.append(Lineage.of({ROW: (unresolved(room),)}))
    return tuple(kept)


#: How many rows one look for jobs reads at a time.
_JOBS_READ = 50


def job_is_open(
    job: ComputeJob, clearance: Clearance, ended_with: Any = None,
) -> bool | None:
    """Whether given readers may know of a job and what came of it; None where nobody can tell."""
    about: dict[str, Any] = {
        "origin": room_key(job.platform, job.conversation_id), "source": "compute_jobs"}
    raws = [lineage.to_json() for lineage in job_sources(job, ended_with)]
    closed = [raw for raw in raws if not clearance.permits(raw, **about)]
    if not closed:
        return True
    unsure = clearance.unread or all(clearance.unsure(raw, **about) for raw in closed)
    return None if unsure else False


async def open_jobs(
    jobs: ComputeJobStore, clearance: Clearance, *, rooms: Collection[str], kind: str, limit: int,
) -> tuple[list[ComputeJob], bool]:
    """The newest `limit` jobs of `rooms` that are open to given readers, newest first, and whether
    nobody can tell if there are more. The store looks in those rooms alone, and as each job is
    asked about by its sources, it goes on until enough of them are open."""
    found: list[ComputeJob] = []
    unsure, read = clearance.unread, 0
    while len(found) < limit:
        page = await jobs.room_jobs(rooms=rooms, kind=kind, limit=_JOBS_READ, skip=read)
        for job in page:
            if room_key(job.platform, job.conversation_id) not in rooms:
                continue
            verdict = job_is_open(job, clearance)
            unsure = unsure or verdict is None
            if verdict:
                found.append(job)
        read += len(page)
        if len(page) < _JOBS_READ:
            break
    return found[:limit], unsure


@dataclass(frozen=True, slots=True)
class ReadBackDocument:
    """An empty URL means the document exists but no public origin is configured."""

    document_id: str
    title: str
    url: str


@dataclass(frozen=True, slots=True)
class DocumentReadBack:
    """What code found when it read back each `document_id` a result named: the ones that
    read back, and the ids that did not (a missing one is reported missing, never linked)."""

    found: tuple[ReadBackDocument, ...] = ()
    missing: tuple[str, ...] = ()


def normalise_compute_job(job: ComputeJob) -> ComputeJob:
    from dataclasses import replace

    return replace(
        job,
        created_at=ensure_utc_job(job.created_at, field="created_at"),
        completed_at=(
            None if job.completed_at is None
            else ensure_utc_job(job.completed_at, field="completed_at")
        ),
        checkpoint_at=(
            None if job.checkpoint_at is None
            else ensure_utc_job(job.checkpoint_at, field="checkpoint_at")
        ),
    )


@runtime_checkable
class ComputeJobStore(Protocol):
    """Each open job is owned by the process that opened or adopted it, under a lease. Only the
    owner polls, claims, checkpoints or ends it; recovery takes only jobs whose lease expired."""

    async def create(self, job: ComputeJob) -> None:
        """Insert the supplied state unchanged, owned by this process when open. Producers must
        choose PENDING because the store does not enforce it.
        """
        ...

    async def get(self, job_id: UUID) -> ComputeJob | None: ...

    async def pending(
        self, *, limit: int, adopt_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        """This process's pending jobs, polled every tick because completion has no due time.
        First adopts each pending job of `adopt_kinds` whose lease is free or expired."""
        ...

    async def job_open(self, backend_job_id: str = "") -> bool:
        """Whether this job, or any job when none is named, has not ended."""
        ...

    async def renew(self, job_ids: Collection[UUID] | None = None) -> set[UUID]:
        """Extend this process's leases on open jobs, all or only `job_ids`, and return the ids
        it still holds. A job missing from the answer is no longer this process's to act on."""
        ...

    async def release(self) -> None:
        """Give up every lease this process holds, at a clean stop, so recovery need not wait."""
        ...

    async def room_jobs(
        self, *, rooms: Collection[str], kind: str, limit: int, skip: int = 0,
    ) -> list[ComputeJob]:
        """The newest `limit` rows of one `kind` launched in `rooms`, by their full references,
        after the first `skip`, newest first, any state. `open_jobs` is its reader."""
        ...

    async def kind_since(self, *, kind: str, since: datetime) -> list[ComputeJob]:
        """Every row of one `kind` created at or after `since`, any room, any state, oldest
        first. `video_create`'s daily cap reads it: the count lives in the table, so a restart
        never resets it."""
        ...

    async def set_checkpoint(
        self, backend_job_id: str, checkpoint: Mapping[str, Any], at: datetime,
    ) -> bool:
        """Replace a pending checkpoint by backend id. False tells the worker to retain it for
        the next update because the job can start before its row exists.
        """
        ...

    async def claim(self, job_id: UUID) -> bool:
        """Atomically claim a pending job this process owns for one delivery. Only the caller
        that moved it to FIRING may send.
        """
        ...

    async def mark(
        self, job_id: UUID, state: ComputeJobState, *,
        completed_at: datetime | None = None, result_url: str | None = None,
        result_summary: str | None = None, error: str | None = None,
        failure_reason: str | None = None, result_report: str | None = None,
        result_document_ids: tuple[str, ...] | None = None,
        trace_id: str | None = None,
        checkpoint: Mapping[str, Any] | None = None, checkpoint_at: datetime | None = None,
    ) -> bool:
        """Terminal write for a row this process owns, giving up its lease; True if it changed.
        `checkpoint` is the worker's final one, from memory: the row may hold an older one (an
        update that came before the row existed, or a failed write)."""
        ...

    async def sweep_firing(self, *, now: datetime) -> list[ComputeJob]:
        """Fail FIRING jobs whose lease expired or is missing, because retrying risks duplicate
        sends. Return affected rows before their terminal state hides who was waiting.
        """
        ...

    async def sweep_pending(
        self, *, now: datetime, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        """Fail pending jobs whose lease expired or is missing: their in-memory handles are lost.
        Preserve kinds with durable handles because any process can still poll them.
        """
        ...

    async def aclose(self) -> None: ...
