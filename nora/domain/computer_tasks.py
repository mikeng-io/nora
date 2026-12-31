"""Record intent durably in PostgreSQL `computer_tasks`. Maintenance and callers share the same
elected owner. Close interrupted work without replay because its effects are uncertain. A row that
never reached running may stay queued: nothing ran.
"""

from __future__ import annotations

import contextvars
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

__all__ = [
    "CANCELLED",
    "DONE",
    "FAILED",
    "INTERRUPTED",
    "QUEUED",
    "RUNNING",
    "TASK_KINDS",
    "TASK_STATUSES",
    "TERMINAL",
    "UNAVAILABLE",
    "ComputerTask",
    "ComputerTaskStore",
    "SegmentOutcome",
    "current_segment",
    "ensure_utc_event",
    "normalise_task",
]

from nora.domain.computer_events import ensure_utc_event

QUEUED, RUNNING = "queued", "running"
DONE, FAILED, CANCELLED, UNAVAILABLE, INTERRUPTED = (
    "done", "failed", "cancelled", "unavailable", "interrupted")
TASK_STATUSES: frozenset[str] = frozenset(
    {QUEUED, RUNNING, DONE, FAILED, CANCELLED, UNAVAILABLE, INTERRUPTED})
TERMINAL: frozenset[str] = frozenset({DONE, FAILED, CANCELLED, UNAVAILABLE, INTERRUPTED})
TASK_KINDS: frozenset[str] = frozenset(
    {"native", "browse", "capture", "worker", "maintenance"})

#: The segment this context is executing, when inside one. A child call
#: made here inherits the parent's admission (`nora.app.computer_queue.
#: ComputerAdmission.submit`) instead of queueing behind its own parent.
current_segment: contextvars.ContextVar[UUID | None] = contextvars.ContextVar(
    "nora_computer_segment", default=None)

_SCOPE = re.compile(r"[0-9a-f]+")


@dataclass(frozen=True, slots=True)
class SegmentOutcome:
    """How an executed segment answered: the status word the tool knows and
    its full result payload. Never raises: an executor failure is
    `unavailable`."""

    status: str
    result: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ComputerTask:
    id: UUID
    scope: str
    kind: str
    status: str
    payload: Mapping[str, Any]
    origin: Mapping[str, Any]
    created_at: datetime
    updated_at: datetime
    parent: UUID | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result: Mapping[str, Any] = field(default_factory=dict)
    deadline_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    delivered_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.status not in TASK_STATUSES:
            raise ValueError(f"unknown computer task status {self.status!r}")
        if self.kind not in TASK_KINDS:
            raise ValueError(f"unknown computer task kind {self.kind!r}")
        if not _SCOPE.fullmatch(self.scope or ""):
            raise ValueError(f"computer task scope is not a hex key: {self.scope!r}")


def normalise_task(task: ComputerTask) -> ComputerTask:
    return replace(
        task,
        created_at=ensure_utc_event(task.created_at, field="created_at"),
        updated_at=ensure_utc_event(task.updated_at, field="updated_at"),
        started_at=None if task.started_at is None
        else ensure_utc_event(task.started_at, field="started_at"),
        finished_at=None if task.finished_at is None
        else ensure_utc_event(task.finished_at, field="finished_at"),
        deadline_at=None if task.deadline_at is None
        else ensure_utc_event(task.deadline_at, field="deadline_at"),
        cancel_requested_at=None if task.cancel_requested_at is None
        else ensure_utc_event(task.cancel_requested_at, field="cancel_requested_at"),
        delivered_at=None if task.delivered_at is None
        else ensure_utc_event(task.delivered_at, field="delivered_at"),
        payload=dict(task.payload), origin=dict(task.origin),
        result=dict(task.result),
    )


@runtime_checkable
class ComputerTaskStore(Protocol):
    """Storage may raise. A segment cannot enter the queue unless its intent was persisted."""

    async def enqueue(self, task: ComputerTask) -> ComputerTask: ...

    async def enqueue_and_try_claim(
        self, task: ComputerTask, *, now: datetime, queue_if_busy: bool = True,
    ) -> tuple[ComputerTask, bool]:
        """Insert `task` under the scope lock, claiming it directly as `running` when the scope
        has no open work. When busy and `queue_if_busy` is False, insert nothing."""
        ...

    async def get(self, task_id: UUID) -> ComputerTask | None: ...

    async def claim(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        """queued → running, a compare-and-set: the row only when it is still
        `queued` at the write (permission, deadline and cancellation were
        re-read under it). None when it moved — cancelled, expired, taken."""
        ...

    async def try_claim_head(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        """The runner and fast path share one atomic FIFO grant. Return None if the task moved,
        another is running or this task is not first in its scope.
        """
        ...

    async def finish(self, task_id: UUID, *, status: str,
                     result: Mapping[str, Any], now: datetime) -> None:
        """running → a terminal state, persisted before delivery. A no-op when the row already
        left `running`."""
        ...

    async def request_cancel(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        """Mark a queued task cancelled, a running one cancel-requested; the
        row as it now stands. A terminal row returns itself unchanged."""
        ...

    async def interrupted(self, *, older_than: datetime, limit: int) -> list[ComputerTask]:
        """`running` rows whose owner died (no finish past `older_than`):
        recovery closes them `interrupted`, never replays them."""
        ...

    async def mark_interrupted(self, task_id: UUID, *, now: datetime,
                               reason: str) -> None: ...

    async def open_for_scope(self, scope: str, *, limit: int) -> list[ComputerTask]:
        """The scope's non-terminal rows, oldest first: queue depth and the
        running segment for the context block."""
        ...

    async def open_scopes(self, *, limit: int) -> list[str]:
        """Every scope with a non-terminal row: the granter's breadth read,
        from the table — the record of truth."""
        ...

    async def mark_delivered(self, task_id: UUID, *, now: datetime) -> None:
        """The terminal result reached its room (or the caller consumed it):
        `delivered_at`, bookkeeping only — the result row already stands."""
        ...

    async def elect_delivery(self, task_id: UUID, *, now: datetime,
                             job: Any = None) -> ComputerTask | None:
        """Stamp a terminal task and file any outbox job in one transaction so a crash cannot
        separate them. None means another disposition won and the caller must not deliver again.
        """
        ...

    async def undelivered(self, *, limit: int) -> list[ComputerTask]:
        """TERMINAL rows whose `delivered_at` is still empty: the durable
        delivery retry's discovery read — independent of open work, so the
        last terminal row of a scope is retried, never stranded."""
        ...
