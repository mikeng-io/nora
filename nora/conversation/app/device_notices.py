"""Rings the devices that are owed a notice, and forgets those whose session ended
(docs/design/web/chat.md «Notifications»). What is owed is stored with her line, so nothing here
is remembered. Who may be told is asked again right before each ring."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from nora.conversation.app.audience import DirectChangeAudience
from nora.conversation.domain.notified_devices import (
    TRIES,
    LiveSessions,
    OwedNotice,
    OwedNotices,
    PushService,
    StoredSessions,
)
from nora.obs.tracing import poll_span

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


def _failed(metrics: Counts, what: str, exc: Exception) -> None:
    """Say that `what` failed, naming no person and no address."""
    log.error("%s failed: error=%s", what, type(exc).__name__)
    metrics.inc("nora_errors_total", stage="device_notices")


class DeviceNotices:
    """The running Nora's loop over `take_up`."""

    def __init__(
        self, *, notices: OwedNotices, push: PushService, live_sessions: LiveSessions,
        audience: DirectChangeAudience, public_key: str, metrics: Counts,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._notices = notices
        self._push = push
        self._live_sessions = live_sessions
        self._audience = audience
        self._public_key = public_key
        self._metrics = metrics
        self._sleep = sleep
        self._under_way: dict[str, asyncio.Task[None]] = {}

    async def run(self) -> None:
        """Ring until cancelled; a pass that fails is made again."""
        try:
            while True:
                try:
                    await self.take_up()
                except Exception as exc:  # noqa: BLE001 — the next pass looks again
                    _failed(self._metrics, "device notices pass", exc)
                await self._sleep(INTERVAL_SECONDS)
        finally:
            tasks = tuple(self._under_way.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def take_up(self) -> tuple[asyncio.Task[None], ...]:
        """Start telling each person who is owed a notice, except whoever an earlier pass is still
        telling. It waits for none of them, so one slow push service delays nobody else."""
        by_person: dict[str, list[OwedNotice]] = {}
        for owed in await self._notices.owed(
            public_key=self._public_key, limit=AT_ONCE, except_for=frozenset(self._under_way),
        ):
            by_person.setdefault(owed.person_id, []).append(owed)
        for person, notices in by_person.items():
            task = asyncio.create_task(self._tell(person, notices))
            self._under_way[person] = task
            task.add_done_callback(functools.partial(self._told, person))
        return tuple(self._under_way[person] for person in by_person)

    def _told(self, person_id: str, _task: asyncio.Task[None]) -> None:
        self._under_way.pop(person_id, None)

    async def _tell(self, person_id: str, notices: Sequence[OwedNotice]) -> None:
        for owed in notices:
            try:
                with poll_span("notice.ring"):
                    await self._one(person_id, owed)
            except Exception as exc:  # noqa: BLE001 — the person's other devices are still told
                _failed(self._metrics, "device notice", exc)

    async def _one(self, person_id: str, owed: OwedNotice) -> None:
        if owed.looking:
            await self._notices.settle(owed)
            return
        live = await self._live_sessions(person_id)
        reach = None if live is None else await self._audience.reach(person_id)
        if live is None or reach is None:
            return  # unanswered: it stays owed and is asked again in the next pass
        if owed.session_id not in live:
            await self._notices.forget_sessions(person_id, owed.session_id)
        elif person_id not in reach.owners:
            await self._notices.settle(owed)
        elif await self._notices.claim(owed):
            await self._ring(owed)

    async def _ring(self, owed: OwedNotice) -> None:
        sent = await self._push.ring(owed.address)
        self._metrics.inc("nora_device_notices_total", outcome=sent)
        if sent == "gone":
            await self._notices.forget(owed)
        elif sent == "away" and owed.tries + 1 < TRIES:
            await self._notices.owe_again(owed, seconds=WAITS_SECONDS[owed.tries])
        else:
            await self._notices.told(owed)


class DeviceSweep:
    """Forgets every device whose session ended, however it did, or whose key was replaced: each
    hour, or once at the start while notifications are off and there is no `public_key`."""

    def __init__(
        self, *, stored: StoredSessions, live_sessions: LiveSessions, public_key: str | None,
        metrics: Counts, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._stored = stored
        self._live_sessions = live_sessions
        self._public_key = public_key
        self._metrics = metrics
        self._sleep = sleep

    async def run(self) -> None:
        await self.sweep()
        while self._public_key is not None:
            await self._sleep(SWEEP_SECONDS)
            await self.sweep()

    async def sweep(self) -> None:
        """One pass over everybody; what fails for one person is made again in the next."""
        try:
            if self._public_key is not None:
                await self._stored.forget_other_keys(self._public_key)
        except Exception as exc:  # noqa: BLE001 — the sessions are still asked about
            _failed(self._metrics, "device key sweep", exc)
        try:
            stored = await self._stored.sessions()
        except Exception as exc:  # noqa: BLE001 — nothing is known, so nothing is forgotten
            _failed(self._metrics, "device sweep", exc)
            return
        for person_id, sessions in stored.items():
            try:
                live = await self._live_sessions(person_id)
                for session_id in () if live is None else sessions - live:
                    await self._stored.forget_sessions(person_id, session_id)
            except Exception as exc:  # noqa: BLE001 — everybody else is still asked about
                _failed(self._metrics, "device sweep", exc)
