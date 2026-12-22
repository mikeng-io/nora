"""One-shot compute outbox. Each job permits one delivery and has no recurrence successor. All
times crossing the port are UTC-aware.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID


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
    async def create(self, job: ComputeJob) -> None:
        """Insert the supplied state unchanged. Producers must choose PENDING because the store
        does not enforce it. An open row is this store's from before it is visible (`hold`).
        """
        ...

    async def hold(self, job_id: UUID) -> None:
        """Own a row another path is about to write, before it is visible; this store's process
        owns it until the row ends or the process dies. Raises when a live owner holds it."""
        ...

    async def release(self, job_id: UUID) -> None:
        """Give up a held row its writer did not write (an insert or election that lost or
        failed); a row that was written keeps its owner, even when its writer was cancelled."""
        ...

    async def get(self, job_id: UUID) -> ComputeJob | None: ...

    async def pending(
        self, *, limit: int, adopt_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        """The pending rows this process owns, polled every tick because completion has no due
        time. A row of `adopt_kinds` (a durable handle) whose owner died is adopted; any other
        process's row is left alone: its work lives in that process."""
        ...

    async def owned(self, job_ids: list[UUID]) -> set[UUID]:
        """Of rows this process claimed, those it still owns and that are still FIRING, checked
        just before speaking: one a peer recovered while this owner's lock was lost was told by
        that peer and is not delivered again."""
        ...

    async def room_jobs(
        self, *, platform: str, conversation_id: str, kind: str, limit: int,
    ) -> list[ComputeJob]:
        """The newest `limit` rows of one `kind` launched in ONE room, newest first, any
        state. The room is the whole filter: a caller never sees another room's row
        (`subagent_list` and `subagent_read` are the readers)."""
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
        """Atomically claim a pending job for one delivery. Only the caller that moved it to
        FIRING may send.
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
        """Terminal write for a row already claimed. True if it changed. `checkpoint` is the
        worker's final one, from the result in memory: the row may hold an older one (an update
        that came before the row existed, or a failed write)."""
        ...

    async def sweep_firing(self, *, now: datetime) -> list[ComputeJob]:
        """Fail interrupted deliveries at boot because retrying risks duplicate sends. Return
        affected rows before their terminal state hides who was waiting. A row whose owning
        process is alive is left alone.
        """
        ...

    async def sweep_pending(
        self, *, now: datetime, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        """Fail pending jobs with lost in-memory handles at boot. Preserve kinds with durable
        handles because they can still be polled after restart. A row whose owning process is
        alive is left alone: its handle is live there.
        """
        ...

    async def aclose(self) -> None: ...
