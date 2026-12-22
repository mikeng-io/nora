"""Connect memory admission to the engagement slots."""

import sqlalchemy as sa

from nora.domain.lineage import room_key, split_room
from nora.engagement.slot_keys import resolve_room
from nora.engagement.slots import ConversationSlots, Key
from nora.memory import AdmissionUnavailableError
from nora.policy import Policy


class WakeRoomSlots:
    def __init__(self, policy: Policy, slots: ConversationSlots) -> None:
        self._policy = policy
        self._slots = slots

    def resolve(self, room: str, unit: str) -> str | None:
        key = self.key(room, unit)
        return room_key(*key) if key is not None else None

    def key(self, room: str, unit: str) -> Key | None:
        candidate = resolve_room(self._policy, room, unit=unit)
        return (candidate.platform, candidate.primary_id) if candidate is not None else None

    async def held(self, room: str) -> bool:
        """Whether any process holds the room; an unreadable slot is unavailable, never free."""
        platform, room_id = split_room(room)
        if platform is None:
            return False
        try:
            return await self._slots.taken((platform, room_id))
        except (sa.exc.SQLAlchemyError, OSError) as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
