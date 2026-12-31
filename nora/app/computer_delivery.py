"""Compute backend adapter and outbox delivery election for terminal computer tasks."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from nora.domain.computer_tasks import (
    QUEUED,
    RUNNING,
    TERMINAL,
    ComputerTask,
    ComputerTaskStore,
)


class ComputerTaskBackend:
    """Admission owns launch. File a compute job only for deferred delivery of a terminal task and
    return the actual segment report on success."""

    def __init__(self, *, tasks: ComputerTaskStore) -> None:
        self._tasks = tasks

    async def launch(self, *, request: Any) -> str:
        raise NotImplementedError(
            "computer tasks are submitted through ComputerAdmission, not launched")

    async def poll(self, *, job_id: str) -> Any:
        from nora.domain.ports import JobResult, JobStatus

        try:
            task_id = UUID(str(job_id))
        except (ValueError, TypeError, AttributeError):
            return JobResult(status=JobStatus.FAILED,
                             error="the computer task id is unreadable",
                             failure_reason="lost")
        row = await self._tasks.get(task_id)
        if row is None:
            return JobResult(status=JobStatus.FAILED,
                             error="the computer task is gone",
                             failure_reason="lost")
        if row.status in (QUEUED, RUNNING):
            return JobResult(status=JobStatus.RUNNING)
        result = dict(row.result or {})
        # Keep the tool's prose first and include the persisted provenance alongside it.
        parts = [
            str(result.get(key)) for key in ("answer", "report", "note", "reason")
            if result.get(key)
        ]
        for key in ("path", "url", "title", "media_type", "sha256",
                    "exit_code", "steps", "task", "tab"):
            value = result.get(key)
            if value not in (None, ""):
                parts.append(f"{key}: {value}")
        for key in ("stdout", "stderr"):
            value = result.get(key)
            if value:
                # Persisted rows are already bounded (`RESULT_CHARS`):
                # reporting them whole keeps the tail the producer wrote.
                parts.append(f"{key}:\n{value}")
        report = "\n".join(parts) or row.status
        if row.status == "done":
            return JobResult(status=JobStatus.SUCCEEDED, report=report,
                             summary=report)
        return JobResult(status=JobStatus.FAILED, error=report,
                         failure_reason=row.status)

    async def cancel(self, *, job_id: str) -> None:
        try:
            task_id = UUID(str(job_id))
        except (ValueError, TypeError, AttributeError):
            return
        await self._tasks.request_cancel(task_id, now=datetime.now(UTC))


async def deliver_computer_task(
    row: ComputerTask, *, jobs: Any, tasks: ComputerTaskStore,
    clock: Callable[[], datetime],
) -> None:
    """Deduplicate outbox entries across retries until delivery is recorded. Workers have their own
    job rows already. Mark roomless results delivered without sending."""
    import hashlib
    import json as _json
    from uuid import uuid4

    from nora.domain.compute import ComputeJob, ComputeJobState, normalise_compute_job

    if row.status not in TERMINAL or row.delivered_at is not None:
        return
    origin = dict(row.origin or {})
    platform = str(origin.get("platform") or "")
    conversation_id = str(origin.get("conversation_id") or "")
    if platform and conversation_id and origin.get("deliver") != "job":
        # Re-check live: a fast-path `mark_delivered` landing between the
        # settle read and here must not file a second delivery.
        fresh = await tasks.get(row.id)
        if fresh is not None and fresh.delivered_at is not None:
            return
        existing = await jobs.kind_since(
            kind="computer", since=row.created_at - timedelta(minutes=1))
        if any(j.backend_job_id == str(row.id) for j in existing):
            await tasks.mark_delivered(row.id, now=clock())
            return
        tool = str(row.payload.get("tool") or row.kind)
        task_text = _json.dumps({"kind": row.kind, "payload": row.payload},
                                sort_keys=True, default=str)
        job = normalise_compute_job(ComputeJob(
            id=uuid4(), backend_job_id=str(row.id),
            task=f"computer {row.kind}: {tool}",
            artifact_id=None, platform=platform,
            conversation_id=conversation_id,
            conversation_type=str(origin.get("conversation_type") or "group"),
            requester_person_id=str(origin.get("requester_person_id") or ""),
            created_at=clock(), state=ComputeJobState.PENDING,
            completed_at=None, result_url=None, result_summary=None,
            error=None,
            task_sha256=hashlib.sha256(task_text.encode()).hexdigest(),
            context_sha256=hashlib.sha256(b"{}").hexdigest(),
            kind="computer",
            tag_id=str(origin.get("tag_id") or "") or None,
            payload={"task": str(row.id), "tool": tool, "kind": row.kind,
                     "sources": origin.get("sources")},
        ))
        # Commit election and outbox insertion together so live and deferred paths cannot both win.
        await tasks.elect_delivery(row.id, now=clock(), job=job)
        return
    # `delivered_at`, whether or not a room was named: the row's terminal
    # state was dispositioned, so a second `on_terminal` call cannot file a
    # duplicate delivery.
    await tasks.elect_delivery(row.id, now=clock())
