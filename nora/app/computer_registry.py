"""Durable pending-result journal, executor registry, and guarded completion helpers."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json as _json
import logging
import os
import shutil
import stat
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from nora.domain.computer_tasks import RUNNING, TERMINAL, ComputerTask, ComputerTaskStore

log = logging.getLogger("nora.computer.queue")

STREAM_PREFIX = "nq:computer:"
GROUP = "nora-computer"
CONSUMER = "nora"
#: The stream's approximate bound. It is a POINTER, never the record —
#: `computer_tasks` holds every segment; a lost pointer is reconcilable.
STREAM_MAX = 128
#: A `running` row with no deadline that stays unfinished this long is
#: orphaned: its owner died mid-segment. Never re-run — close `interrupted`.
ORPHAN_AFTER = timedelta(minutes=45)
#: How long a cancellation waits for the executor to stop on its own before
#: the row is closed `interrupted` — its effects could not be confirmed.
DRAIN_SECONDS = 10.0
#: The most of a tool reply persisted in `result`: the typed payload the
#: delivery path and `poll` read back.
RESULT_CHARS = 20000


@dataclass(frozen=True, slots=True)
class SubmittedTask:
    """Only the claimer may execute a grant. Inherited calls run inline without new rows. A result
    has settled during the wait, otherwise queued work delivers later."""

    task: ComputerTask
    granted: bool = False
    inherited: bool = False
    result: ComputerTask | None = None


def _stream(scope: str) -> str:
    return f"{STREAM_PREFIX}{scope}"


def row_status(reply: Mapping[str, Any]) -> str:
    """The terminal status a tool reply maps to: `unavailable` and
    `cancelled` pass through, an answered refusal is `failed` (the segment
    ran; the work did not land), every other answer is `done`."""
    status = str(reply.get("status") or "unavailable")
    if status in ("unavailable", "cancelled"):
        return status
    if status in ("ok", "nothing_found", "ambiguous"):
        return "done"
    return "failed"


def cut_result(reply: Mapping[str, Any]) -> dict[str, Any]:
    """The reply dict persisted as the row's `result`, kept whole but for
    over-long string leaves (stdout bodies, page text) — provenance fields
    (path, sha256, task, tab) are short and always survive."""
    import json as _json

    def trimmed(value: Any) -> Any:
        if isinstance(value, str) and len(value) > RESULT_CHARS:
            return value[:RESULT_CHARS]
        if isinstance(value, Mapping):
            return {str(k): trimmed(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [trimmed(v) for v in value]
        return value

    out: dict[str, Any] = trimmed(dict(reply))
    try:
        _json.dumps(out, default=str)
    except (TypeError, ValueError):
        out = {"status": str(reply.get("status") or "unavailable"),
               "note": "the result could not be persisted whole"}
    return out


@dataclass(frozen=True)
class _PendingResult:
    """Retain the executor's original terminal result when storage fails so recovery preserves the
    outcome."""

    status: str
    result: dict[str, Any]
    consumed: bool = False


class SegmentRegistry:
    """Track executors by task ID so cancellation reaches actual work. A running row without an
    executor means ownership was lost and requires reconciliation before a successor can run."""

    def __init__(self, *, pending_dir: Path | None = None) -> None:
        self._tasks: dict[UUID, asyncio.Task[Any]] = {}
        # `task_id` → the terminal outcome the durable row could not yet
        # take: an uncertain exit holding its real result, or a finish the
        # store refused — retried until the write lands, never replayed.
        self._pending: dict[UUID, _PendingResult] = {}
        # Keep the journal private and persistent. Hold an exclusive lifetime lock because
        # concurrent whole-map writes lose entries. Reject corrupt state instead of resetting it.
        self._pending_dir = pending_dir
        self._pending_path: Path | None = None
        self._lock_fd: int | None = None
        self._closed = False
        self.accepting = True
        if pending_dir is not None:
            self._open_pending_store()

    def close(self) -> None:
        """Release exclusive journal ownership at shutdown or collection."""
        if self._closed:
            return
        self.accepting = False
        if any(not task.done() for task in self._tasks.values()):
            raise RuntimeError("computer executors still hold the journal")
        if self._pending_path is not None and self._pending and not self._spill():
            raise RuntimeError("computer results could not be checkpointed before close")
        self._closed = True
        fd, self._lock_fd = self._lock_fd, None
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)  # closing the fd releases the flock

    def __del__(self) -> None:
        self.close()

    def _open_pending_store(self) -> None:
        """Quarantine corrupt journals for inspection instead of overwriting them."""
        directory = self._pending_dir
        if directory is None:
            return  # invariant: called only when pending_dir is set
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise RuntimeError(
                f"computer pending store root {directory} is not a real directory")
        directory.chmod(0o700)
        lock_fd = os.open(directory / "pending-results.lock",
                          os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            raise RuntimeError(
                "a second owner was refused the computer pending store at "
                f"{directory} — one process owns it for its lifetime") from None
        self._pending_path = directory / "pending-results.json"
        try:
            self._load_pending()
        except BaseException:
            os.close(lock_fd)
            raise
        self._lock_fd = lock_fd

    def _load_pending(self) -> None:
        path = self._pending_path
        if path is None or not path.exists():
            return  # first use: absent is empty, never an error
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or path.is_symlink():
            return self._quarantine(path, "not a regular file")
        try:
            raw = path.read_bytes().decode("utf-8")
            data = _json.loads(raw)
        except (OSError, UnicodeDecodeError, _json.JSONDecodeError) as exc:
            return self._quarantine(path, f"unreadable: {exc}")
        if not isinstance(data, dict):
            return self._quarantine(path, "top level is not an object")
        pending: dict[UUID, _PendingResult] = {}
        for key, entry in data.items():
            try:
                task_id = UUID(key)
                status = entry["status"]
                result = entry["result"]
                consumed = entry["consumed"]
            except (KeyError, TypeError, ValueError) as exc:
                return self._quarantine(path, f"entry {key!r} invalid: {exc}")
            if (status not in TERMINAL or not isinstance(result, dict)
                    or type(consumed) is not bool):
                return self._quarantine(
                    path, f"entry {key!r} has non-strict fields")
            pending[task_id] = _PendingResult(
                status=status, result=result, consumed=consumed)
        self._pending = pending

    def _quarantine(self, path: Path, why: str) -> None:
        # COPY the evidence aside; the corrupt ORIGINAL stays in place so
        # every later construction refuses again — a single rename would let
        # the next start read "absent" as first-use and discard it.
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        quarantined = path.with_name(f"{path.name}.corrupt-{stamp}")
        with contextlib.suppress(OSError):
            shutil.copy2(path, quarantined)
        raise RuntimeError(
            f"computer pending store at {path} refused as corrupt ({why}); "
            f"evidence copied to {quarantined} — the file stays corrupt in "
            "place until an operator removes or repairs it deliberately")

    def _spill(self) -> bool:
        """Atomically checkpoint private state only if results round-trip through JSON."""
        if self._pending_path is None:
            return False
        payload = {
            str(task_id): {"status": p.status, "result": p.result,
                           "consumed": p.consumed}
            for task_id, p in self._pending.items()
        }
        directory = self._pending_path.parent
        tmp_name: str | None = None
        try:
            body = _json.dumps(payload)  # strict: no default=str coercion
            fd, tmp_name = tempfile.mkstemp(
                dir=directory, prefix="pending-results.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self._pending_path)
            tmp_name = None
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
            return True
        except (OSError, TypeError, ValueError):
            log.warning("computer pending-result checkpoint failed "
                        "(entry kept in memory; callers told)", exc_info=True)
            return False
        finally:
            if tmp_name is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)

    def register(self, task_id: UUID, task: asyncio.Task[Any]) -> None:
        self._tasks[task_id] = task

    def unregister(self, task_id: UUID, task: asyncio.Task[Any]) -> None:
        if self._tasks.get(task_id) is task:
            del self._tasks[task_id]

    def executor(self, task_id: UUID) -> asyncio.Task[Any] | None:
        task = self._tasks.get(task_id)
        return task if task is not None and not task.done() else None

    def retain(self, task_id: UUID, status: str, result: Mapping[str, Any],
               *, consumed: bool = False) -> bool:
        """Retain the outcome in memory. False means the checkpoint failed, so callers cannot claim
        durable retention."""
        old = self._pending.get(task_id)
        self._pending[task_id] = _PendingResult(
            status=status, result=dict(result),
            consumed=consumed or (old.consumed if old is not None else False))
        # A retained memory entry survives only this process. Only a successful journal checkpoint
        # grants durability.
        return self._pending_path is not None and self._spill()

    def mark_consumed(self, task_id: UUID) -> bool:
        """Record live consumption so deferred delivery cannot repeat the reply once persistence
        succeeds. False means the mark is not on disk: a restart before the next checkpoint can
        redeliver."""
        old = self._pending.get(task_id)
        if old is None or old.consumed:
            return self._pending_path is not None
        self._pending[task_id] = replace(old, consumed=True)
        if not self._spill():
            self._pending[task_id] = old  # durable claim failed: undo the
            return False                  # in-memory suppression as well
        return True

    def pending_result(self, task_id: UUID) -> _PendingResult | None:
        return self._pending.get(task_id)

    def clear_pending(self, task_id: UUID) -> bool:
        """False leaves a stale checkpoint that can safely converge on the terminal row."""
        self._pending.pop(task_id, None)
        return self._spill()


def _ephemeral(scope: str, kind: str, now: datetime) -> ComputerTask:
    return ComputerTask(
        id=uuid.uuid4(), scope=scope, kind=kind, status=RUNNING,
        payload={}, origin={}, created_at=now, updated_at=now, started_at=now)


async def _finish_guarded(
    *, executors: SegmentRegistry,
    reconcile: Callable[[str], Awaitable[str]] | None,
    finish: Callable[[UUID, str, Mapping[str, Any]], Awaitable[bool]],
    task: ComputerTask, status: str, reply: Mapping[str, Any],
) -> bool:
    """Hold the scope for every guest effect until the VM confirms quiet."""
    # Journal before either wait because a restart during quiet checks or SQL could lose the
    # original outcome.
    if not executors.retain(task.id, status, cut_result(dict(reply))):
        log.error("computer task %s outcome retained in memory only; the "
                  "durable journal did not take it", task.id)
    persisted = False
    if reply.get("no_guest_effect") or await _guest_quiet(
            reconcile, task.scope, seconds=DRAIN_SECONDS):
        persisted = await finish(task.id, status, reply)
    if not persisted:
        log.error("computer task %s terminal row did not land; the retained "
                  "outcome stays journaled for recovery", task.id)
    return persisted


async def _persist_pending(
    *, executors: SegmentRegistry, tasks: ComputerTaskStore,
    clock: Callable[[], datetime], task_id: UUID,
) -> bool:
    """Persist the original result once the guest is quiet or the orphan deadline passes."""
    pending = executors.pending_result(task_id)
    if pending is None:
        return False
    try:
        row = await tasks.get(task_id)
        if row is None or row.status not in TERMINAL:
            await tasks.finish(task_id, status=pending.status,
                               result=pending.result, now=clock())
            row = await tasks.get(task_id)
    except Exception:
        log.exception("computer task retained finish failed (kept for the next pass)")
        return False
    if row is not None and row.status in TERMINAL:
        if pending.consumed and row.delivered_at is None:
            try:
                # A caller-consumed row elects the stamp alone — never a
                # deferred job, the reply already went out live.
                await tasks.elect_delivery(task_id, now=clock())
            except Exception:
                log.exception("computer task consumed disposition failed (retained)")
                return False
        if not executors.clear_pending(task_id):
            log.error("computer task %s pending entry cleared but the "
                      "checkpoint did not land; a stale entry may replay "
                      "safely on restart", task_id)
        return True
    if row is None:
        executors.clear_pending(task_id)
    return False


async def _guest_quiet(
    reconcile: Callable[[str], Awaitable[str]] | None,
    scope: str, *, seconds: float,
) -> bool:
    """Only a quiet guest confirms cancellation within the bounded wait."""
    if reconcile is None:
        return False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        with contextlib.suppress(Exception):
            if await reconcile(scope) == "quiet":
                return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.5)
