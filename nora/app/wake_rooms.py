"""Connect memory admission to the engagement slots."""

import sqlalchemy as sa

from nora.domain.lineage import room_key, split_room
from nora.engagement.slot_keys import resolve_room
from nora.engagement.slots import ConversationSlots
from nora.memory import AdmissionUnavailableError
from nora.policy import Policy


def hold_room(policy: Policy, room: str, unit: str) -> str | None:
    """The room a speaking slot's hold keys, from a room reference in `unit`."""
    candidate = resolve_room(policy, room, unit=unit)
    return room_key(candidate.platform, candidate.primary_id) if candidate is not None else None


class WakeRoomSlots:
    def __init__(self, policy: Policy, slots: ConversationSlots) -> None:
        self._policy = policy
        self._slots = slots

    def resolve(self, room: str, unit: str) -> str | None:
        return hold_room(self._policy, room, unit)

    async def held(self, room: str) -> bool:
        """Whether any process holds the room; an unreadable slot is unavailable, never free."""
        platform, room_id = split_room(room)
        if platform is None:
            return False
        try:
            return await self._slots.taken((platform, room_id))
        except (sa.exc.SQLAlchemyError, OSError) as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
