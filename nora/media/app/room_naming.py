"""Name the members in pictures sent in group rooms, beside the ingest path and behind the posts.
Nothing is learned from such a picture."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Protocol

from nora.media.app.face_look import IN_A_ROW
from nora.media.app.face_naming import FaceNaming, Turns
from nora.media.domain.recognition import HeldItem
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.media.recognition")

#: Somebody may ask who is in a picture right after it was sent.
TICK_SECONDS = 15.0
PER_TICK = 20


class RoomPictures(Protocol):
    async def waiting(
        self, units: Mapping[str, str], *, now: datetime, limit: int,
    ) -> tuple[HeldItem, ...]: ...

    async def not_seen(self, item: HeldItem, *, again: bool) -> None: ...

    async def partly_seen(self, item: HeldItem, known: str) -> None: ...


class RoomNaming:
    def __init__(
        self, *, units: Callable[[], Awaitable[Collection[str]]], pictures: RoomPictures,
        naming: FaceNaming, turns: Turns, metrics: Metrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._units = units
        self._pictures = pictures
        self._naming = naming
        self._turns = turns
        self._metrics = metrics
        self._clock = clock
        self._sleep = sleep

    async def run(self) -> None:
        while True:
            await self._sleep(TICK_SECONDS)
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 - never a traceback that could name a picture
                log.error("recognition: pictures of rooms were not looked at: %s",
                          type(exc).__name__)
                self._metrics.inc("nora_errors_total", stage="recognition")

    async def tick(self) -> None:
        """Look at the waiting pictures one after another. While the face service or who is known
        cannot be read they are kept as not looked at, which is never the same as nobody there."""
        # Per unit what is known and whether that is everybody; None where it cannot be read.
        units = {unit: found for unit in await self._units()
                 if (found := await self._known(unit)) is None or found[0]}
        if not units:
            return
        in_a_row = 0
        for item in await self._pictures.waiting(
                {unit: found[0] if found else "" for unit, found in units.items()},
                now=self._clock(), limit=PER_TICK):
            [unit] = item.copies
            if (found := units[unit]) is None or in_a_row >= IN_A_ROW:
                await self._pictures.not_seen(item, again=True)
                continue
            await self._turns.free()
            named = await self._naming.name(item)
            in_a_row = in_a_row + 1 if named.outage else 0
            if named.result == "unavailable":
                await self._pictures.not_seen(item, again=named.outage)
            elif not found[1]:
                await self._pictures.partly_seen(item, found[0])

    async def _known(self, unit: str) -> tuple[str, bool] | None:
        try:
            return await self._naming.known_and_whole(unit)
        except Exception as exc:  # noqa: BLE001 - never a traceback that could name a person
            log.error("recognition: who a unit knows was not read: %s", type(exc).__name__)
            self._metrics.inc("nora_errors_total", stage="recognition")
            return None
