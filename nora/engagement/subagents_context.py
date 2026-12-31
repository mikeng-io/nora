"""Show only this room's jobs, and of them those that are open to whoever is here. Check documents
as the tagger because a requester's access cannot authorize another viewer. Omit unreadable titles
and IDs. Expose controlled failure reasons only because backend errors are free text. Drop the block
on timeout or failure."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from nora.domain.checkpoint import read_row
from nora.domain.clearance import Clearance
from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ComputeJobStore,
)
from nora.domain.lineage import room_key
from nora.domain.open_jobs import SeenJob, open_jobs, unfinished
from nora.domain.subagent import SUBAGENT_KIND, job_title
from nora.domain.subagents_context import (
    FINISHED_WINDOW,
    ROWS_READ,
    SUBAGENTS_SHOWN,
    SubagentLine,
    SubagentsView,
    SubagentWorker,
)
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.subagent.context")


class DocumentTitles(Protocol):
    async def read(
        self, *, platform: str, conversation_id: str, document_id: UUID | None = None,
        handle: str = "", person_id: str | None = None,
    ) -> Any: ...


class SubagentsContextReader:
    def __init__(
        self,
        *,
        jobs: ComputeJobStore,
        clock: Callable[[], datetime],
        metrics: Metrics,
        documents: DocumentTitles | None = None,
        shown: int = SUBAGENTS_SHOWN,
        rows: int = ROWS_READ,
        timeout: float = 1.0,
        title_timeout: float = 0.4,
    ) -> None:
        self._jobs = jobs
        self._clock = clock
        self._metrics = metrics
        self._documents = documents
        self._shown = shown
        self._rows = rows
        self._timeout = timeout
        self._title_timeout = title_timeout
        self._worker: SubagentWorker | None = None

    def attach(self, worker: SubagentWorker) -> None:
        """The backend, attached after the tool registry is built (as `SubagentDesk`'s is)."""
        self._worker = worker

    async def read(
        self, *, platform: str, conversation_id: str, person_id: str | None, clearance: Clearance,
    ) -> SubagentsView | None:
        """This room's running jobs and the ones finished within `FINISHED_WINDOW` that are open
        to whoever is here, or `None` (none, or the read failed). `person_id` is the viewer the
        block serves: the documents are titled for them, and for no one when it is None."""
        try:
            return await asyncio.wait_for(
                self._read(platform, conversation_id, person_id, clearance),
                timeout=self._timeout,
            )
        except Exception:
            log.exception("subagents context read failed; rendering no block")
            self._metrics.inc("nora_errors_total", stage="subagents_context", platform=platform)
            return None

    async def _read(
        self, platform: str, conversation_id: str, person_id: str | None, clearance: Clearance,
    ) -> SubagentsView | None:
        now = self._clock()
        jobs, _ = await open_jobs(
            self._jobs, self._worker, clearance, rooms=(room_key(platform, conversation_id),),
            kind=SUBAGENT_KIND, since=now - FINISHED_WINDOW, limit=self._rows)
        if not jobs:
            return None
        capped = len(jobs) >= self._rows
        live = [job for job in jobs if unfinished(job.row)]
        done = [job for job in jobs if not unfinished(job.row)]
        live.sort(key=lambda job: job.row.created_at, reverse=True)
        done.sort(key=lambda job: job.row.completed_at or job.row.created_at, reverse=True)
        ordered = live + done
        shown = ordered[: self._shown]
        lines = await asyncio.gather(*(self._line(job, person_id) for job in shown))
        return SubagentsView(
            lines=tuple(lines), now=now, omitted=len(ordered) - len(shown),
            omitted_at_least=capped,
        )

    async def _line(self, job: SeenJob, person_id: str | None) -> SubagentLine:
        row = job.row
        if unfinished(row):
            return self._running(job)
        state, delivered = _finished(row)
        return SubagentLine(
            id=str(row.id), state=state, title=job_title(row.payload, row.task),
            objective=row.task, created_at=row.created_at,
            finished_at=row.completed_at or row.created_at,
            report=(row.result_report or "").strip() or None,
            documents=await self._titles(row, person_id), failure_reason=row.failure_reason,
            delivered=delivered, sources=job.sources,
        )

    def _running(self, job: SeenJob) -> SubagentLine:
        row, status = job.row, job.status
        stored, _kept = read_row(row.checkpoint, row.checkpoint_at)
        base: dict[str, Any] = {"id": str(row.id), "objective": row.task,
                "title": job_title(row.payload, row.task), "created_at": row.created_at,
                "sources": job.sources}
        if row.state is ComputeJobState.FIRING:
            return SubagentLine(state="delivering", **base)
        if self._worker is None or job.unread:
            # Nothing is known of the worker: as far as the row says, the job still runs.
            return SubagentLine(state="running", progress_known=False, checkpoint=stored, **base)
        if status is None or not status.running:
            return SubagentLine(state="ended", **base)
        return SubagentLine(
            state="running", progress_known=True, rounds=status.rounds,
            last_tool=status.last_tool,
            # memory first: it is fresher than a row whose write failed or came too early
            checkpoint=getattr(status, "checkpoint", None) or stored, **base,
        )

    async def _titles(
        self, row: ComputeJob, person_id: str | None,
    ) -> tuple[tuple[str, str], ...]:
        """Bound concurrent title reads individually and include only authorized documents."""
        documents = self._documents
        if documents is None or person_id is None:
            return ()

        async def one(raw: str) -> tuple[str, str] | None:
            try:
                res = await asyncio.wait_for(
                    documents.read(
                        platform=row.platform, conversation_id=row.conversation_id,
                        document_id=UUID(raw), person_id=person_id,
                    ),
                    timeout=self._title_timeout,
                )
                return (raw, str(res.title)) if res.status == "ok" else None
            except Exception:
                log.exception("subagents context: document %s did not read", raw)
                return None

        found = await asyncio.gather(*(one(r) for r in row.result_document_ids))
        return tuple(f for f in found if f is not None)


def _finished(row: ComputeJob) -> tuple[str, bool]:
    """Separate delivery from job success because a failed job can still be reported."""
    if row.state is ComputeJobState.CANCELLED:
        return "cancelled", False
    delivered = row.state is ComputeJobState.DONE
    if row.failure_reason is not None:
        return "failed", delivered
    if delivered or row.result_report:
        return "done", delivered
    return "failed", delivered
