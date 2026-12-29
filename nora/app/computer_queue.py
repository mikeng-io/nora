"""Admit one segment per scope in FIFO order. Never replay uncertain effects after owner loss.
Verify guest quiet before freeing the scope because an idle timeout proves nothing about running
commands. Persist terminal state before acknowledging and leave failed deliveries pending for
retry."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from opentelemetry.instrumentation.utils import suppress_instrumentation

from nora.app.computer_delivery import (
    ComputerTaskBackend as ComputerTaskBackend,
)
from nora.app.computer_delivery import (
    deliver_computer_task as deliver_computer_task,
)
from nora.app.computer_registry import (
    CONSUMER as CONSUMER,
)
from nora.app.computer_registry import (
    DRAIN_SECONDS as DRAIN_SECONDS,
)
from nora.app.computer_registry import (
    GROUP as GROUP,
)
from nora.app.computer_registry import (
    ORPHAN_AFTER as ORPHAN_AFTER,
)
from nora.app.computer_registry import (
    RESULT_CHARS as RESULT_CHARS,
)
from nora.app.computer_registry import (
    STREAM_MAX as STREAM_MAX,
)
from nora.app.computer_registry import (
    STREAM_PREFIX as STREAM_PREFIX,
)
from nora.app.computer_registry import (
    SegmentRegistry as SegmentRegistry,
)
from nora.app.computer_registry import (
    SubmittedTask as SubmittedTask,
)
from nora.app.computer_registry import (
    _ephemeral as _ephemeral,
)
from nora.app.computer_registry import (
    _finish_guarded as _finish_guarded,
)
from nora.app.computer_registry import (
    _guest_quiet as _guest_quiet,
)
from nora.app.computer_registry import (
    _PendingResult as _PendingResult,
)
from nora.app.computer_registry import (
    _persist_pending as _persist_pending,
)
from nora.app.computer_registry import (
    _stream as _stream,
)
from nora.app.computer_registry import (
    cut_result as cut_result,
)
from nora.app.computer_registry import (
    row_status as row_status,
)
from nora.app.computer_task_acts import ComputerTaskActs
from nora.domain.computer_tasks import (
    QUEUED,
    RUNNING,
    TASK_KINDS,
    TERMINAL,
    UNAVAILABLE,
    ComputerTask,
    ComputerTaskStore,
    current_segment,
)

log = logging.getLogger("nora.computer.queue")

async def _lifecycle_work(lifecycle: Any, task: ComputerTask,
                          work: Awaitable[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Both executor entry points share this boundary; observations never enter."""
    if lifecycle is None or task.kind == "maintenance":
        return await work
    acquired = False
    started = False
    try:
        result = await lifecycle.request("acquire", task.scope, str(task.id))
        if result.get("status") != "ok":
            return {"status": "unavailable", "reason": result.get("reason"),
                    "no_guest_effect": True}
        acquired = True
        started = True
        return await work
    finally:
        if not started and hasattr(work, "close"):
            work.close()
        if acquired:
            # The controller only releases after positive drain; failure leaves
            # durable exclusion for elected recovery rather than lease expiry.
            await asyncio.shield(lifecycle.request("release", task.scope, str(task.id)))


