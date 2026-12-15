"""Run pending graph debriefs after their engagement slot attempts are spent."""

import logging
from typing import Protocol

from nora.app.wake_rooms import WakeRoomSlots
from nora.config import CognitionConfig, StandingConfig
from nora.domain.standing import GRAPH_DEBRIEF_STORE_CALLS
from nora.engagement.slots import ConversationSlots
from nora.engagement.stages import graph_debrief
from nora.memory import MAX_SLOT_ATTEMPTS, DebriefObligation

log = logging.getLogger(__name__)


def debrief_wait_bound(cognition: CognitionConfig, standing: StandingConfig) -> float:
    """The slot hold and the wake-poller attempts after that slot budget is spent."""
    attempt = standing.timeout_seconds + GRAPH_DEBRIEF_STORE_CALLS * standing.store_timeout_seconds
    return standing.max_slot_hold_seconds + MAX_SLOT_ATTEMPTS * (cognition.tick_seconds + attempt)


class RetryStore(Protocol):
    async def pending_retries(self, unit: str | None = None) -> tuple[DebriefObligation, ...]: ...
    async def pending_retry(self, row: DebriefObligation) -> DebriefObligation | None: ...
    async def record_retry_failure(self, row: DebriefObligation) -> None: ...


class WakeDebriefRetry:
    def __init__(
        self, wiring: graph_debrief.Wiring, store: RetryStore, rooms: WakeRoomSlots,
        slots: ConversationSlots,
    ) -> None:
        self._wiring = wiring
        self._store = store
        self._rooms = rooms
        self._slots = slots

    async def poll(self, unit: str | None = None) -> None:
        for row in await self._store.pending_retries(unit):
            try:
                await self._retry(row)
            except Exception:
                log.exception("Wake debrief retry failed")

    async def _retry(self, row: DebriefObligation) -> None:
        key = self._rooms.key(row.room, row.unit)
        if key is None:
            await self._store.record_retry_failure(row)
            return
        if not self._slots.try_acquire(key):
            return
        try:
            current = await self._store.pending_retry(row)
            if current is not None:
                await graph_debrief.run_retry(self._wiring, current)
                await self._store.record_retry_failure(current)
        finally:
            self._slots.release_and_dispatch(key)
