"""A job is shown by what it was made from, as Clearance opens it to whoever is here; any other
reads as unknown. It is stopped only from the room it was asked for in.
Attach the backend after registration because the registry defines its tool list. A pending row
whose worker ended is finishing delivery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from nora.domain.checkpoint import Outputs, read_row
from nora.domain.clearance import Clearance
from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ComputeJobStore,
)
from nora.domain.lineage import ROW, Lineage, message, room_key
from nora.domain.open_jobs import SeenJob, job_is_open, open_jobs, seen_now
from nora.domain.ports import LaunchRequest
from nora.domain.subagent import (
    SUBAGENT_KIND,
    TITLE_CHARS,
    SubagentBrief,
    job_title,
    workspace_path,
)
from nora.language.checkpoint_render import render_checkpoint

log = logging.getLogger("nora.agent.subagent_desk")

#: How many jobs `subagent_list` shows, and how long after its end a job is listed.
LIST_LIMIT = 10
LIST_WINDOW = timedelta(days=30)
# One document read-back may take this long; a slower one is left out, so listing ten jobs
# cannot stall a turn on a stuck store.
DOCUMENT_READ_TIMEOUT_S = 2.0

#: What `subagent_list` shows of a job's description (its objective) and its report; a read
#: shows them whole (the report to `REPORT_CHARS`).
LIST_DESCRIPTION_CHARS = 120
LIST_REPORT_CHARS = 200

#: The report a read returns is the worker's own prose; cut so one read cannot flood a turn.
REPORT_CHARS = 6000


class RunStatus(Protocol):
    """What `SubagentBackend.status` answers for a job it still holds in memory."""

    @property
    def running(self) -> bool: ...

    @property
    def rounds(self) -> int: ...

    @property
    def last_tool(self) -> str | None: ...

    #: What it has looked into by now, as a record stores its sources; None is not known.
    @property
    def sources(self) -> Any: ...


class SubagentWorker(Protocol):
    """The backend as the desk uses it: the `ComputeBackend` verbs plus live progress."""

    async def launch(self, *, request: LaunchRequest) -> str: ...

    async def cancel(self, *, job_id: str) -> None: ...

    def status(self, job_id: str) -> RunStatus | None: ...


class DocumentTitles(Protocol):
    async def read(
        self, *, platform: str, conversation_id: str, document_id: UUID | None = None,
        handle: str = "", person_id: str | None = None,
    ) -> Any: ...


@dataclass(frozen=True)
class CreateOutcome:
    """`started` with the job's id, or why not: `bad_arguments` (`problem` says what),
    or `unavailable` (`reason`)."""

    status: str
    id: str = ""
    problem: str = ""
    reason: str = ""
    #: True when this turn had already started a job and `id` is that first job's.
    repeated: bool = False


@dataclass(frozen=True)
class JobView:
    """One job as `subagent_list` / `subagent_read` show it. No link of any kind: documents are
    named by id and title, and a link reaches the room only through the delivery message."""

    id: str
    state: str
    title: str
    #: The job's objective, as Nora wrote it: cut in a list, whole in a read.
    description: str
    age_seconds: int
    rounds: int | None = None
    last_tool: str | None = None
    report: str | None = None
    document_ids: tuple[str, ...] = ()
    document_titles: tuple[str, ...] = ()
    failure: str | None = None
    #: The job's checkpoint and what code recorded, rendered (`render_checkpoint`, mode `read`),
    #: on a read only; `None` for a job with neither.
    checkpoint: str | None = None
    #: What all of this was made from.
    sources: tuple[Lineage, ...] = ()


@dataclass(frozen=True)
class JobViews:
    """The jobs that are open here; whether nobody can tell if there are others, and whether there
    are more open ones than are shown."""

    views: tuple[JobView, ...] = ()
    unsure: bool = False
    more: bool = False


class SubagentUnavailableError(RuntimeError):
    """The desk cannot act: no worker is attached."""


class SubagentDesk:
    def __init__(
        self, *, jobs: ComputeJobStore, clock: Callable[[], datetime],
        documents: DocumentTitles | None = None,
    ) -> None:
        self._jobs = jobs
        self._clock = clock
        self._documents = documents
        self._worker: SubagentWorker | None = None
        # Reuse the first job for repeated requests in the same tag and room. Only a created job is
        # recorded, so a refused or failed first attempt leaves the next one free.
        self._turn_jobs: dict[tuple[str, str, str], str] = {}
        self._create_lock = asyncio.Lock()

    def attach(self, worker: SubagentWorker) -> None:
        self._worker = worker

    @property
    def attached(self) -> bool:
        return self._worker is not None

    async def create(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        requester_person_id: str, tag_id: str | None, brief: SubagentBrief,
    ) -> CreateOutcome:
        """Launch the worker, then write the row with the full brief. Returns at once; the job
        is never awaited. Bad input is refused before anything is launched."""
        problem = _problem(brief)
        if problem:
            return CreateOutcome("bad_arguments", problem=problem)
        if not tag_id:
            return await self._create(
                platform=platform, conversation_id=conversation_id,
                conversation_type=conversation_type,
                requester_person_id=requester_person_id, tag_id=tag_id, brief=brief)
        key = (tag_id, platform, conversation_id)
        async with self._create_lock:
            first = self._turn_jobs.get(key)
            if first is not None:
                return CreateOutcome("started", id=first, repeated=True)
            out = await self._create(
                platform=platform, conversation_id=conversation_id,
                conversation_type=conversation_type,
                requester_person_id=requester_person_id, tag_id=tag_id, brief=brief)
            if out.status == "started":
                if len(self._turn_jobs) >= 256:
                    self._turn_jobs.pop(next(iter(self._turn_jobs)))
                self._turn_jobs[key] = out.id
            return out

    async def _create(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        requester_person_id: str, tag_id: str | None, brief: SubagentBrief,
    ) -> CreateOutcome:
        worker = self._worker
        if worker is None:
            return CreateOutcome("unavailable", reason="not_wired")
        clean = SubagentBrief(
            objective=brief.objective.strip(), title=" ".join(brief.title.split()),
            decisions=brief.decisions,
            inputs=tuple(workspace_path(p) or "" for p in brief.inputs),
            document_ids=tuple(i.strip() for i in brief.document_ids),
            deliverable=brief.deliverable.strip(), sources=brief.sources,
        )
        try:
            backend_job_id = await worker.launch(request=LaunchRequest(
                task=clean.objective, platform=platform, conversation_id=conversation_id,
                conversation_type=conversation_type,
                requester_person_id=requester_person_id, tag_id=tag_id, payload=clean,
            ))
        except Exception:
            log.exception("subagent_create: the worker would not launch")
            return CreateOutcome("unavailable", reason="launch_failed")
        payload = clean.as_payload()
        row = ComputeJob(
            id=uuid4(), backend_job_id=backend_job_id, task=clean.objective,
            artifact_id=None, platform=platform, conversation_id=conversation_id,
            conversation_type=conversation_type, requester_person_id=requester_person_id,
            created_at=self._clock(), state=ComputeJobState.PENDING, completed_at=None,
            result_url=None, result_summary=None, error=None,
            task_sha256=_sha(clean.objective),
            context_sha256=_sha(json.dumps(payload, sort_keys=True, ensure_ascii=False)),
            kind=SUBAGENT_KIND, tag_id=tag_id, payload=payload,
        )
        try:
            await self._jobs.create(row)
        except Exception:
            # A worker with no row would run and never be delivered or listed: stop it.
            log.exception("subagent_create: the job row was not written; stopping the worker")
            try:
                await worker.cancel(job_id=backend_job_id)
            except Exception:
                log.exception("subagent_create: the orphaned worker could not be stopped")
            return CreateOutcome("unavailable", reason="row_not_written")
        return CreateOutcome("started", id=str(row.id))

    async def recent(
        self, *, platform: str, conversation_id: str, person_id: str | None, clearance: Clearance,
    ) -> JobViews:
        """The jobs that are open to whoever is here, by their `clearance`, newest first. A job's
        document ids are listed to `person_id`, the one asking, only where they may read them, as
        `read` shows them; no one, no ids."""
        found, unsure = await open_jobs(
            self._jobs, self._worker, clearance, rooms=clearance.rooms, kind=SUBAGENT_KIND,
            since=self._clock() - LIST_WINDOW, limit=LIST_LIMIT + 1)
        jobs, here = found[:LIST_LIMIT], (platform, conversation_id)
        readable = await asyncio.gather(
            *(self._titles(here, job.row.result_document_ids, person_id) for job in jobs)
        )
        return JobViews(tuple(
            replace(self._view(job, titles=(), full=False), document_ids=tuple(i for i, _ in got))
            for job, got in zip(jobs, readable, strict=True)
        ), unsure, more=len(found) > LIST_LIMIT)

    async def read(
        self, *, platform: str, conversation_id: str, job_id: str, person_id: str | None,
        clearance: Clearance,
    ) -> JobView | None:
        """One job that is open to whoever is here, by their `clearance`, or None: unknown,
        malformed, closed, another kind's. Raises where nobody can tell. Its documents are shown to
        `person_id`, the one asking, only where they may read them."""
        job = await self._open(job_id, clearance)
        if job is None:
            return None
        row, live = job.row, _live(job)
        ids = (tuple(getattr(live, "document_ids", ())) if live is not None else ()) or (
            row.result_document_ids
        )
        readable = await self._titles((platform, conversation_id), ids, person_id)
        ids = tuple(i for i, _ in readable)
        titles = tuple(t for _, t in readable)
        view = self._view(job, titles=titles, full=True)
        checkpoint = self._checkpoint_text(row, live, ids, titles) or None
        return replace(view, document_ids=ids, checkpoint=checkpoint)

    async def cancel(
        self, *, platform: str, conversation_id: str, job_id: str, clearance: Clearance,
    ) -> tuple[JobView, bool] | None:
        """Claim the room's job before cancelling to avoid racing delivery. Distinguish a settled
        job from a new cancellation and return None for an unknown ID."""
        job = await self._open(job_id, clearance)
        if job is None or (
                job.row.platform, job.row.conversation_id) != (platform, conversation_id):
            return None
        row, worker = job.row, self._worker
        if row.state is ComputeJobState.PENDING:
            if worker is None:
                raise SubagentUnavailableError("no worker is attached")
            if await self._jobs.claim(row.id):
                try:
                    await worker.cancel(job_id=row.backend_job_id)
                except Exception:
                    # the row is ended below either way: a worker that would not stop must
                    # not leave a row the poller would still deliver
                    log.exception("subagent_cancel: the worker would not stop")
                await self._jobs.mark(
                    row.id, ComputeJobState.CANCELLED, completed_at=self._clock(),
                    error="it was cancelled", failure_reason="cancelled",
                )
                fresh = await self._jobs.get(row.id)
                return self._view(seen_now(fresh or row, worker), titles=()), True
        fresh = await self._jobs.get(row.id)
        return self._view(seen_now(fresh or row, worker), titles=()), False

    async def _open(self, job_id: str, clearance: Clearance) -> SeenJob | None:
        try:
            uid = UUID(str(job_id).strip())
        except (ValueError, TypeError, AttributeError):
            return None
        row = await self._jobs.get(uid)
        if row is None or row.kind != SUBAGENT_KIND:
            return None
        job = seen_now(row, self._worker)
        verdict = job_is_open(job, clearance)
        if verdict is None:
            raise LookupError("who may know of the job was not read")
        return job if verdict else None

    def _checkpoint_text(
        self, row: ComputeJob, live: Any, ids: tuple[str, ...], titles: Sequence[str],
    ) -> str:
        """Prefer live progress while a worker runs because persisted checkpoints can lag."""
        stored, kept = read_row(row.checkpoint, row.checkpoint_at)
        checkpoint = getattr(live, "checkpoint", None) or stored
        kept = tuple(getattr(live, "kept_files", ())) or kept
        padded = [*titles, *([""] * len(ids))]
        outputs = Outputs(
            documents=tuple((i, padded[n]) for n, i in enumerate(ids)), kept_files=kept,
            rounds=getattr(live, "rounds", None),
        )
        return render_checkpoint(
            checkpoint, outputs, title=job_title(row.payload, row.task), now=self._clock(),
            mode="read",
        )

    async def _titles(
        self, here: tuple[str, str], ids: tuple[str, ...], person_id: str | None,
    ) -> tuple[tuple[str, str], ...]:
        """Omit both ID and title when it cannot be confirmed that they may be read `here`."""
        documents = self._documents
        if documents is None or person_id is None or not ids:
            return ()

        async def one(raw: str) -> tuple[str, str] | None:
            try:
                out = await asyncio.wait_for(
                    documents.read(
                        platform=here[0], conversation_id=here[1],
                        document_id=UUID(raw), person_id=person_id,
                    ),
                    timeout=DOCUMENT_READ_TIMEOUT_S,
                )
                return (raw, str(out.title)) if out.status == "ok" else None
            except Exception:
                log.exception("subagent_read: document %s did not read back", raw)
                return None

        found = await asyncio.gather(*(one(raw) for raw in ids))
        return tuple(f for f in found if f is not None)

    def _view(self, job: SeenJob, *, titles: Sequence[str], full: bool = True) -> JobView:
        row = job.row
        age = max(0, int((self._clock() - row.created_at).total_seconds()))
        state = _state(row)
        rounds: int | None = None
        last_tool: str | None = None
        if state == "running" and self._worker is not None:
            if (live := _live(job)) is not None:
                rounds, last_tool = live.rounds, live.last_tool
            elif not job.unread:
                # the worker has ended (or this process forgot it) and the poller has not
                # delivered yet
                state = "finishing"
        report = (row.result_report or "")[: REPORT_CHARS if full else LIST_REPORT_CHARS] or None
        return JobView(
            id=str(row.id), state=state, title=job_title(row.payload, row.task),
            description=row.task if full else row.task[:LIST_DESCRIPTION_CHARS],
            age_seconds=age,
            rounds=rounds, last_tool=last_tool, report=report,
            document_ids=row.result_document_ids,
            document_titles=tuple(titles),
            # the controlled vocabulary only: `error` is free text a worker or a backend wrote
            failure=row.failure_reason if state in ("failed", "cancelled") else None,
            sources=(
                Lineage.of({ROW: (message(room_key(row.platform, row.conversation_id)),)}),
                *job.sources),
        )


def _live(job: SeenJob) -> Any:
    """What the worker of a job that still runs said of it, or None."""
    status = job.status
    return status if job.row.state is ComputeJobState.PENDING and status is not None \
        and status.running else None


def _state(row: ComputeJob) -> str:
    if row.state is ComputeJobState.PENDING:
        return "running"
    if row.state is ComputeJobState.FIRING:
        return "finishing"
    if row.state is ComputeJobState.DONE:
        return "done"
    if row.state is ComputeJobState.CANCELLED:
        return "cancelled"
    # `failed` with no failure reason and a report is a job that finished whose delivery did
    # not land; the work is real, so it is not reported as a failed job.
    if row.failure_reason is None and row.result_report:
        return "done"
    return "failed"


def _problem(brief: SubagentBrief) -> str:
    title = " ".join(brief.title.split())
    if not title:
        return "title is empty"
    if len(title) > TITLE_CHARS:
        return f"title is {len(title)} characters; keep it to {TITLE_CHARS} or fewer"
    if not brief.objective.strip():
        return "objective is empty"
    if not brief.deliverable.strip():
        return "deliverable is empty"
    for raw in brief.inputs:
        if workspace_path(raw) is None:
            return f"input {raw!r} is not a path inside the workspace"
    for raw in brief.document_ids:
        try:
            UUID(raw.strip())
        except (ValueError, AttributeError):
            return f"document_id {raw!r} is not a document id"
    for d in brief.decisions:
        if not (d.question.strip() and d.answer.strip() and d.by.strip()):
            return "each decision needs a question, an answer and who decided"
    return ""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