class ComputerAdmission:
    def deadline_after(self, seconds: float) -> datetime:
        return self._clock() + timedelta(seconds=seconds)

    def __init__(
        self, *, tasks: ComputerTaskStore, redis: Any,
        clock: Callable[[], datetime], poll_seconds: float = 0.25,
        executors: SegmentRegistry | None = None,
        reconcile: Callable[[str], Awaitable[str]] | None = None,
        audit: Callable[[ComputerTask, str], Awaitable[None]] | None = None,
        lifecycle: Any = None,
        acts: ComputerTaskActs | None = None,
    ) -> None:
        self._tasks = tasks
        self._acts = acts or ComputerTaskActs(redis)
        self._clock = clock
        self._poll = poll_seconds
        self.executors = executors or SegmentRegistry()
        # The VM's own quiet/busy probe — the only authority that can
        # confirm a cancelled command really stopped on the guest.
        self._reconcile = reconcile
        self._audit = audit
        self._lifecycle = lifecycle

    async def _note(self, task: ComputerTask, transition: str) -> None:
        if self._audit is None:
            return
        try:
            await self._audit(task, transition)
        except Exception:
            log.exception("computer queue audit write failed")

    async def submit(
        self, *, scope: str, kind: str, payload: Mapping[str, Any],
        origin: Mapping[str, Any], wait_seconds: float = 0.0,
        deadline_at: datetime | None = None,
    ) -> SubmittedTask:
        """Admit one segment, FIFO within the scope."""
        if not self.executors.accepting:
            raise RuntimeError("computer admission is closing")
        segment_id = current_segment.get()
        if segment_id is not None:
            parent = await self._tasks.get(segment_id)
            now = self._clock()
            # Inheritance requires a registered executor still holding a live, uncancelled grant.
            live = (
                parent is not None and parent.status == RUNNING
                and parent.cancel_requested_at is None
                and (parent.deadline_at is None or parent.deadline_at > now)
                and self.executors.executor(parent.id) is not None)
            if live and parent is not None and parent.scope == scope:
                return SubmittedTask(task=_ephemeral(scope, kind, now), inherited=True)
            if live:
                # Reject partition changes because a moved unit or DM anchor cannot inherit the
                # original scope's grant.
                moved = _ephemeral(scope, kind, now)
                return SubmittedTask(task=moved, result=replace(
                    moved, status=UNAVAILABLE, finished_at=self._clock(),
                    result={
                        "status": "unavailable",
                        "reason": "the task's scope moved while it was queued",
                        "note": "That computer task could not run: the unit or DM "
                                "it belonged to changed while it waited, and it is "
                                "never run against a different computer.",
                        "no_guest_effect": True,
                    }))
        now = self._clock()
        task = ComputerTask(
            id=uuid.uuid4(), scope=scope, kind=kind, status=QUEUED,
            payload=dict(payload), origin=dict(origin),
            created_at=now, updated_at=now, deadline_at=deadline_at,
        )
        task = await self._tasks.enqueue(task)
        claimed = await self._acts.start(task, _stream(scope), lambda: self._tasks.try_claim_head(
            task.id, now=self._clock()))
        if claimed is not None:
            return SubmittedTask(task=claimed, granted=True)
        # Once the runner owns dispatch, the caller may only observe its terminal result.
        deadline = asyncio.get_running_loop().time() + wait_seconds
        with suppress_instrumentation():  # a poll: each round would be spans in the turn's trace
            while asyncio.get_running_loop().time() < deadline:
                row = await self._tasks.get(task.id)
                if row is None or row.status in TERMINAL:
                    return SubmittedTask(task=task, result=row)
                await asyncio.sleep(self._poll)
        row = await self._tasks.get(task.id)
        return SubmittedTask(
            task=task, result=row if row is not None and row.status in TERMINAL else None)

    async def wait_for_grant(self, task_id: UUID, *, until: datetime) -> ComputerTask | None:
        """A worker's wait for its own claim, until the row grants, goes terminal or `until`
        passes. Worker rows have no dispatcher, so this claim is the only grant."""
        with suppress_instrumentation():
            while self._clock() < until:
                row = await self._tasks.get(task_id)
                if (row is None or row.status in TERMINAL  # or past its bound: never claimed
                        or (row.deadline_at is not None and row.deadline_at <= self._clock())):
                    return row
                claimed = await self._tasks.try_claim_head(task_id, now=self._clock())
                if claimed is not None:
                    return claimed
                await asyncio.sleep(self._poll)
        return await self._tasks.get(task_id)

    async def run_segment(
        self, task: ComputerTask, work: Awaitable[Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        """Let the child finalize the grant even if its caller dies. Nested calls inherit the
        segment. If the caller is cancelled before receiving the reply, on_terminal handles
        delivery."""
        outcome: dict[str, Mapping[str, Any]] = {}

        async def _run() -> None:
            token = current_segment.set(task.id)
            try:
                reply = dict(await _lifecycle_work(self._lifecycle, task, work))
            except asyncio.CancelledError:
                reply = {"status": "cancelled",
                         "note": "The computer task was stopped while it ran."}
                # A cancelled HTTP wait cannot prove the guest stopped. Require guest confirmation
                # before recording cancellation.
                await self._finish_guarded(task, "cancelled", reply)
                raise
            except BaseException as exc:
                reply = {"status": "unavailable", "reason": type(exc).__name__}
                await self._finish_guarded(task, "unavailable", reply)
                raise
            else:
                # Journal the outcome before waiting for guest quiet or SQL. Retain it after
                # completion until live or deferred delivery settles its disposition.
                await self._finish_guarded(task, row_status(reply), reply)
                outcome["reply"] = reply
            finally:
                current_segment.reset(token)

        worker = asyncio.ensure_future(_run())
        self.executors.register(task.id, worker)
        # Unregister when the EXECUTOR ends — never when the caller does: a
        # cancelled caller must not orphan a running segment's ownership.
        worker.add_done_callback(
            lambda done: self.executors.unregister(task.id, done))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            if not worker.done():
                # The CALLER was cancelled: the segment runs on and finishes
                # the row itself; `delivered_at` stays empty, so
                # `on_terminal` hands the terminal row to deferred delivery.
                raise
            # The queue cancelled the segment: its own except path closed
            # the row. The cancelled reply is what the caller is told.
            row = await self._tasks.get(task.id)
            if row is not None and row.status in TERMINAL \
                    and not await self.delivered(task.id):
                return {"status": "unavailable", "task": str(task.id),
                        "note": "That computer task was stopped, but the "
                                "delivery mark could not be committed."}
            return {"status": "cancelled",
                    "note": "The computer task was stopped while it ran."}
        if worker.exception() is not None:
            # The executor failed outside the cancelled path; the row is
            # already closed `unavailable` by its own except.
            return {"status": "unavailable",
                    "note": "The computer task failed while it ran."}
        reply = dict(outcome.get("reply") or {"status": "unavailable"})
        row = await self._tasks.get(task.id)
        if row is not None and row.status in TERMINAL:
            durable = await self.delivered(task.id)
        else:
            # Preserve live consumption even if the terminal write is still pending so recovery
            # cannot deliver twice.
            durable = self.executors.mark_consumed(task.id)
        if not durable:
            # Withhold the reply when durable handoff fails because deferred delivery could
            # otherwise repeat it.
            return {"status": "unavailable", "task": str(task.id),
                    "note": "That computer task finished, but its answer "
                            "could not be committed for delivery — it may "
                            "still arrive on its own."}
        return reply

    async def _finish_guarded(
        self, task: ComputerTask, status: str, reply: Mapping[str, Any],
    ) -> bool:
        return await _finish_guarded(
            executors=self.executors, reconcile=self._reconcile,
            finish=self._safe_finish, task=task, status=status,
            reply=reply)

    async def _safe_finish(
        self, task_id: UUID, status: str, result: Mapping[str, Any],
    ) -> bool:
        try:
            await self._tasks.finish(
                task_id, status=status, result=cut_result(result), now=self._clock())
            await self._acts.observe_job(str(task_id), await self._tasks.get(task_id))
        except Exception:
            log.exception("computer task %s could not write its terminal row", task_id)
            return False
        return True

    async def finish(self, task_id: UUID, *, status: str,
                     result: Mapping[str, Any]) -> None:
        """Close only after guest quiet so surviving nested work cannot escape the scope's slot."""
        task = await self._tasks.get(task_id)
        if task is None:
            return
        await self._finish_guarded(task, status, result)

    async def cancel(self, task_id: UUID) -> ComputerTask | None:
        """Close queued rows directly. Flag running work, cancel and drain its executor before
        confirming cancellation; one that will not stop closes interrupted, never cancelled."""
        row = await self._tasks.request_cancel(task_id, now=self._clock())
        if row is None or row.status != RUNNING:
            await self._acts.observe_job(str(task_id), row)
            return row
        executor = self.executors.executor(task_id)
        if executor is None:
            # No executor on this side: the GUEST's own quiet is the only proof its command stopped.
            # Busy or unreadable stays `running` and the scope stays excluded.
            if await _guest_quiet(self._reconcile, row.scope, seconds=DRAIN_SECONDS) \
                    and not await _persist_pending(
                        executors=self.executors, tasks=self._tasks,
                        clock=self._clock, task_id=task_id) \
                    and self.executors.pending_result(task_id) is None:
                await self._tasks.mark_interrupted(
                    task_id, now=self._clock(), reason="the owner was lost")
                await self._note(row, "interrupted")
            return await self._tasks.get(task_id)
        executor.cancel()
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(executor), DRAIN_SECONDS)
        fresh = await self._tasks.get(task_id)
        if fresh is not None and fresh.status == RUNNING \
                and await _guest_quiet(self._reconcile, fresh.scope,
                                       seconds=DRAIN_SECONDS) \
                and not await _persist_pending(
                    executors=self.executors, tasks=self._tasks,
                    clock=self._clock, task_id=task_id) \
                    and self.executors.pending_result(task_id) is None:
            await self._tasks.mark_interrupted(
                task_id, now=self._clock(),
                reason="the cancellation could not be confirmed")
            await self._note(fresh, "interrupted")
            fresh = await self._tasks.get(task_id)
        return fresh

    async def delivered(self, task_id: UUID) -> bool:
        """Persist live consumption so the terminal callback cannot send the result again. True
        only for a durable handoff (journal and SQL stamp), not merely a told caller."""
        row = await self._tasks.get(task_id)
        if row is None:
            return True  # nothing owed: no row, no disposition to settle
        if row.status not in TERMINAL:
            return False  # not durable evidence — a live row's mark is not
        # Keep delivery intent local until SQL confirms it. An unrelated checkpoint could otherwise
        # stamp an undelivered reply as consumed on restart.
        self.executors.retain(task_id, row.status, row.result)
        try:
            # The election IS the durable disposition: a deferred outbox
            # filing that beats this stamp means the room is being told
            # through the job — the caller must NOT also get the result.
            won = await self._tasks.elect_delivery(task_id, now=self._clock())
        except Exception:  # noqa: BLE001 - the stamp store is the boundary; it must answer
            log.error("computer task %s delivery stamp could not be "
                      "committed; the original result stays "
                      "deferred-eligible", task_id)
            return False
        if won is None:
            # Another disposition landed first (the deferred outbox elected
            # itself): the result is owned elsewhere, not by this caller.
            log.info("computer task %s live delivery lost the election; the "
                     "deferred outbox owns it", task_id)
            return False
        self.executors.clear_pending(task_id)
        return True

    async def get(self, task_id: UUID) -> ComputerTask | None:
        return await self._tasks.get(task_id)

    async def open_for_scope(self, scope: str, *, limit: int = 50) -> list[ComputerTask]:
        return await self._tasks.open_for_scope(scope, limit=limit)



class ComputerQueueRunner:
    """Reconcile executors and grant queued work. Only the submitter may claim a worker row because
    the runner has no dispatcher for it."""

    def __init__(
        self, *, tasks: ComputerTaskStore, redis: Any,
        clock: Callable[[], datetime], metrics: Any = None,
        batch: int = 20, watch_seconds: float = 1.0,
        on_terminal: Callable[[ComputerTask], Awaitable[None]] | None = None,
        reconcile: Callable[[str], Awaitable[str]] | None = None,
        dispatch: Mapping[str, Callable[[ComputerTask], Awaitable[Mapping[str, Any]]]]
        | None = None,
        executors: SegmentRegistry | None = None,
        audit: Callable[[ComputerTask, str], Awaitable[None]] | None = None,
        lifecycle: Any = None,
        acts: ComputerTaskActs | None = None,
    ) -> None:
        self._tasks = tasks
        self._redis = redis
        self._acts = acts or ComputerTaskActs(redis)
        self._clock = clock
        self._metrics = metrics
        self._batch = batch
        self._on_terminal = on_terminal
        self._reconcile_scope = reconcile
        self._dispatch = dict(dispatch or {})
        self._executors = executors or SegmentRegistry()
        self._audit = audit
        self._lifecycle = lifecycle
        self._watch_seconds = watch_seconds
        self._group_ready: set[str] = set()
        self._watchers: set[asyncio.Task[Any]] = set()

    async def stop(self, *, drain_seconds: float = 30.0) -> None:
        self.stop_admission()
        active = [t for t in self._executors._tasks.values() if not t.done()]
        for task in active:
            if not task.cancelling():
                task.cancel()
        if active:
            _, pending = await asyncio.wait(active, timeout=drain_seconds)
            if pending:
                raise TimeoutError("computer executors have not drained")

    def stop_admission(self) -> None:
        self._executors.accepting = False

    async def close(self) -> None:
        if any(not t.done() for t in self._executors._tasks.values()):
            raise RuntimeError("computer executors have not drained")
        close = getattr(self._redis, "aclose", None)
        if close is not None:
            await close()
        self._executors.close()

    def set_dispatch(
        self, kind: str,
        executor: Callable[[ComputerTask], Awaitable[Mapping[str, Any]]],
    ) -> None:
        """Bind a kind's executor after construction — composition builds the
        tool-facing dispatcher after the runner exists."""
        if kind in TASK_KINDS:
            self._dispatch[kind] = executor

    async def _group(self, stream: str) -> None:
        """Cache readiness only after creation or BUSYGROUP so transient failures retry."""
        if stream in self._group_ready:
            return
        try:
            await self._redis.xgroup_create(stream, GROUP, id="0", mkstream=True)
        except Exception as exc:  # noqa: BLE001 - BUSYGROUP is the only ready verdict
            if "BUSYGROUP" not in str(exc):
                log.warning("computer queue group create failed for %s; "
                            "retried next pass", stream)
                return
        self._group_ready.add(stream)

    async def _scopes(self) -> list[str]:
        """Use durable open rows so Redis credentials need no SCAN permission."""
        return await self._tasks.open_scopes(limit=self._batch * 4)

    async def _note(self, task: ComputerTask, transition: str) -> None:
        if self._audit is None:
            return
        try:
            await self._audit(task, transition)
        except Exception:
            log.exception("computer queue audit write failed")

    async def reconcile(self) -> None:
        """Publish gaps and dead grants: an unannounced `queued` row gets its
        stream entry; a stale `running` row past the orphan bound is closed
        `interrupted` — its effects are uncertain and never re-run."""
        try:
            grace = self._clock() - timedelta(seconds=10)
            for task in await self._tasks.unannounced(limit=self._batch):
                if task.created_at < grace:
                    await self._acts.recover(task, _stream(task.scope))
            for task in await self._tasks.interrupted(
                    older_than=self._clock() - ORPHAN_AFTER, limit=self._batch):
                if self._executors.executor(task.id) is not None:
                    continue  # alive in-process: its own deadline governs it
                verdict = "unknown"
                if self._reconcile_scope is not None:
                    with contextlib.suppress(Exception):
                        verdict = await self._reconcile_scope(task.scope)
                if verdict != "quiet":
                    continue  # busy or unreadable: never closed on age alone
                # A retained outcome persists first: the row closes with the segment's REAL result,
                # `interrupted` only when the owner left nothing behind.
                if not await _persist_pending(
                        executors=self._executors, tasks=self._tasks,
                        clock=self._clock, task_id=task.id) \
                        and self._executors.pending_result(task.id) is None:
                    await self._tasks.mark_interrupted(
                        task.id, now=self._clock(), reason="the owner was lost")
                    await self._note(task, "interrupted")
        except Exception:
            log.exception("computer queue reconcile failed")

    async def tick(self) -> int:
        """One pass over every scope's stream; how many segments were granted."""
        if not self._executors.accepting:
            return 0
        await self.reconcile()
        granted = 0
        for scope in await self._scopes():
            granted += await self._dispatch_scope(scope)
        await self._deliver_pending()
        return granted

    async def _deliver_pending(self) -> None:
        """Report terminal results from SQL until `delivered_at` is set."""
        if self._on_terminal is None:
            return
        try:
            rows = await self._tasks.undelivered(limit=self._batch)
        except Exception:
            log.exception("computer queue undelivered read failed")
            return
        for row in rows:
            await self._acts.observe_job(str(row.id), row)
            pending = self._executors.pending_result(row.id)
            if pending is not None and pending.consumed:
                await _persist_pending(
                    executors=self._executors, tasks=self._tasks,
                    clock=self._clock, task_id=row.id)
                continue
            try:
                await self._on_terminal(row)
            except Exception:
                log.exception(
                    "computer task %s delivery failed; retried next pass", row.id)
            else:
                # The handoff landed (`on_terminal` stamped `delivered_at`):
                # the journal's duty is done — an unconsumed entry left
                # here would linger until the next process's persist pass.
                if pending is not None:
                    self._executors.clear_pending(row.id)

    async def _dispatch_scope(self, scope: str) -> int:
        stream = _stream(scope)
        await self._group(stream)
        seen: list[tuple[Any, Mapping[str, Any]]] = []
        try:
            auto = await self._redis.xautoclaim(
                stream, GROUP, CONSUMER, min_idle_time=60_000, start_id="0-0",
                count=self._batch)
            pending = list(auto[1] if len(auto) > 1 else [])
            fresh = await self._redis.xreadgroup(
                GROUP, CONSUMER, {stream: ">"}, count=self._batch)
            held = await self._redis.xreadgroup(
                GROUP, CONSUMER, {stream: "0"}, count=self._batch)
            for _, items in held or []:
                have = {mid for mid, _ in pending}
                pending.extend((mid, fields) for mid, fields in items
                               if mid not in have)
            for _, items in fresh or []:
                seen.extend((mid, fields) for mid, fields in items)
            seen.extend(pending)
        except Exception as exc:
            # Invalidate readiness on NOGROUP so the next pass recreates the missing group.
            if "NOGROUP" in str(exc):
                self._group_ready.discard(stream)
            log.exception("computer queue read failed")
        try:
            open_rows = await self._tasks.open_for_scope(scope, limit=self._batch)
        except Exception:
            log.exception("computer queue scope read failed")
            return 0
        running = [r for r in open_rows if r.status == RUNNING]
        if running:
            # One running segment blocks the scope; whether it is still
            # OWNED decides what blocks and for how long.
            for running_row in running:
                if self._executors.executor(running_row.id) is not None:
                    if (running_row.deadline_at is not None
                            and running_row.deadline_at <= self._clock()):
                        # Past its bound: cancel the real work; its own
                        # handler closes the row.
                        executor = self._executors.executor(running_row.id)
                        if executor is not None:
                            executor.cancel()
                    continue
                # An idle timeout cannot prove the old command stopped. Check the VM before granting
                # again. Busy or unknown keeps the scope blocked until the orphan limit.
                verdict = "unknown"
                if self._reconcile_scope is not None:
                    with contextlib.suppress(Exception):
                        verdict = await self._reconcile_scope(scope)
                if verdict == "quiet" and not await _persist_pending(
                        executors=self._executors, tasks=self._tasks,
                        clock=self._clock, task_id=running_row.id) \
                        and self._executors.pending_result(running_row.id) is None:
                    await self._tasks.mark_interrupted(
                        running_row.id, now=self._clock(),
                        reason="the owner was lost; the VM is quiet")
                    await self._note(running_row, "interrupted")
            return 0
        granted = 0
        for mid, fields in seen:
            task_id = _task_id(fields)
            if task_id is None:
                await self._ack(stream, mid)
                continue
            row = await self._tasks.get(task_id)
            if row is None:
                await self._acts.observe_job(str(task_id), None)
                await self._ack(stream, mid)
                continue
            if row.status in TERMINAL:
                await self._settle(stream, mid, row)
                continue
            if row.status != QUEUED:
                await self._ack(stream, mid)
                continue
            # Recheck cancellation and expiry before execution. Queued maintenance means its
            # submitter died before claiming it, so close it rather than blocking the queue.
            if (row.kind == "maintenance"
                    or (row.deadline_at is not None
                        and row.deadline_at <= self._clock())
                    or row.cancel_requested_at is not None):
                cancelled = await self._tasks.request_cancel(row.id, now=self._clock())
                await self._note(row, "cancelled")
                await self._settle(stream, mid, cancelled or row)
                continue
            if row.kind not in self._dispatch:
                continue  # submitter-owned kind (a worker job): never runner-run
            claimed = await self._tasks.try_claim_head(row.id, now=self._clock())
            if claimed is None:
                continue  # not head: FIFO, never skip ahead
            granted += 1
            await self._note(claimed, "granted")
            worker = asyncio.ensure_future(self._execute(stream, mid, claimed))
            self._executors.register(claimed.id, worker)
            self._watchers.add(worker)
            worker.add_done_callback(self._watch_done)
            break
        return granted

    def _watch_done(self, watcher: asyncio.Task[Any]) -> None:
        self._watchers.discard(watcher)
        if watcher.cancelled():
            return
        exc = watcher.exception()
        if exc is not None:
            log.error("computer queue worker died", exc_info=exc)

    async def _ack(self, stream: str, mid: Any) -> None:
        """Acknowledge before trimming because durable tasks can recover lost stream pointers."""
        with contextlib.suppress(Exception):
            await self._redis.xack(stream, GROUP, mid)
        with contextlib.suppress(Exception):
            await self._redis.xtrim(stream, maxlen=STREAM_MAX, approximate=True)

    async def _settle(self, stream: str, mid: Any, row: ComputerTask) -> None:
        """Persist then deliver before acknowledgement so a failed delivery can retry."""
        if row.status not in TERMINAL:
            return
        pending = self._executors.pending_result(row.id)
        if pending is not None:
            # Resolve any owed consumption stamp on the terminal row before clearing its journal
            # entry.
            if not await _persist_pending(
                    executors=self._executors, tasks=self._tasks,
                    clock=self._clock, task_id=row.id):
                return
            row = await self._tasks.get(row.id) or row
        if row.delivered_at is None and self._on_terminal is not None:
            try:
                await self._on_terminal(row)
            except Exception:
                log.exception("computer task %s delivery failed; the pointer stays", row.id)
                return
            await self._note(row, "delivered")
        await self._ack(stream, mid)

    async def _execute(self, stream: str, mid: Any, task: ComputerTask) -> None:
        """Persist the typed result before delivery and acknowledgement."""
        me = asyncio.current_task()
        try:
            executor = self._dispatch[task.kind]
            token = current_segment.set(task.id)
            try:
                reply = dict(await _lifecycle_work(self._lifecycle, task, executor(task)))
            except asyncio.CancelledError:
                reply = {"status": "cancelled",
                         "note": "The computer task was stopped while it ran."}
                # `cancelled` only on an observed-quiet guest — the same
                # rule as the submitter side: a stopped awaiter is not a
                # stopped guest command.
                await self._finish_guarded(task, "cancelled", reply)
                raise
            except Exception as exc:
                log.exception("computer task %s dispatch failed", task.id)
                reply = {"status": "unavailable", "reason": type(exc).__name__}
                await self._finish_guarded(task, "unavailable", reply)
            else:
                await self._finish_guarded(task, row_status(reply), reply)
            finally:
                current_segment.reset(token)
            row = await self._tasks.get(task.id)
            if row is not None:
                await self._settle(stream, mid, row)
        finally:
            if me is not None:
                self._executors.unregister(task.id, me)

    async def _finish_guarded(
        self, task: ComputerTask, status: str, reply: Mapping[str, Any],
    ) -> bool:
        return await _finish_guarded(
            executors=self._executors, reconcile=self._reconcile_scope,
            finish=self._safe_finish, task=task, status=status,
            reply=reply)

    async def _safe_finish(self, task_id: UUID, status: str,
                           result: Mapping[str, Any]) -> bool:
        try:
            await self._tasks.finish(
                task_id, status=status, result=cut_result(result), now=self._clock())
            await self._acts.observe_job(str(task_id), await self._tasks.get(task_id))
        except Exception:
            log.exception("computer task %s could not write its terminal row", task_id)
            return False
        return True


def _task_id(fields: Mapping[Any, Any]) -> UUID | None:
    raw = fields.get(b"task") or fields.get("task")
    try:
        return UUID(raw.decode() if isinstance(raw, bytes) else str(raw))
    except (ValueError, TypeError, AttributeError):
        return None
