"""Deliver finished compute jobs through `FirePath.speak` after the backend reports completion."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from nora.access import IdentityAccess
from nora.agent.before_sending import BeforeSending
from nora.app.fire import FAILED_ERROR, FAILED_POLICY, SENT, WAITS, compute_occasion
from nora.app.loop_nudges import LoopNudges
from nora.domain.checkpoint import read_row
from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ComputeJobStore,
    DocumentReadBack,
    ReadBackDocument,
    job_sources,
)
from nora.domain.events import Event
from nora.domain.external_files import render_file_links
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.ports import (
    BlobStore,
    ComputeBackend,
    JobResult,
    JobStatus,
    MediaObjectStore,
)
from nora.domain.room_hold import HoldLost
from nora.domain.subagent import job_title
from nora.domain.work_nudges import WorkKind, send_nudge
from nora.engagement.slots import ConversationSlots, Key
from nora.language.checkpoint_render import render_checkpoint
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, failed, poll_span
from nora.persons import Persons
from nora.platform.bridge.contract import MAX_ATTACHMENTS
from nora.policy import Policy

log = logging.getLogger("nora.app.compute_poller")

BATCH_LIMIT = 50
#: A job may bring a file, and the turn that tells of them may add one of its own.
_TOLD_TOGETHER = MAX_ATTACHMENTS - 1

# Count busy destinations separately because the job stays pending and unclaimed for the next tick.
DEFERRED = "deferred"


class DocumentReader(Protocol):
    """The read `DocumentService.read` already is: one document, as its room sees it and as
    `person_id` may read it."""

    async def read(
        self, *, platform: str, conversation_id: str, document_id: UUID | None = None,
        handle: str = "", person_id: str | None = None,
    ) -> Any: ...


@runtime_checkable
class ResultFetcher(Protocol):
    """A backend whose finished result needs one more fetch before delivery (the video
    backend: the clip's bytes). Called only while the room's slot is held, so a deferred
    delivery never fetches; RUNNING means "not yet, ask again next tick"."""

    async def fetch_result(self, *, job_id: str, result: JobResult) -> JobResult: ...


def _one_occasion(events: list[Event]) -> Event:
    """Jobs of one room and requester that finished together, as ONE occasion."""
    if len(events) == 1:
        return events[0]
    parts = "\n\n".join(
        f"Job {n}:\n{render_file_links(e.body)}" for n, e in enumerate(events, 1))
    return replace(
        events[0],
        body=f"{len(events)} jobs finished together; tell the room about all of them in "
        f"one message.\n\n{parts}",
        document_urls=tuple(u for e in events for u in e.document_urls),
        attached_urls=tuple(u for e in events for u in e.attached_urls),
        attachments=tuple(a for e in events for a in e.attachments),
        media_blobs=tuple(b for e in events for b in e.media_blobs),
        sources=tuple(s for e in events for s in e.sources),
    )


class ComputeJobPoller:
    def __init__(
        self,
        *,
        store: ComputeJobStore,
        backends: Mapping[str, ComputeBackend],
        speak: Callable[[Event], Awaitable[str]],
        sending: BeforeSending,
        slots: ConversationSlots,
        metrics: Metrics,
        tick_seconds: float,
        clock: Callable[[], datetime],
        policy: Policy,
        documents: DocumentReader | None = None,
        blobs: BlobStore | None = None,
        media: MediaObjectStore | None = None,
        access: Any = None,
        persons: Any = None,
        durable_kinds: frozenset[str] = frozenset(),
        nudges: LoopNudges | None = None,
    ) -> None:
        self._nudges = nudges or LoopNudges(clock)
        self._pause = self._nudges.pause(WorkKind.JOB_RESULT)
        # Results this look could not say, by their backend's id for the job.
        self._unsaid: list[str] = []
        self._store = store
        # Kinds any process can poll, adopted once their owner's lease is free or expired.
        self._durable_kinds = durable_kinds
        # Recheck grants at delivery because the room or requester may disappear while work runs.
        self._policy = policy
        self._persons = persons
        # The selected backend's verdict at DELIVERY time — an unavailable
        # authority refuses like a revocation; nothing delivers on a guess.
        self._access = access
        self._file_access: Any = None
        # Nora's own storage for a result that carries its artifact's bytes (a video clip):
        # the blob store holds the bytes, the media index the row `media_search` finds.
        self._blobs = blobs
        self._media = media
        # Leave unknown job kinds alone because only their owning backend can determine the outcome.
        self._backends = dict(backends)
        self._documents = documents
        self._unowned: set[UUID] = set()
        self._speak = speak
        self._sending = sending
        self._slots = slots
        self._metrics = metrics
        self._tick_seconds = tick_seconds
        self._clock = clock

    def _access_or_files(self) -> Any:
        if self._access is not None:
            return self._access
        if self._file_access is None:
            self._file_access = IdentityAccess.for_files(
                persons=self._persons
                if self._persons is not None
                else Persons(by_person={}, index={}),
                policy=self._policy,
            )
        return self._file_access

    async def tick(self) -> None:
        self._unsaid = []
        pending = await self._store.pending(limit=BATCH_LIMIT, adopt_kinds=self._durable_kinds)
        # One conversation and requester hears about the jobs that finished together once,
        # not once per job: a restart that closes N queued jobs would otherwise start N turns
        # and send N near-identical messages.
        groups: dict[tuple[str, str, str | None], list[ComputeJob]] = {}
        for job in pending:
            groups.setdefault(
                (job.platform, job.conversation_id, job.requester_person_id), [],
            ).append(job)
        for jobs in groups.values():
            try:
                await self._deliver(jobs)
            except Exception:
                log.exception(
                    "compute jobs %s failed while polling/delivering; the rest "
                    "of the tick continues", [str(job.id) for job in jobs],
                )
                self._metrics.inc("nora_errors_total", stage="compute_poller")
        if self._unsaid:
            # Once a look, at this loop's own pace: every look polls each open job's provider.
            send_nudge(self._nudges, WorkKind.JOB_RESULT, self._unsaid[0],
                       self._clock() + timedelta(seconds=self._tick_seconds))

    async def left(self, backend_job_id: str) -> datetime | None:
        """When this job, or any when none is named, is asked about again; None once ended."""
        if not await self._store.job_open(backend_job_id):
            return None
        return self._clock() + timedelta(seconds=self._tick_seconds)

    async def _names_audience(self, job: ComputeJob) -> bool:
        """Whether the room is for people it names, so that all of them may open a document."""
        try:
            (people,) = await self._access_or_files().audiences(
                [(job.platform, job.conversation_id)])
        except Exception as exc:  # noqa: BLE001 — an unchecked room is promised nothing
            log.error("compute job %s: its room's people unread: %s", job.id, type(exc).__name__)
            return False
        return bool(people)

    async def _read_back(
        self, job: ComputeJob, ids: tuple[str, ...],
    ) -> DocumentReadBack | None:
        """Leave unreadable or audience-hidden documents out whole. None for a DM means not read."""
        room = job.conversation_type != "dm"
        if self._documents is None or (room and not await self._names_audience(job)):
            return DocumentReadBack() if room else None
        found: list[ReadBackDocument] = []
        missing: list[str] = []
        for raw in ids:
            try:
                out = await self._documents.read(
                    platform=job.platform, conversation_id=job.conversation_id,
                    document_id=UUID(raw), person_id=job.requester_person_id,
                )
                ok = out.status == "ok"
            except Exception:
                log.exception("compute job %s: document %s did not read back", job.id, raw)
                ok = False
            if ok:
                found.append(ReadBackDocument(raw, out.title, out.url))
            elif not room:
                missing.append(raw)
        return DocumentReadBack(tuple(found), tuple(missing))

    async def _keep(self, job: ComputeJob, result: JobResult) -> MediaBlob | None:
        """Store it as a generated image; a failure loses the library entry, never delivery."""
        data = result.media
        if result.status is not JobStatus.SUCCEEDED or not data:
            return None
        media_type = result.media_type or "video/mp4"
        payload = job.payload or {}
        prompt = str(payload.get("prompt") or job.task)
        title = prompt[:80] or "generated video"
        sha256 = ""
        saved = False
        try:
            if self._blobs is not None and self._media is not None:
                sha256 = await self._blobs.put(data=data)
                saved = await self._media.save(obj=MediaObject(
                    sha256=sha256, media_type=media_type, size=len(data), source="generated",
                    description=prompt, title=title,
                    provenance={
                        "prompt": prompt, "title": title, "description": prompt,
                        "model": str(payload.get("model") or ""),
                        "kind": job.kind, "job_id": str(job.id),
                        "backend_job_id": job.backend_job_id,
                        "resolution": payload.get("resolution"),
                        "duration": payload.get("duration"), "ratio": payload.get("ratio"),
                        "platform": job.platform, "conversation_id": job.conversation_id,
                    },
                    created_at_ms=int(self._clock().timestamp() * 1000),
                ))
        except Exception:
            log.exception("compute job %s: its result could not be kept", job.id)
            saved = False
        if not saved:
            log.warning(
                "compute job %s: the result is attached but NOT kept in the library "
                "(blob store or media index %s)", job.id,
                "not wired" if self._blobs is None or self._media is None else "refused",
            )
            self._metrics.inc("nora_video_clip_keep_total", outcome="unstored")
            return None
        self._metrics.inc("nora_video_clip_keep_total", outcome="stored")
        return MediaBlob(sha256=sha256, media_type=media_type, size=len(data))

    def _occasion(
        self, job: ComputeJob, result: Any, readback: Any, kept: MediaBlob | None = None,
    ) -> Event:
        """Include the last checkpoint only for stopped jobs."""
        stored, kept_files = read_row(result.checkpoint, None)
        text = ""
        if result.status is not JobStatus.SUCCEEDED and stored is not None:
            text = render_checkpoint(
                stored, None, title=job_title(job.payload, job.task), now=self._clock(),
                mode="delivery",
            )
        return compute_occasion(
            job, result, readback, checkpoint=text, kept_files=kept_files, kept=kept,
        )

    async def _finished(self, jobs: list[ComputeJob]) -> list[tuple[ComputeJob, JobResult]]:
        """The jobs their backend says stopped; a kind with no backend is left alone."""
        done: list[tuple[ComputeJob, JobResult]] = []
        for job in jobs:
            backend = self._backends.get(job.kind)
            if backend is None:
                if job.id not in self._unowned:
                    self._unowned.add(job.id)
                    log.warning(
                        "compute job %s has kind %r and no backend is wired for it; left pending",
                        job.id, job.kind,
                    )
                continue
            try:
                result = await backend.poll(job_id=job.backend_job_id)
            except Exception:  # noqa: BLE001 — one row's failure must not strand its siblings
                self._row_error(job, "poll")
                continue
            if result.status is not JobStatus.RUNNING:
                done.append((job, result))
        return done

    def _row_error(self, job: ComputeJob, stage: str) -> None:
        """One row failed alone: logged and counted, and its siblings carry on."""
        log.exception("compute job %s failed while %s; its siblings continue", job.id, stage)
        self._metrics.inc("nora_errors_total", stage="compute_poller")

    async def _mark(
        self, job: ComputeJob, state: ComputeJobState, outcome: str, **fields: Any,
    ) -> None:
        """End one row. A failed write leaves that row to recovery and spares the rest."""
        try:
            await self._store.mark(job.id, state, completed_at=self._clock(), **fields)
        except Exception:  # noqa: BLE001 — one row's failure must not strand its siblings
            self._row_error(job, "marking")
            return
        self._metrics.inc("nora_compute_jobs_delivered_total", outcome=outcome)

    async def _deliver(self, jobs: list[ComputeJob]) -> None:
        """Deliver one room's finished jobs, for one requester, as one occasion."""
        ended = await self._finished(jobs)
        finished = ended[:_TOLD_TOGETHER]
        if not finished:
            return
        self._unsaid.extend(job.backend_job_id for job, _ in ended[_TOLD_TOGETHER:])
        first = finished[0][0]
        slot: Key = (first.platform, first.conversation_id)
        hold = await self._slots.try_acquire(slot)
        if hold is None:
            log.info("compute jobs deferred: slot held (%d)", len(finished))
            for job, _ in finished:
                self._metrics.inc("nora_compute_jobs_delivered_total", outcome=DEFERRED)
                self._unsaid.append(job.backend_job_id)
            return
        taken: list[ComputeJob] = []
        claimed: list[tuple[ComputeJob, JobResult, Event]] = []
        outcome: str | None = None
        try:
            with poll_span("compute.deliver", **{
                TRACE_KIND: "generation", "nora.jobs": len(finished),
            }):
                outcome = await hold.run(self._speak_held(first, finished, taken, claimed))
                if outcome not in (SENT, WAITS, None):
                    failed(outcome)
        except HoldLost:
            log.warning("compute jobs %s: the room's hold was lost mid-delivery",
                        [str(job.id) for job in taken])
            outcome = FAILED_ERROR
        finally:
            await self._slots.release_and_dispatch(slot)
        if outcome == WAITS or (outcome != SENT and hold.lost and not hold.spoke):
            # Nothing reached the room before the hold was lost, or before anybody could tell who
            # is there: the jobs wait for the next tick.
            for job in taken:
                await self._requeue(job)
            return
        # Use the shared success constant because this comparison determines the durable
        # delivery state.
        state = ComputeJobState.DONE if outcome == SENT else ComputeJobState.FAILED
        for job, result, _ in claimed:
            await self._mark(
                job, state, outcome or FAILED_ERROR,
                result_url=result.url, result_summary=result.summary,
                error=result.error, failure_reason=result.failure_reason,
                result_report=result.report,
                result_document_ids=result.document_ids or None,
                trace_id=result.trace_id,
                checkpoint=result.checkpoint, checkpoint_at=result.checkpoint_at,
            )

    async def _speak_held(
        self, first: ComputeJob, finished: list[tuple[ComputeJob, JobResult]],
        taken: list[ComputeJob], claimed: list[tuple[ComputeJob, JobResult, Event]],
    ) -> str | None:
        """Check access, claim (into `taken`), prepare (into `claimed`) and speak; None: nothing."""
        verdict = await self._access_or_files().permitted(
            platform=first.platform, conversation_id=first.conversation_id,
            person_id=first.requester_person_id,
        )
        if not verdict.allowed:
            # Close revoked jobs before fetching, claiming or speaking.
            failed(FAILED_POLICY)
            log.warning(
                "compute jobs not delivered: %s is no longer allowed in %s",
                first.requester_person_id, first.conversation_id,
            )
            for job, _ in finished:
                await self._close(job, "the room or requester is no longer allowed")
            return None
        finished = [ended for ended in finished if await self._open_here(*ended)]
        ready = await self._claimed(finished, taken)
        # Speak only for jobs still ours: a peer may have recovered one while this process
        # stalled past its lease.
        held = await self._store.renew([job.id for job, _, _ in ready]) if ready else set()
        claimed.extend(c for c in ready if c[0].id in held)
        if not claimed:
            return None
        try:
            return await self._speak(_one_occasion([event for _, _, event in claimed]))
        except Exception:
            # A raised turn is a delivery error, never a retry: at-most-once holds, and
            # each row still ends on its own.
            log.exception(
                "compute jobs %s: the delivery turn raised", [str(j.id) for j, _, _ in claimed],
            )
            self._metrics.inc("nora_errors_total", stage="compute_poller")
            return FAILED_ERROR

    async def _close(self, job: ComputeJob, error: str) -> None:
        """End a job that its room is not told of."""
        try:
            claimed_here = await self._store.claim(job.id)
        except Exception:  # noqa: BLE001 — one row's failure must not strand its siblings
            self._row_error(job, "claiming")
            return
        if claimed_here:
            await self._mark(job, ComputeJobState.FAILED, FAILED_POLICY, error=error,
                             failure_reason=FAILED_POLICY)
        else:
            self._metrics.inc("nora_compute_jobs_delivered_total", outcome=FAILED_POLICY)

    async def _open_here(self, job: ComputeJob, result: JobResult) -> bool:
        """Whether everybody in the room may know it; if not it ends untold, or waits for a tick."""
        answer = await self._sending.there(
            job.platform, job.conversation_id, *job_sources(job, result.sources),
            direct=job.conversation_type == "dm")
        if answer == "closed":
            log.warning("compute job %s not delivered: somebody there may not know it", job.id)
            await self._close(job, "not everybody in the room may know it")
        elif answer == "unsure":
            self._metrics.inc("nora_compute_jobs_delivered_total", outcome=DEFERRED)
            self._unsaid.append(job.backend_job_id)
        return answer == "open"

    async def _requeue(self, job: ComputeJob) -> None:
        """Return a claimed job to pending, unsaid, for the next tick to deliver."""
        try:
            await self._store.mark(job.id, ComputeJobState.PENDING)
        except Exception:  # noqa: BLE001 — one row's failure must not strand its siblings
            self._row_error(job, "requeueing")
            return
        self._metrics.inc("nora_compute_jobs_delivered_total", outcome=DEFERRED)
        self._unsaid.append(job.backend_job_id)

    async def _claimed(
        self, finished: list[tuple[ComputeJob, JobResult]], taken: list[ComputeJob],
    ) -> list[tuple[ComputeJob, JobResult, Event]]:
        """The finished jobs this pass claimed, each with its occasion."""
        out: list[tuple[ComputeJob, JobResult, Event]] = []
        for job, result in finished:
            try:
                backend = self._backends[job.kind]
                if result.status is JobStatus.SUCCEEDED and isinstance(backend, ResultFetcher):
                    result = await backend.fetch_result(job_id=job.backend_job_id, result=result)
                    if result.status is JobStatus.RUNNING:
                        # Not fetched yet: nothing claimed, nothing said; the next tick asks again.
                        continue
                if not await self._store.claim(job.id):
                    # Already claimed by an earlier tick's overlapping poll.
                    continue
                taken.append(job)
                readback = await self._read_back(job, result.document_ids)
                # ponytail: the media index's metric is video's, the one kind that carries bytes
                # today; a second such kind names its own.
                kept = await self._keep(job, result)
                out.append((job, result, self._occasion(job, result, readback, kept)))
            except Exception:  # noqa: BLE001 — one row's failure must not strand its siblings
                # A row that fails after its claim stays FIRING: recovery tells the room it lost
                # track of it once this process's lease ends. Its siblings are unaffected.
                self._row_error(job, "preparing")
        return out

    async def run(self) -> None:
        log.info("compute job poller started: tick every %.1fs", self._tick_seconds)
        while True:
            await self._pause.sleep(self._tick_seconds)
            try:
                await self.tick()
            except Exception:
                log.exception("compute job poller tick failed")
                self._metrics.inc("nora_errors_total", stage="compute_poller")


async def recover(
    *, store: ComputeJobStore, metrics: Metrics, now: datetime,
    durable_kinds: frozenset[str] = frozenset(),
) -> list[ComputeJob]:
    """Recover jobs whose owner's lease expired or is missing, at boot and on every keeper pass.
    Their in-memory handles are gone, so record lost delivery without claiming the computation
    failed. `durable_kinds` stay pending; FIRING is swept for every kind. Swept rows return."""
    firing = await store.sweep_firing(now=now)
    if firing:
        log.warning(
            "recovery: %d compute job(s) were left FIRING by an owner that is gone and are "
            "now FAILED", len(firing),
        )
    pending = await store.sweep_pending(now=now, keep_kinds=durable_kinds)
    if pending:
        log.warning(
            "recovery: %d compute job(s) were still PENDING and their owner, with its "
            "backend handles, is gone; they are now FAILED and each requester will be "
            "told she lost track of it (any container still running is orphaned)",
            len(pending),
        )
    swept = [*firing, *pending]
    if swept:
        metrics.inc(
            "nora_compute_jobs_delivered_total", len(swept), outcome="failed_error",
        )
    return swept


async def keep_leases(
    *, store: ComputeJobStore, metrics: Metrics, clock: Callable[[], datetime],
    tell: Callable[[list[ComputeJob]], object] | None, seconds: float,
    durable_kinds: frozenset[str] = frozenset(),
) -> None:
    """Every `seconds`, renew this process's leases and, when it can `tell`, recover jobs whose
    lease expired and hand each to `tell` once. A failed pass is logged and the next runs; when
    cancelled at a clean stop, it gives up this process's leases so the next start need not wait."""
    try:
        while True:
            await asyncio.sleep(seconds)
            try:
                await store.renew()
                if tell is None:
                    # A process that cannot speak leaves lost jobs to a peer that can.
                    continue
                lost = await recover(
                    store=store, metrics=metrics, now=clock(), durable_kinds=durable_kinds)
            except Exception:
                log.exception("compute job lease pass failed; the next pass retries")
                metrics.inc("nora_errors_total", stage="compute_poller")
                continue
            if lost:
                tell(lost)
    except asyncio.CancelledError:
        try:
            await store.release()
        except Exception:
            log.exception("compute job leases not given up; peers wait for them to expire")
        raise
