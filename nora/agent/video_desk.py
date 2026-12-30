"""Hold one process-wide lock through the provider call so competing requests cannot both claim the
last clip, even though a slow call delays every room. Count durable jobs from midnight in the
deployment timezone so restarts preserve the daily limit. Provider failures cost nothing and do not
count."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Literal, Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

from nora.domain.compute import ComputeJob, ComputeJobState, ComputeJobStore
from nora.domain.video import VIDEO_KIND, VideoRequest, VideoStart, clip_counts
from nora.memory import looked_into

log = logging.getLogger("nora.agent.video_desk")


class VideoStarter(Protocol):
    """The backend as the desk uses it (`nora.infra.video_gen.MiniMaxVideoBackend.start`)."""

    async def start(self, request: VideoRequest) -> VideoStart: ...


@dataclass(frozen=True)
class VideoOutcome:
    """`started` with the row's id; `at_cap` when this room's clips today are used
    (`used` of `cap`);
    `refused` when the provider turned the request away (`reason`); `unavailable` otherwise."""

    status: Literal["started", "at_cap", "refused", "unavailable"]
    id: str = ""
    reason: str = ""
    used: int = 0
    cap: int = 0
    repeated: bool = False


class VideoDesk:
    def __init__(
        self, *, jobs: ComputeJobStore, backend: VideoStarter, clock: Callable[[], datetime],
        tz: str, max_per_room_per_day: int,
    ) -> None:
        self._jobs = jobs
        self._backend = backend
        self._clock = clock
        self._tz = ZoneInfo(tz)
        self._cap = max_per_room_per_day
        self._lock = asyncio.Lock()
        self._turn_jobs: dict[tuple[str, str, str], str] = {}
        # A create this turn that may have reached the provider without a delivery (`uncertain`,
        # `row_not_written`): repeated, never re-sent, so the tool's second call cannot pay twice.
        self._turn_spent: dict[tuple[str, str, str], str] = {}
        # Count accepted or uncertain clips even if persistence fails to avoid overspending. A
        # restart during the outage loses these in-memory rows.
        self._unrecorded: list[ComputeJob] = []
        # One reconcile at a time: the fast path reconciles without the create lock, so two of
        # them could both see a held row missing from the table and both insert it.
        self._reconcile_lock = asyncio.Lock()

    def _day_start(self) -> datetime:
        local = self._clock().astimezone(self._tz)
        return datetime.combine(local.date(), time.min, tzinfo=self._tz)

    async def used_today(self, *, platform: str, conversation_id: str) -> int:
        """Reconcile before counting this room's jobs since local midnight. Today's held rows are
        read before the table, so a row reconciled mid-read counts twice (fails closed), never
        zero times."""
        await self._reconcile()
        day_start = self._day_start()
        held = sum(
            1 for r in self._unrecorded
            if r.platform == platform and r.conversation_id == conversation_id
            and r.created_at >= day_start
        )
        rows = await self._jobs.kind_since(kind=VIDEO_KIND, since=day_start)
        return held + sum(
            1 for r in rows
            if r.platform == platform and r.conversation_id == conversation_id
            and clip_counts(failure_reason=r.failure_reason, result_url=r.result_url)
        )

    async def _persist(self, row: ComputeJob) -> bool:
        """Hold failed writes for reconciliation and never claim they were persisted."""
        try:
            await self._jobs.create(row)
            return True
        except BaseException as exc:
            self._unrecorded.append(row)
            if not isinstance(exc, Exception):
                raise
            log.exception("video_create: the row for %s was not written; held to retry", row.id)
            return False

    async def _reconcile(self) -> None:
        """Retry oldest first and retain failures without blocking later rows."""
        async with self._reconcile_lock:
            for row in list(self._unrecorded):
                try:
                    if await self._jobs.get(row.id) is None:
                        await self._jobs.create(row)
                except Exception:
                    log.exception(
                        "video_create: a held row is still unwritten; retried next create")
                    continue
                self._unrecorded.remove(row)

    async def _record_uncertain(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        requester_person_id: str, tag_id: str | None, request: VideoRequest, reason: str,
    ) -> None:
        """Charge uncertain requests because the provider may have accepted them without an ID."""
        row = _row(
            request=request, payload=request.as_payload(), backend_job_id="uncertain@0",
            platform=platform, conversation_id=conversation_id,
            conversation_type=conversation_type, requester_person_id=requester_person_id,
            tag_id=tag_id, created_at=self._clock(), state=ComputeJobState.FAILED,
            error=reason or "the create call broke after it was sent",
            failure_reason="uncertain",
        )
        await self._persist(row)

    async def create(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        requester_person_id: str, tag_id: str | None, request: VideoRequest,
    ) -> VideoOutcome:
        """Check the cap, start the clip, write the row. Never raises; returns at once."""
        key = (tag_id or "", platform, conversation_id)
        prepare = getattr(self._backend, "prepare", None)
        repeat = bool(tag_id) and (key in self._turn_jobs or key in self._turn_spent)
        to_fit = any(r.kind != "image" for r in request.references)
        if prepare is not None and not repeat and to_fit:
            # Encode before taking the shared create lock because fitting spends time but no quota.
            # A room already at its cap is answered first; the count is read again under the lock.
            try:
                used = await self.used_today(platform=platform, conversation_id=conversation_id)
            except Exception:
                log.exception("video_create: today's clip count could not be read")
                return VideoOutcome("unavailable", reason="cap_unreadable")
            if used >= self._cap:
                return VideoOutcome("at_cap", used=used, cap=self._cap)
            try:
                prepared = await prepare(request)
            except Exception:
                log.exception("video_create: preparing the references raised")
                return VideoOutcome("unavailable", reason="backend_raised")
            if isinstance(prepared, VideoStart):
                return VideoOutcome(
                    "refused" if prepared.status == "refused" else "unavailable",
                    reason=prepared.reason)
            request = prepared
        async with self._lock:
            if tag_id and key in self._turn_jobs:
                return VideoOutcome("started", id=self._turn_jobs[key], repeated=True)
            if tag_id and key in self._turn_spent:
                return VideoOutcome("unavailable", reason=self._turn_spent[key])
            try:
                used = await self.used_today(platform=platform, conversation_id=conversation_id)
            except Exception:
                # Fail closed: a cap that cannot be read is not a cap that passed.
                log.exception("video_create: today's clip count could not be read")
                return VideoOutcome("unavailable", reason="cap_unreadable")
            if used >= self._cap:
                log.info(
                    "video_create refused: %d of %d clips used today in this room", used, self._cap)
                return VideoOutcome("at_cap", used=used, cap=self._cap)
            try:
                started = await self._backend.start(request)
            except Exception:
                log.exception("video_create: the backend raised")
                return VideoOutcome("unavailable", reason="backend_raised")
            if started.status != "started":
                if started.uncertain:
                    await self._record_uncertain(
                        platform=platform, conversation_id=conversation_id,
                        conversation_type=conversation_type,
                        requester_person_id=requester_person_id, tag_id=tag_id,
                        request=request, reason=started.reason,
                    )
                    self._remember(self._turn_spent, key, "uncertain", tag_id)
                    return VideoOutcome("unavailable", reason="uncertain")
                return VideoOutcome(started.status, reason=started.reason)
            row = _row(
                request=request, payload={
                    **request.as_payload(), **started.params,
                    **({"sources": seen.to_json()} if (seen := looked_into()) else {})},
                backend_job_id=started.job_id, platform=platform,
                conversation_id=conversation_id, conversation_type=conversation_type,
                requester_person_id=requester_person_id, tag_id=tag_id,
                created_at=self._clock(), state=ComputeJobState.PENDING,
            )
            if not await self._persist(row):
                # The clip is rendering and nothing will deliver it, unless the held row is
                # written (`_reconcile`). Said plainly: there is no cancel call to stop the spend.
                log.error("video_create: task %s renders undelivered until its row is written",
                          started.job_id)
                self._remember(self._turn_spent, key, "row_not_written", tag_id)
                return VideoOutcome("unavailable", reason="row_not_written")
            self._remember(self._turn_jobs, key, str(row.id), tag_id)
            return VideoOutcome("started", id=str(row.id), used=used + 1, cap=self._cap)

    @staticmethod
    def _remember(
        turns: dict[tuple[str, str, str], str], key: tuple[str, str, str], value: str,
        tag_id: str | None,
    ) -> None:
        """Keep `value` for this turn, the oldest of 256 turns dropped first."""
        if not tag_id:
            return
        if len(turns) >= 256:
            turns.pop(next(iter(turns)))
        turns[key] = value


def _row(
    *, request: VideoRequest, payload: dict[str, Any], backend_job_id: str, platform: str,
    conversation_id: str, conversation_type: str, requester_person_id: str,
    tag_id: str | None, created_at: datetime, state: ComputeJobState,
    error: str | None = None, failure_reason: str | None = None,
) -> ComputeJob:
    return ComputeJob(
        id=uuid4(), backend_job_id=backend_job_id, task=request.prompt,
        artifact_id=None, platform=platform, conversation_id=conversation_id,
        conversation_type=conversation_type, requester_person_id=requester_person_id,
        created_at=created_at, state=state,
        completed_at=created_at if state is not ComputeJobState.PENDING else None,
        result_url=None, result_summary=None, error=error,
        task_sha256=_sha(request.prompt),
        context_sha256=_sha(json.dumps(payload, sort_keys=True, ensure_ascii=False)),
        kind=VIDEO_KIND, tag_id=tag_id, payload=payload, failure_reason=failure_reason,
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
