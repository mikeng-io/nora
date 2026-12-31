"""In-memory doubles for computer tasks, sessions, exports, events, and browser tabs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from nora.domain.browser_tasks import BrowserTab
from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ensure_utc_job,
    normalise_compute_job,
)
from nora.domain.computer import (
    BrowseOutcome,
)
from nora.domain.computer_events import ComputerEvent, normalise_computer_event
from nora.domain.computer_exports import (
    SHARED_DESTINATIONS,
    ComputerExport,
    SharedPage,
    normalise_export,
)
from nora.domain.computer_rooms import task_rooms, work_rooms
from nora.domain.computer_sessions import (
    EXPIRED,
    OPEN,
    ComputerSession,
    ensure_utc_event,
    normalise_session,
)
from nora.domain.computer_tasks import TERMINAL, ComputerTask
from nora.domain.computer_vms import ScopedEndpoint
from nora.domain.documents import normalize_query
from nora.domain.lineage import room_key
from nora.domain.ports import (
    JobResult,
    JobStatus,
    LaunchRequest,
)


class FakeComputeBackend:
    """Default to immediate success. Script running polls to exercise both timing paths without
    timers and record each launch with its assigned ID."""

    def __init__(self) -> None:
        self._results: dict[str, JobResult] = {}
        self._polls_before_done: dict[str, int] = {}
        self.launched: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self._next_id = 1

    async def launch(self, *, request: LaunchRequest) -> str:
        job_id = f"job_{self._next_id:06d}"
        self._next_id += 1
        self.launched.append({
            "task": request.task, "artifact_id": request.artifact_id,
            "context": request.context, "job_id": job_id, "request": request,
        })
        self._results.setdefault(
            job_id,
            JobResult(
                status=JobStatus.SUCCEEDED,
                url="https://portal.example.net/artifacts/fake",
                summary="done",
            ),
        )
        self._polls_before_done.setdefault(job_id, 0)
        return job_id

    def set_result(self, *, job_id: str, result: JobResult, polls_before_done: int = 0) -> None:
        self._results[job_id] = result
        self._polls_before_done[job_id] = polls_before_done

    async def cancel(self, *, job_id: str) -> None:
        self.cancelled.append(job_id)

    async def poll(self, *, job_id: str) -> JobResult:
        if job_id not in self._results:
            return JobResult(status=JobStatus.FAILED, error="unknown job_id")
        if self._polls_before_done[job_id] > 0:
            self._polls_before_done[job_id] -= 1
            return JobResult(status=JobStatus.RUNNING)
        return self._results[job_id]


class FakeComputeJobStore:
    """One process's view: `_held` are the open jobs it leases. Leases never expire here; a job
    is free only once `release` gives it up, as at a clean stop."""

    def __init__(self) -> None:
        self._jobs: dict[UUID, ComputeJob] = {}
        self._held: set[UUID] = set()

    async def create(self, job: ComputeJob) -> None:
        if job.id in self._jobs:
            raise ValueError("compute job already exists")
        self._jobs[job.id] = normalise_compute_job(job)
        if job.state in (ComputeJobState.PENDING, ComputeJobState.FIRING):
            self._held.add(job.id)

    async def get(self, job_id: UUID) -> ComputeJob | None:
        return self._jobs.get(job_id)

    async def pending(
        self, *, limit: int, adopt_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        rows = [j for j in self._jobs.values() if j.state is ComputeJobState.PENDING]
        self._held.update(j.id for j in rows if j.kind in adopt_kinds)
        rows = [j for j in rows if j.id in self._held]
        rows.sort(key=lambda j: (j.created_at, str(j.id)))
        return rows[:limit]

    async def renew(self, job_ids: Any = None) -> set[UUID]:
        open_ = (ComputeJobState.PENDING, ComputeJobState.FIRING)
        return {i for i in self._held if self._jobs[i].state in open_
                and (job_ids is None or i in job_ids)}

    async def release(self) -> None:
        self._held.clear()

    async def room_jobs(
        self, *, rooms: Collection[str], kind: str, since: datetime, limit: int,
        after: ComputeJob | None = None,
    ) -> list[ComputeJob]:
        def place(j: ComputeJob) -> tuple[datetime, str]:
            return j.created_at, str(j.id)

        rows = [
            j for j in self._jobs.values()
            if j.kind == kind and room_key(j.platform, j.conversation_id) in rooms
            and (j.state in (ComputeJobState.PENDING, ComputeJobState.FIRING)
                 or (j.completed_at or j.created_at) >= since)
            and (after is None or place(j) < place(after))
        ]
        return sorted(rows, key=place, reverse=True)[:limit]

    async def kind_since(self, *, kind: str, since: Any) -> list[ComputeJob]:
        floor = ensure_utc_job(since, field="since")
        rows = [j for j in self._jobs.values() if j.kind == kind and j.created_at >= floor]
        rows.sort(key=lambda j: (j.created_at, str(j.id)))
        return rows

    async def set_checkpoint(self, backend_job_id: str, checkpoint: Any, at: Any) -> bool:
        stamp = ensure_utc_job(at, field="checkpoint_at")
        for job_id, job in self._jobs.items():
            if job.backend_job_id == backend_job_id and job.state is ComputeJobState.PENDING \
                    and job_id in self._held:
                self._jobs[job_id] = replace(
                    job, checkpoint={k: list(v) if isinstance(v, (list, tuple)) else v
                                     for k, v in checkpoint.items()},
                    checkpoint_at=stamp,
                )
                return True
        return False

    async def claim(self, job_id: UUID) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.state is not ComputeJobState.PENDING or job_id not in self._held:
            return False
        self._jobs[job_id] = replace(job, state=ComputeJobState.FIRING)
        return True

    async def mark(
        self, job_id: UUID, state: ComputeJobState, *,
        completed_at: Any = None, result_url: str | None = None,
        result_summary: str | None = None, error: str | None = None,
        failure_reason: str | None = None, result_report: str | None = None,
        result_document_ids: tuple[str, ...] | None = None,
        trace_id: str | None = None,
        checkpoint: Any = None, checkpoint_at: Any = None,
    ) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job_id not in self._held:
            return False
        if state not in (ComputeJobState.PENDING, ComputeJobState.FIRING):
            self._held.discard(job_id)
        validated_completed_at = (
            None if completed_at is None
            else ensure_utc_job(completed_at, field="completed_at")
        )
        self._jobs[job_id] = replace(
            job, state=state,
            completed_at=validated_completed_at if completed_at is not None else job.completed_at,
            result_url=result_url if result_url is not None else job.result_url,
            result_summary=result_summary if result_summary is not None else job.result_summary,
            error=error if error is not None else job.error,
            failure_reason=(
                failure_reason if failure_reason is not None else job.failure_reason
            ),
            result_report=result_report if result_report is not None else job.result_report,
            result_document_ids=(
                tuple(result_document_ids) if result_document_ids
                else job.result_document_ids
            ),
            trace_id=trace_id if trace_id is not None else job.trace_id,
            checkpoint=(
                {k: list(v) if isinstance(v, (list, tuple)) else v
                 for k, v in checkpoint.items()}
                if checkpoint is not None else job.checkpoint
            ),
            checkpoint_at=(
                ensure_utc_job(checkpoint_at, field="checkpoint_at")
                if checkpoint is not None and checkpoint_at is not None else job.checkpoint_at
            ),
        )
        return True

    async def sweep_firing(self, *, now: Any) -> list[ComputeJob]:
        return self._sweep(
            ComputeJobState.FIRING, now, "swept at boot: process crashed mid-delivery", "lost",
        )

    async def sweep_pending(
        self, *, now: Any, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        return self._sweep(
            ComputeJobState.PENDING, now,
            "swept at boot: lost track of this job across a restart", "lost",
            keep_kinds=keep_kinds,
        )

    def _sweep(
        self, state: ComputeJobState, now: Any, error: str, reason: str,
        *, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        """Return swept rows, not a count: boot recovery tells each requester it lost their job."""
        stamp = ensure_utc_job(now, field="now")
        swept: list[ComputeJob] = []
        for job_id, job in list(self._jobs.items()):
            if job.state is state and job.kind not in keep_kinds and job_id not in self._held:
                updated = replace(
                    job, state=ComputeJobState.FAILED, completed_at=stamp, error=error,
                    failure_reason=reason,
                )
                self._jobs[job_id] = updated
                swept.append(updated)
        return swept

    async def aclose(self) -> None:
        pass




class FakeComputerExportStore:
    """A recording failure follows an actual export and still requires a reply. An unreadable owner
    must prevent revision."""

    def __init__(self) -> None:
        self.exports: list[ComputerExport] = []
        self.fail_record = False
        self.fail_read = False

    async def record(self, export: ComputerExport) -> None:
        if self.fail_record:
            raise RuntimeError("fake computer_exports record failure")
        if any(e.id == export.id for e in self.exports):
            raise RuntimeError("duplicate id")
        self.exports.append(normalise_export(export))

    async def for_artifact(self, *, artifact_id: str) -> ComputerExport | None:
        if self.fail_read:
            raise RuntimeError("fake computer_exports read failure")
        rows = [e for e in self.exports if e.artifact_id == artifact_id]
        rows.sort(key=lambda e: (e.created_at, str(e.id)))
        return rows[0] if rows else None

    def _shared(self, rooms: frozenset[tuple[str, str]]) -> list[ComputerExport]:
        if self.fail_read:
            raise RuntimeError("fake computer_exports read failure")
        return [e for e in self.exports if e.destination in SHARED_DESTINATIONS
                and (e.platform, e.conversation_id) in rooms]

    async def list_shared(
        self, *, rooms: frozenset[tuple[str, str]], limit: int, offset: int, query: str = "",
    ) -> SharedPage:
        newest: dict[str, ComputerExport] = {}
        for e in sorted(self._shared(rooms), key=lambda e: (e.created_at, e.id.int)):
            newest[e.artifact_id or str(e.id)] = e
        needle = normalize_query(query).lower()
        rows = [e for e in newest.values() if needle in e.title.lower()]
        rows.sort(key=lambda e: (-e.created_at.timestamp(), str(e.id)))
        limit, offset = max(limit, 0), max(offset, 0)
        return SharedPage(items=tuple(rows[offset:offset + limit]), total=len(rows))

    async def page_shared(
        self, *, rooms: frozenset[tuple[str, str]], limit: int, as_of: datetime,
        after: tuple[datetime, UUID] | None = None,
    ) -> tuple[ComputerExport, ...]:
        newest: dict[str, ComputerExport] = {}
        for e in sorted(self._shared(rooms), key=lambda e: (e.created_at, e.id.int)):
            if e.created_at <= as_of:
                newest[e.artifact_id or str(e.id)] = e
        rows = sorted(newest.values(), key=lambda e: (-e.created_at.timestamp(), e.id.int))
        if after is not None:
            at, last_id = after
            rows = [e for e in rows
                    if e.created_at < at or (e.created_at == at and e.id.int > last_id.int)]
        return tuple(rows[:max(limit, 0)])

    async def shared_link(
        self, *, artifact_id: str, rooms: frozenset[tuple[str, str]],
    ) -> ComputerExport | None:
        rows = [e for e in self._shared(rooms)
                if e.destination == "link" and e.artifact_id == artifact_id]
        return max(rows, key=lambda e: (e.created_at, e.id.int)) if rows else None

    async def shared_attachment(
        self, *, export_id: UUID, rooms: frozenset[tuple[str, str]],
    ) -> ComputerExport | None:
        return next((e for e in self._shared(rooms)
                     if e.destination == "chat" and e.id == export_id), None)


def _from_rooms(row: ComputerEvent | ComputerSession, rooms: Collection[str]) -> bool:
    named = work_rooms(row.platform, row.conversation_id, row.actor)
    return bool(named) and set(named) <= set(rooms)


class FakeComputerEventStore:
    """Keep operation and phase unique. Failed start recording blocks execution, while failed finish
    recording still requires an answer."""

    def __init__(self, *, sessions: FakeComputerSessionStore | None = None) -> None:
        self._sessions = sessions
        self.events: list[ComputerEvent] = []
        self.fail: set[str] = set()
        # Set to an unset `asyncio.Event` to make a `finished` append wait on
        # it: a slow write a second cancellation can land on.
        self.hold_finished: asyncio.Event | None = None

    async def append(self, event: ComputerEvent) -> None:
        if event.phase == "finished" and self.hold_finished is not None:
            await self.hold_finished.wait()
        if event.phase in self.fail:
            raise RuntimeError("fake computer_events append failure")
        if any((e.operation_id, e.phase) == (event.operation_id, event.phase)
               for e in self.events):
            raise RuntimeError("duplicate (operation_id, phase)")
        self.events.append(normalise_computer_event(event))

    async def orphaned_starts(self, *, older_than: datetime, limit: int) -> list[ComputerEvent]:
        done = {e.operation_id for e in self.events if e.phase == "finished"}
        rows = [e for e in self.events if e.phase == "started"
                and e.operation_id not in done and e.created_at < older_than]
        rows.sort(key=lambda e: e.created_at)
        return rows[:limit]

    def finished(self) -> list[ComputerEvent]:
        """The `finished` rows, in order: what a test asserts outcomes on."""
        return [e for e in self.events if e.phase == "finished"]

    def _on(self, scopes: Collection[str]) -> list[ComputerEvent]:
        moved = {s.scope for s in self._sessions.sessions.values()
                 if s.workspace_scope in scopes} if self._sessions is not None else set()
        return [e for e in self.events if e.scope in moved or e.scope in scopes]

    async def for_scope(
        self, *, scopes: Collection[str], rooms: Collection[str], since: datetime, limit: int,
    ) -> list[ComputerEvent]:
        rows = [e for e in self._on(scopes) if e.created_at >= since
                and _from_rooms(e, rooms)]
        return sorted(rows, key=lambda e: e.created_at, reverse=True)[:limit]

    async def for_session(
        self, *, session_id: UUID, rooms: Collection[str], limit: int,
    ) -> list[ComputerEvent]:
        rows = [e for e in self.events if e.session_id == session_id and _from_rooms(e, rooms)]
        rows.sort(key=lambda e: e.created_at, reverse=True)
        return rows[:limit]

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
        platform: str | None = None,
    ) -> list[ComputerEvent]:
        rows = [
            e for e in self.events
            if e.conversation_id == conversation_id and e.created_at >= since
            and (platform is None or e.platform == platform)
        ]
        rows.sort(key=lambda e: e.created_at, reverse=True)
        return rows[:limit]


class FakeComputerSessionStore:
    """Allow one open session per room. Expire by comparing last activity and preserve history. A
    simulated outage raises on every call."""

    def __init__(self, *, tasks: FakeComputerTaskStore | None = None) -> None:
        self.sessions: dict[UUID, ComputerSession] = {}
        self._tasks = tasks
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise RuntimeError("fake computer_sessions failure")

    async def continue_or_open(
        self, *, platform: str, conversation_id: str, scope: str, objective: str,
        actor: str, tag_id: str, now: datetime, open_new: bool = True,
    ) -> tuple[ComputerSession, bool] | None:
        self._check()
        now = ensure_utc_event(now, field="now")
        for sid, s in sorted(self.sessions.items(),
                             key=lambda item: (item[1].last_activity_at, item[0].int),
                             reverse=True):
            if (s.workspace_scope, s.platform, s.conversation_id, s.status) == (
                    scope, platform, conversation_id, OPEN):
                touched = replace(s, updated_at=max(s.updated_at, now),
                                  last_activity_at=max(s.last_activity_at, now))
                self.sessions[sid] = touched
                return touched, False
        if not open_new:
            return None
        opened = normalise_session(ComputerSession(
            id=uuid4(), platform=platform, conversation_id=conversation_id, scope=scope,
            objective=objective, status=OPEN, created_at=now, updated_at=now,
            last_activity_at=now, actor=actor, created_by_tag=tag_id,
        ))
        self.sessions[opened.id] = opened
        return opened, True

    async def open_sessions(self, *, limit: int) -> list[ComputerSession]:
        self._check()
        rows = sorted((s for s in self.sessions.values() if s.status == OPEN),
                      key=lambda s: s.last_activity_at)
        return rows[:limit]

    async def for_scope(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[ComputerSession]:
        self._check()
        rows = sorted(
            (s for s in self.sessions.values()
             if s.workspace_scope in scopes and _from_rooms(s, rooms)),
            key=lambda s: s.last_activity_at, reverse=True,
        )
        return rows[:limit]

    async def used_beside(self, *, scope: str, rooms: Collection[str]) -> bool:
        self._check()
        asked = [task_rooms(t.origin)
                 for t in (self._tasks.rows.values() if self._tasks is not None else ())
                 if t.scope == scope and t.kind != "maintenance"]
        return any(not named or not set(named) <= set(rooms) for named in asked) or any(
            f"{s.platform}:{s.conversation_id}" not in rooms for s in self.sessions.values()
            if s.workspace_scope == scope)

    async def note_resources(
        self, session_id: UUID, *, tmux: Sequence[str], now: datetime,
    ) -> None:
        self._check()
        s = self.sessions.get(session_id)
        if s is None or s.status != OPEN:
            return
        held = list(s.held_tmux)
        merged = held + [n for n in dict.fromkeys(tmux) if n not in held]
        if merged == held:
            return
        self.sessions[session_id] = replace(
            s, stopped_at_detail={**s.stopped_at_detail, "tmux": merged[:20]},
            updated_at=max(s.updated_at, ensure_utc_event(now, field="now")),
        )

    async def expire(
        self, session_id: UUID, *, seen_last_activity_at: datetime, reason: str,
        now: datetime,
    ) -> ComputerSession | None:
        self._check()
        s = self.sessions.get(session_id)
        seen = ensure_utc_event(seen_last_activity_at, field="seen_last_activity_at")
        if s is None or s.status != OPEN or s.last_activity_at != seen:
            return None
        now = ensure_utc_event(now, field="now")
        expired = replace(s, status=EXPIRED, expired_at=now, expired_reason=reason,
                          updated_at=max(s.updated_at, now))
        self.sessions[session_id] = expired
        return expired




class FakeBrowserRunner:
    """`BrowserRunner` that answers a set outcome and records every call
    (scope, objective, start_url), for the `web_browse` tool's tests."""

    def __init__(self, outcome: BrowseOutcome | None = None) -> None:
        self.outcome = outcome or BrowseOutcome(status="ok", answer="done", steps=1)
        self.calls: list[tuple[str, str, str | None, UUID | None]] = []

    async def browse(self, *, scope: str, objective: str,
                     start_url: str | None = None,
                     task_id: UUID | None = None,
                     record: object = None) -> BrowseOutcome:
        self.calls.append((scope, objective, start_url, task_id))
        return self.outcome




