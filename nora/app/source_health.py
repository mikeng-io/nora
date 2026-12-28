"""Record the first sample so restarts are visible, then every change, and a steady state once a
minute, so silence in the record means that nothing was recorded. A quiet socket may lack a
heartbeat, so stale means unproven health. Failed reads are unknown,
distinct from disconnection. Remember transitions only after a successful write so the next sample
can retry."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nora.domain.model_answers import ModelAnswers
from nora.domain.platform_state import NOT_SET_UP
from nora.domain.ports import AdapterHealth, SourceHealthLog
from nora.domain.source_health import STATUS_SCOPE

log = logging.getLogger("nora.app.source_health")

#: `PlatformSilent`'s threshold (`deploy/prometheus/rules/nora.yml`).
STALE_AFTER_SECONDS = 900.0
# ponytail: a steady adapter contributes at most one reading per minute, whatever its state.
STEADY_READING_INTERVAL_MS = 60_000
_MINUTE_MS = 60_000
#: How long whoever takes a reading waits for its row to be written.
WRITE_TIMEOUT_SECONDS = 5.0
#: The source of what is recorded of her work on messages, for the status read alone.
MESSAGES = "messages"
#: The same, of whether her model answers her.
MODEL = "model"
#: How often that is asked, as often as a platform is.
SAMPLE_SECONDS = 10.0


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
    if health.signed_out:
        return "signed_out"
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

    async def sample(
        self, health: AdapterHealth, *, scope: str = "", since: float | None = None,
    ) -> None:
        """Record a state change, or a steady state when its reading is due. A change known to have
        begun at `since` is dated at the full minute after it, once that is over. A platform that
        was never set up has no health: only Status is told that it is not."""
        if health.detail == NOT_SET_UP:
            # Under the status scope, which is no evidence for memory or for having been up.
            await self._transition(health.platform, STATUS_SCOPE, NOT_SET_UP, "")
            return
        await self._transition(
            health.platform, scope, state_of(health, stale_after=self._stale_after), health.detail,
            since=since,
        )

    async def told(
        self, source: str, state: str, *, scope: str, since: float | None = None,
    ) -> None:
        """Record what a source says of itself, `since` as in `sample`. That it is unknown is told
        once: the next state may have begun before that would be told again."""
        if state != "unknown" or self._last.get(source, ("",))[0] != state:
            await self._transition(source, scope, state, "", since=since)

    async def unknown(self, platform: str, *, scope: str = "") -> None:
        """`health()` raised for `platform`."""
        await self._transition(platform, scope, "unknown", "health() raised")

    async def _transition(
        self, platform: str, scope: str, state: str, detail: str, *, since: float | None = None,
    ) -> None:
        now = int(self._clock() * 1000)
        last_state, last_at = self._last.get(platform, ("", 0))
        steady = last_state == state
        if steady and now - last_at < STEADY_READING_INTERVAL_MS:
            return
        at_ms = now
        if since is not None and not steady:
            # Not before a saved reading, or the history would tell of a change that was none.
            at_ms = math.ceil(max(since * 1000, last_at) / _MINUTE_MS) * _MINUTE_MS
            if at_ms > now:
                return
        if await written_in_time(self._log.record(
            source=platform, scope=scope, event="poll" if steady else "transition",
            outcome=state, at_ms=at_ms, detail=detail,
        ), platform, within=self._timeout):
            self._last[platform] = state, now
        else:
            self._metrics.inc("nora_errors_total", stage="source_health", platform=platform)


async def record_messages(
    health: Callable[[], Awaitable[dict[str, Any]]], recorder: AdapterHealthRecorder,
) -> None:
    """Record whether she works on messages, as `BridgeRuntime.health` says it now. One that hangs
    or fails is not known to work."""
    try:
        found = await asyncio.wait_for(health(), WRITE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 — what is asked may not end the asking
        log.error("work on messages could not be checked: %s", type(exc).__name__)
        await recorder.unknown(MESSAGES, scope=STATUS_SCOPE)
        return
    await recorder.sample(
        AdapterHealth(MESSAGES, connected=found["ok"], detail=found["detail"]), scope=STATUS_SCOPE)


async def record_messages_forever(
    health: Callable[[], Awaitable[dict[str, Any]]], recorder: AdapterHealthRecorder, *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """A task of its own, so neither the end of the work nor a platform that hangs stops it."""
    while True:
        # First, for nothing has failed yet at a start, and one start after another would say `up`.
        await sleep(SAMPLE_SECONDS)
        await record_messages(health, recorder)


async def record_model(answers: ModelAnswers, recorder: AdapterHealthRecorder) -> None:
    """Record how her model is, or nothing while what was recorded last still stands."""
    if (known := answers.known()) is not None:
        state, since = known
        await recorder.told(MODEL, state, scope=STATUS_SCOPE, since=since)


async def record_model_forever(answers: ModelAnswers, recorder: AdapterHealthRecorder) -> None:
    """What is known goes on being recorded while she asks nothing."""
    while True:
        await record_model(answers, recorder)
        await asyncio.sleep(SAMPLE_SECONDS)
