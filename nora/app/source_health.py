"""Record the first sample so restarts are visible, then every change, and a steady state once a
minute, so silence in the record means that nothing was recorded. A quiet socket may lack a
heartbeat, so stale means unproven health. Failed reads are unknown,
distinct from disconnection. Remember transitions only after a successful write so the next sample
can retry."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nora.domain.ports import AdapterHealth, SourceHealthLog

log = logging.getLogger("nora.app.source_health")

#: `PlatformSilent`'s threshold (`deploy/prometheus/rules/nora.yml`).
STALE_AFTER_SECONDS = 900.0
# ponytail: a steady adapter contributes at most one reading per minute, whatever its state.
STEADY_READING_INTERVAL_MS = 60_000
#: How long whoever takes a reading waits for its row to be written.
WRITE_TIMEOUT_SECONDS = 5.0


async def written_in_time(
    record: Awaitable[bool], source: str, *, within: float | None = None,
) -> bool:
    """Whether the reading was written. A write that fails or hangs is given up, and logged
    without its values: a detail is some service's own text."""
    try:
        return await asyncio.wait_for(record, WRITE_TIMEOUT_SECONDS if within is None else within)
    except Exception as exc:  # noqa: BLE001 — a lost reading never stops what was being done
        log.error("source health reading not written (%s): %s", source, type(exc).__name__)
        return False


def state_of(health: AdapterHealth, *, stale_after: float = STALE_AFTER_SECONDS) -> str:
    if not health.connected:
        return "down"
    if health.degraded:
        return "degraded"
    age = health.last_event_age_seconds
    return "stale" if age is not None and age > stale_after else "up"


class AdapterHealthRecorder:
    def __init__(
        self, *, log: SourceHealthLog, metrics: Any,
        clock: Callable[[], float] = time.time,
        timeout_seconds: float = WRITE_TIMEOUT_SECONDS,
        stale_after_seconds: float = STALE_AFTER_SECONDS,
    ) -> None:
        self._timeout = timeout_seconds
        self._stale_after = stale_after_seconds
        self._log = log
        self._metrics = metrics
        self._clock = clock
        self._last: dict[str, tuple[str, int]] = {}

    async def sample(self, health: AdapterHealth) -> None:
        """Record a state change, or a steady state when its reading is due."""
        await self._transition(
            health.platform, state_of(health, stale_after=self._stale_after), health.detail,
        )

    async def unknown(self, platform: str) -> None:
        """`health()` raised for `platform`."""
        await self._transition(platform, "unknown", "health() raised")

    async def _transition(self, platform: str, state: str, detail: str) -> None:
        now = int(self._clock() * 1000)
        last_state, last_at = self._last.get(platform, ("", now))
        steady = last_state == state
        if steady and now - last_at < STEADY_READING_INTERVAL_MS:
            return
        if await written_in_time(self._log.record(
            source=platform, scope="", event="poll" if steady else "transition",
            outcome=state, at_ms=now, detail=detail,
        ), platform, within=self._timeout):
            self._last[platform] = state, now
        else:
            self._metrics.inc("nora_errors_total", stage="source_health", platform=platform)
