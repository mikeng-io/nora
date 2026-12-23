"""Rings the devices that are owed a notice, and forgets those whose session ended
(docs/design/web/chat.md «Notifications»). What is owed is stored with her line, so nothing here
is remembered. Who may be told is asked again right before each ring."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from nora.conversation.app.audience import DirectChangeAudience
from nora.conversation.domain.notified_devices import (
    TRIES,
    LiveSessions,
    OwedNotice,
    OwedNotices,
    PushService,
)

log = logging.getLogger("nora.conversation.device_notices")

#: How often it looks for an owed notice, in seconds; lines written in between are one notice.
INTERVAL_SECONDS = 5.0
#: How often every device's session is asked about, in seconds.
SWEEP_SECONDS = 3600.0
#: How long a push service that was away is left alone after the first and the second try.
WAITS_SECONDS = (30.0, 300.0)
#: At most this many devices are taken up in one pass; the rest follow in the next.
AT_ONCE = 200


class Counts(Protocol):
    def inc(self, name: str, value: float = 1.0, **labels: object) -> None: ...


class DeviceNotices:
    """The running Nora's loop over `once` and `sweep`."""

    def __init__(
        self, *, notices: OwedNotices, push: PushService, live_sessions: LiveSessions,
        audience: DirectChangeAudience, public_key: str, metrics: Counts,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._notices = notices
        self._push = push
        self._live_sessions = live_sessions
        self._audience = audience
        self._public_key = public_key
        self._metrics = metrics
        self._sleep = sleep
        self._monotonic = monotonic

    async def run(self) -> None:
        """Ring and sweep until cancelled; a pass that fails is made again."""
        sweep_at = self._monotonic()
        while True:
            try:
                if self._monotonic() >= sweep_at:
                    await self.sweep()
                    sweep_at = self._monotonic() + SWEEP_SECONDS
                await self.once()
            except Exception as exc:  # noqa: BLE001 — names no person and no address
                log.error("device notices pass failed: error=%s", type(exc).__name__)
                self._metrics.inc("nora_errors_total", stage="device_notices")
            await self._sleep(INTERVAL_SECONDS)

    async def once(self) -> None:
        """Settle or ring every device that is owed a notice now."""
        by_person: dict[str, list[OwedNotice]] = {}
        for owed in await self._notices.owed(public_key=self._public_key, limit=AT_ONCE):
            by_person.setdefault(owed.person_id, []).append(owed)
        done = await asyncio.gather(
            *(self._person(person, owed) for person, owed in by_person.items()),
            return_exceptions=True)
        for failure in done:  # one person's failure keeps nobody else waiting
            if isinstance(failure, BaseException):
                log.error("device notice failed: error=%s", type(failure).__name__)
                self._metrics.inc("nora_errors_total", stage="device_notices")

    async def _person(self, person_id: str, notices: Sequence[OwedNotice]) -> None:
        if any(owed.looking for owed in notices):
            for owed in notices:
                await self._notices.settle(owed)
            return
        live = await self._live_sessions(person_id)
        reach = None if live is None else await self._audience.reach(person_id)
        if live is None or reach is None:
            return  # unanswered: it stays owed and is asked again in the next pass
        for owed in notices:
            if owed.session_id not in live:
                await self._notices.forget(owed.device)
            elif person_id not in reach.owners:
                await self._notices.settle(owed)
            elif await self._notices.claim(owed):
                await self._ring(owed)

    async def _ring(self, owed: OwedNotice) -> None:
        sent = await self._push.ring(owed.address)
        self._metrics.inc("nora_device_notices_total", outcome=sent)
        if sent == "gone":
            await self._notices.forget(owed.device)
        elif sent == "away" and owed.tries + 1 < TRIES:
            await self._notices.owe_again(owed, seconds=WAITS_SECONDS[owed.tries])
        else:
            await self._notices.told(owed)

    async def sweep(self) -> None:
        """Forget every device whose session ended, however it did, or whose key was replaced."""
        await self._notices.forget_other_keys(self._public_key)
        for person_id, devices in (await self._notices.sessions()).items():
            live = await self._live_sessions(person_id)
            if live is None:
                continue
            for session_id, device in devices.items():
                if session_id not in live:
                    await self._notices.forget(device)