class FakeScopeEndpoints:
    """`ScopeEndpoints` over an in-memory map a test sets:
    `by_scope[scope] = ScopedEndpoint(...)`; a scope with no entry is
    unresolvable (unavailable), never routed elsewhere."""

    def __init__(self) -> None:
        self.by_scope: dict[str, ScopedEndpoint] = {}

    async def resolve(self, scope: str):
        return self.by_scope.get(scope)

    async def registered(self) -> tuple[str, ...]:
        return tuple(sorted(self.by_scope))


class FakeComputerTaskStore:
    """Claim only queued rows and finish only running rows. Cancel queued jobs but flag running
    jobs. File deferred jobs and stamp delivery atomically to mirror the shared transaction."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None,
                 outbox: Any = None) -> None:
        self.rows: dict[UUID, ComputerTask] = {}
        self._clock = clock or (lambda: datetime.now(UTC))
        self._scope_locks: dict[str, asyncio.Lock] = {}
        self._outbox = outbox
        self.filed_jobs: list[Any] = []
        self._delivery_lock = asyncio.Lock()

    def _save(self, task: ComputerTask) -> ComputerTask:
        self.rows[task.id] = task
        return task

    async def enqueue(self, task: ComputerTask) -> ComputerTask:
        return self._save(task)

    async def enqueue_and_try_claim(
        self, task: ComputerTask, *, now: datetime, queue_if_busy: bool = True,
    ) -> tuple[ComputerTask, bool]:
        async with self._scope_locks.setdefault(task.scope, asyncio.Lock()):
            busy = any(
                t.scope == task.scope and t.status in ("queued", "running")
                for t in self.rows.values())
            if not busy:
                claimed = self._save(replace(
                    task, status="running", started_at=now, updated_at=now))
                return claimed, True
            if not queue_if_busy:
                return task, False
            return self._save(task), False

    async def get(self, task_id: UUID) -> ComputerTask | None:
        return self.rows.get(task_id)

    async def claim(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        task = self.rows.get(task_id)
        if task is None or task.status != "queued":
            return None
        return self._save(replace(task, status="running", started_at=now,
                                  updated_at=now))

    async def try_claim_head(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        task = self.rows.get(task_id)
        if task is None:
            return None
        # The same serialization the SQL store takes on the scope's
        # advisory lock: two claims of one scope never interleave their
        # check and write.
        async with self._scope_locks.setdefault(task.scope, asyncio.Lock()):
            task = self.rows.get(task_id)
            if task is None or task.status != "queued":
                return None
            blocked = any(
                t.scope == task.scope and (
                    t.status == "running"
                    or (t.status == "queued"
                        and (t.created_at, str(t.id)) < (task.created_at, str(task.id))))
                for t in self.rows.values())
            if blocked:
                return None
            return await self.claim(task_id, now=now)

    async def finish(self, task_id: UUID, *, status: str,
                     result: Mapping[str, Any], now: datetime) -> None:
        task = self.rows.get(task_id)
        if task is None or task.status != "running":
            return
        self._save(replace(task, status=status, result=dict(result),
                           finished_at=now, updated_at=now))

    async def request_cancel(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        task = self.rows.get(task_id)
        if task is None or task.status not in ("queued", "running"):
            return task
        if task.status == "queued":
            return self._save(replace(
                task, status="cancelled", cancel_requested_at=now,
                finished_at=now, updated_at=now))
        return self._save(replace(
            task, cancel_requested_at=task.cancel_requested_at or now,
            updated_at=now))

    async def interrupted(self, *, older_than: datetime, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(self.rows.values(), key=lambda t: t.created_at)
                if t.status == "running"
                and t.started_at is not None and t.started_at < older_than][:limit]

    async def mark_interrupted(self, task_id: UUID, *, now: datetime,
                             reason: str) -> None:
        task = self.rows.get(task_id)
        if task is None or task.status != "running":
            return
        self._save(replace(task, status="interrupted", result={"reason": reason},
                           finished_at=now, updated_at=now))

    async def open_for_scope(self, scope: str, *, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(self.rows.values(), key=lambda t: (t.created_at, str(t.id)))
                if t.scope == scope and t.status in ("queued", "running")][:limit]

    async def open_in_rooms(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[ComputerTask]:
        return [t for t in sorted(self.rows.values(), key=lambda t: t.created_at)
                if t.scope in scopes and t.status in ("queued", "running")
                and task_rooms(t.origin) and set(task_rooms(t.origin)) <= set(rooms)][:limit]

    async def open_scopes(self, *, limit: int) -> list[str]:
        return sorted({t.scope for t in self.rows.values()
                       if t.status in ("queued", "running")})[:limit]

    async def mark_delivered(self, task_id: UUID, *, now: datetime) -> None:
        task = self.rows.get(task_id)
        if task is not None:
            self._save(replace(task, delivered_at=now, updated_at=now))

    async def elect_delivery(self, task_id: UUID, *, now: datetime,
                             job: Any = None) -> ComputerTask | None:
        async with self._delivery_lock:
            task = self.rows.get(task_id)
            if task is None or task.delivered_at is not None \
                    or task.status not in TERMINAL:
                return None
            if job is not None and self._outbox is not None:
                previous = self._outbox._jobs.get(job.id)
                try:
                    await self._outbox.create(job)
                except BaseException:
                    if previous is None:
                        self._outbox._jobs.pop(job.id, None)
                    else:
                        self._outbox._jobs[job.id] = previous
                    raise
            task = self._save(replace(task, delivered_at=now, updated_at=now))
            if job is not None:
                self.filed_jobs.append(job)
            return task

    async def undelivered(self, *, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(
            self.rows.values(), key=lambda t: t.finished_at or t.updated_at)
            if t.status in TERMINAL and t.delivered_at is None][:limit]


class FakeBrowserTabStore:
    """In-memory `BrowserTabStore`; `expire_instance` does the same
    compare-and-set move the SQL store does."""

    def __init__(self) -> None:
        self.rows: dict[UUID, BrowserTab] = {}

    def _save(self, tab: BrowserTab) -> BrowserTab:
        self.rows[tab.id] = tab
        return tab

    async def bind(self, tab: BrowserTab) -> BrowserTab:
        return self._save(tab)

    async def get(self, tab_id: UUID) -> BrowserTab | None:
        return self.rows.get(tab_id)

    async def for_scope(self, scope: str, *, limit: int) -> list[BrowserTab]:
        rows = [t for t in self.rows.values() if t.scope == scope]
        rows.sort(key=lambda t: t.last_activity_at, reverse=True)
        return rows[:limit]

    async def for_rooms(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[BrowserTab]:
        rows = [t for t in self.rows.values()
                if t.scope in scopes and t.rooms and set(t.rooms) <= set(rooms)]
        rows.sort(key=lambda t: t.last_activity_at, reverse=True)
        return rows[:limit]

    async def for_task(self, scope: str, task_id: UUID) -> list[BrowserTab]:
        return [t for t in self.rows.values() if t.scope == scope and t.task_id == task_id]

    async def open_for_scope(self, scope: str, *, instance: str) -> list[BrowserTab]:
        return [t for t in self.rows.values()
                if t.scope == scope and t.instance == instance and t.status == "open"]

    async def touch(self, tab_id: UUID, *, now: datetime,
                    url: str = "", title: str = "", segment_id: UUID | None = None,
                    rooms: Sequence[str] | None = None) -> None:
        tab = self.rows.get(tab_id)
        if tab is None or tab.status != "open":
            return
        self._save(replace(
            tab, last_activity_at=now,
            last_url=url or tab.last_url, last_title=title or tab.last_title,
            detail={**dict(tab.detail), **({"segment_id": str(segment_id)}
                                         if segment_id is not None else {}),
                    **({"rooms": list(rooms)} if rooms is not None else {})}))

    async def set_status(self, tab_id: UUID, *, status: str, now: datetime,
                         reason: str = "") -> None:
        tab = self.rows.get(tab_id)
        if tab is not None:
            detail = {**dict(tab.detail), "close_reason": reason,
                      "closed_at": now.isoformat()}
            self._save(replace(tab, status=status, detail=detail))

    async def open_scopes(self, *, limit: int) -> list[str]:
        return sorted({t.scope for t in self.rows.values()
                       if t.status == "open"})[:limit]

    async def expire_instance(self, *, scope: str, instance: str,
                              now: datetime) -> int:
        stale = [t for t in self.rows.values()
                 if t.scope == scope and t.status == "open"
                 and t.instance != instance]
        for tab in stale:
            self._save(replace(tab, status="expired", detail={
                **dict(tab.detail), "closed_at": now.isoformat(),
                "close_reason": "the VM instance changed"}))
        return len(stale)
