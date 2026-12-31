"""Recheck a scheduled delivery against current policy and recorded outcomes."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from nora.access import IdentityAccess
from nora.domain.access_contract import Action
from nora.domain.lineage import PORTAL, room_key, split_room
from nora.domain.managed import Verdict
from nora.domain.management import Scope, ScopeKind
from nora.memory.domain.delivery_arbitration import STOPPED, DeliveryHistory
from nora.policy import Policy


@dataclass(frozen=True, slots=True)
class DeliveryRecheck:
    #: `hold`: not now, and what is due stays due.
    status: Literal["deliver", "withhold", "hold", "unavailable"]
    reason: str | None = None


class DeliveryArbitration:
    def __init__(
        self, history: DeliveryHistory, policy: Policy, access: IdentityAccess,
    ) -> None:
        self._history = history
        self._policy = policy
        self._access = access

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
            ids = {room.primary_id, *room.ids}
            if platform == PORTAL:  # keyed on its person, who may have gone by another id then
                ids.update(await self._access.identity_ids(conversation_id) or ())
            keys = frozenset(room_key(platform, key) for key in ids)
            evidence = await self._history.read(
                room.unit, intention_id, keys, occurrence=occurrence,
            )
            await self._policy.refresh()
            current_room = self._policy.conversation(platform, conversation_id)
            if (
                current_room is None or current_room.unit != room.unit
                or current_room.primary_id != room.primary_id
                or (platform != PORTAL and not self._policy.proactive_allowed(
                    platform=platform, conversation_id=conversation_id,
                ))
            ):
                return DeliveryRecheck("withhold", "room_not_allowed")
            if platform == PORTAL and not await self.private_chat_allowed(conversation_id):
                return DeliveryRecheck("hold", "room_not_allowed")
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

    async def private_chat_allowed(self, person: str) -> bool:
        """Whether the person of a portal room may have a private chat now. What is due there was
        asked for there, which admission saw to. Raises when it cannot be told."""
        room, holder = self._policy.conversation(PORTAL, person), await self._access.direct_holder(
            PORTAL, person)
        if room is None or holder is None:
            return False
        found = await self._access.check(
            scope=Scope(ScopeKind.UNIT, room.unit), person_id=holder, permit=Action.DIRECT)
        if found.verdict is Verdict.UNAVAILABLE:
            raise LookupError("whether a private chat is allowed could not be told")
        return found.allowed
