"""Recheck a scheduled delivery against current policy and recorded outcomes."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from nora.domain.lineage import room_key, split_room
from nora.memory.domain.delivery_arbitration import STOPPED, DeliveryHistory
from nora.policy import Policy


@dataclass(frozen=True, slots=True)
class DeliveryRecheck:
    status: Literal["deliver", "withhold", "unavailable"]
    reason: str | None = None


class DeliveryArbitration:
    def __init__(self, history: DeliveryHistory, policy: Policy) -> None:
        self._history = history
        self._policy = policy

    async def owes_words(self, unit: str, intention_id: str, now: datetime) -> bool:
        """Whether an act alone leaves the intention unmet, because somebody is owed words."""
        return await self._history.owes_words(unit, intention_id, now)

    async def recheck(
        self, intention_id: str, destination: str, now: datetime, *, occurrence: str | None = None,
    ) -> DeliveryRecheck:
        """Check recorded outcomes and current eligibility at the send boundary."""
        platform, conversation_id = split_room(destination)
        if platform is None:
            return DeliveryRecheck("unavailable", "unresolved_destination")
        try:
            room = self._policy.conversation(platform, conversation_id)
            if room is None:
                return DeliveryRecheck("withhold", "room_not_allowed")
            # The room's id can have changed since the reminder, or an earlier send, was recorded.
            keys = frozenset(room_key(platform, key) for key in (room.primary_id, *room.ids))
            evidence = await self._history.read(
                room.unit, intention_id, keys, occurrence=occurrence,
            )
            await self._policy.refresh()
            current_room = self._policy.conversation(platform, conversation_id)
            if (
                current_room is None or current_room.unit != room.unit
                or current_room.primary_id != room.primary_id
                or not self._policy.proactive_allowed(
                    platform=platform, conversation_id=conversation_id,
                )
            ):
                return DeliveryRecheck("withhold", "room_not_allowed")
        except Exception:  # noqa: BLE001 — any incomplete pre-send read withholds delivery.
            return DeliveryRecheck("unavailable", "read_failed")
        if evidence is None or not evidence.current:
            stopped = evidence is not None and evidence.stopped
            return DeliveryRecheck("withhold", STOPPED if stopped else "not_current")
        if evidence.origin_room is not None and evidence.origin_room not in keys:
            return DeliveryRecheck("withhold", "wrong_destination")
        if evidence.prior is not None:
            return DeliveryRecheck("withhold", evidence.prior)
        return DeliveryRecheck("deliver")
