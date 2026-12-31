"""Which background jobs given readers may know of. A job is asked about, and told of, as it was
seen at one moment (`SeenJob`), so nothing its worker looked into since is told unasked."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from nora.domain.clearance import Clearance
from nora.domain.compute import ComputeJob, ComputeJobState, ComputeJobStore, job_sources
from nora.domain.lineage import ROW, Lineage, room_key, unresolved

log = logging.getLogger("nora.domain.open_jobs")

#: How many rows one look for jobs reads at a time.
_JOBS_READ = 50


class JobWorker(Protocol):
    """Whoever runs jobs, and answers from memory for one it still holds, ended or not."""

    def status(self, job_id: str) -> Any: ...


@dataclass(frozen=True, slots=True)
class SeenJob:
    """A job at one moment: its row, what its worker answered then, and what all of it was made
    from. `unread`: the worker could not be asked."""

    row: ComputeJob
    status: Any
    sources: tuple[Lineage, ...]
    unread: bool = False


def unfinished(row: ComputeJob) -> bool:
    return row.state in (ComputeJobState.PENDING, ComputeJobState.FIRING)


def seen_now(row: ComputeJob, worker: JobWorker | None) -> SeenJob:
    """A job as its row and its worker tell of it now. What a job that is not finished had looked
    into is not known where its worker does not say it, whatever its row says."""
    status, unread = None, False
    try:
        status = None if worker is None else worker.status(row.backend_job_id)
    except Exception:
        log.exception("the worker of job %s could not be asked", row.id)
        unread = True
    looked_into = getattr(status, "sources", None)
    sources = job_sources(row, looked_into)
    if unfinished(row) and looked_into is None:
        room = room_key(row.platform, row.conversation_id)
        sources += (Lineage.of({ROW: (unresolved(room),)}),)
    return SeenJob(row, status, sources, unread)


def job_is_open(job: SeenJob, clearance: Clearance) -> bool | None:
    """Whether given readers may know of a job and what came of it; None where nobody can tell."""
    about: dict[str, Any] = {
        "origin": room_key(job.row.platform, job.row.conversation_id), "source": "compute_jobs"}
    closed = [raw for raw in (lineage.to_json() for lineage in job.sources)
              if not clearance.permits(raw, **about)]
    if not closed:
        return True
    unsure = clearance.unread or all(clearance.unsure(raw, **about) for raw in closed)
    return None if unsure else False


async def open_jobs(
    jobs: ComputeJobStore, worker: JobWorker | None, clearance: Clearance, *,
    rooms: Collection[str], kind: str, since: datetime, limit: int,
) -> tuple[list[SeenJob], bool]:
    """The newest `limit` jobs of `rooms` that are open to given readers and are not finished, or
    ended at `since` or later, newest first, and whether nobody can tell if there are more. As each
    is asked about by its sources, the store is read on until enough of them are open."""
    found: list[SeenJob] = []
    unsure, last = clearance.unread, None
    while len(found) < limit:
        page = await jobs.room_jobs(
            rooms=rooms, kind=kind, since=since, limit=_JOBS_READ, after=last)
        for row in page:
            if room_key(row.platform, row.conversation_id) not in rooms:
                continue
            job = seen_now(row, worker)
            verdict = job_is_open(job, clearance)
            unsure = unsure or verdict is None
            if verdict:
                found.append(job)
        if len(page) < _JOBS_READ:
            break
        last = page[-1]
    return found[:limit], unsure
