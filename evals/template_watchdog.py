"""Production telemetry and pacing for the E6 template builder."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Never, TypeVar

from nora.subject.eval_evidence import EvidenceError, RunEvidence

_T = TypeVar("_T")
_SAMPLE_SECONDS = 60
_MAX_IOWAIT = 0.30


class ProductionWatchError(EvidenceError):
    """Template building cannot continue with the production watch enabled."""


def _cpu_ticks() -> tuple[int, int]:
    try:
        with Path("/proc/stat").open(encoding="ascii") as stat:
            cpu, *fields = stat.readline().split()
        if cpu != "cpu" or len(fields) < 8:
            raise ValueError
        counters = tuple(map(int, fields[:8]))  # Guest time is already in user and nice.
        return sum(counters), counters[4]
    except (OSError, ValueError):
        raise ProductionWatchError("production watch cannot read host IO wait") from None


class CutPacing:
    def __init__(
        self, *, evidence: RunEvidence, pause_seconds: float, watch_io: bool,
    ) -> None:
        self._evidence = evidence
        self._pause_seconds = pause_seconds
        self._watch_io = watch_io
        self._started = False

    async def before_build(self) -> None:
        if self._started and self._pause_seconds:
            await asyncio.sleep(self._pause_seconds)
        if self._watch_io:
            await self._wait_for_io()
        self._started = True

    async def _wait_for_io(self) -> None:
        total, wait = _cpu_ticks()
        paused = None
        try:
            while True:
                sampled = time.monotonic()
                await asyncio.sleep(_SAMPLE_SECONDS)
                next_total, next_wait = _cpu_ticks()
                ticks, io_ticks = next_total - total, next_wait - wait
                if ticks <= 0 or not 0 <= io_ticks <= ticks:
                    raise ProductionWatchError("production watch got invalid host IO wait counters")
                if io_ticks / ticks <= _MAX_IOWAIT:
                    return
                if paused is None:
                    paused = sampled
                total, wait = next_total, next_wait
        finally:
            if paused is not None:
                self._evidence.record("watchdog.paused", seconds=time.monotonic() - paused)


async def _docker(*args: str) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            "docker", *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            limit=2**20,
        )
    except OSError:
        raise ProductionWatchError("production watch cannot start the Docker CLI") from None


async def _kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    # Drain the pipe so wait can finish even when the child filled it.
    if process.stdout is not None:
        while await process.stdout.read(65536):
            pass
    await process.wait()


def _trigger(line: bytes) -> str | None:
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict):
        return None
    logger = row.get("logger")
    # Today's production logs as `nora.app.wake`; the graph's wake modules as `nora.app.wake_*`.
    wake = isinstance(logger, str) and (
        logger == "nora.app.wake" or logger.startswith("nora.app.wake_"))
    if wake and row.get("level") == "ERROR":
        return "wake_error"
    message = row.get("message")
    if (row.get("logger") == "nora.app.bridge_queue"
            and isinstance(message, str) and "transient failure" in message):
        return "bridge_transient_failure"
    return None


async def _follow(process: asyncio.subprocess.Process, evidence: RunEvidence) -> Never:
    assert process.stdout is not None
    try:
        async for line in process.stdout:
            if (trigger := _trigger(line)) is not None:
                evidence.record("watchdog.stopped", trigger=trigger,
                                timestamp=datetime.now(UTC).isoformat())
                raise ProductionWatchError(f"production watchdog stopped the build ({trigger})")
    except (OSError, ValueError):
        raise ProductionWatchError("production watch failed to read Docker logs") from None
    raise ProductionWatchError("production watch lost the Docker log stream")


async def watch_build(
    container: str, evidence: RunEvidence, build: Callable[[], Coroutine[Any, Any, _T]],
) -> _T:
    """Race the build against the log follower, cancelling the loser."""
    check = await _docker("inspect", "--format", "{{.State.Running}}", "--", container)
    try:
        async with asyncio.timeout(10):
            output, _ = await check.communicate()
    except TimeoutError:
        raise ProductionWatchError("production watch timed out checking the container") from None
    finally:
        await _kill(check)
    if check.returncode or output.strip() != b"true":
        raise ProductionWatchError("production watch requires a running Docker container")
    _cpu_ticks()
    logs = await _docker("logs", "-f", "--since", "0s", "--", container)
    follow = asyncio.create_task(_follow(logs, evidence))
    work = asyncio.create_task(build())
    try:
        await asyncio.wait((follow, work), return_when=asyncio.FIRST_COMPLETED)
        if follow.done():
            follow.result()
        return work.result()
    finally:
        work.cancel()
        follow.cancel()
        await asyncio.gather(work, follow, return_exceptions=True)
        await _kill(logs)
