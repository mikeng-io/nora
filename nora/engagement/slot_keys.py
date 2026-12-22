"""Resolve per-room slot keys against the policy's current room topology."""

from collections.abc import Iterable

from nora.domain.lineage import PORTAL, split_room
from nora.policy import Conversation, Policy


def resolve_slot_room(
    rooms: Iterable[Conversation], ref: str, *, unit: str | None = None,
) -> Conversation | None:
    platform, room = split_room(ref)
    matches = tuple(candidate for candidate in rooms
                    if (unit is None or candidate.unit == unit)
                    and room in candidate.ids and platform in (None, candidate.platform))
    return matches[0] if len(matches) == 1 else None


def resolve_room(policy: Policy, ref: str, *, unit: str | None = None) -> Conversation | None:
    """The room `ref` names: a listed room, or a portal room by its full reference only."""
    platform, person = split_room(ref)
    if platform != PORTAL:
        return resolve_slot_room(policy.rooms(), ref, unit=unit)
    room = policy.conversation(PORTAL, person)
    return room if room is not None and unit in (None, room.unit) else None
