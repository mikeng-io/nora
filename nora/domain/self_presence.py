"""Describe Nora's current room and network reachability separately from people's physical
locations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from nora.domain.platform_state import NOT_SET_UP

if TYPE_CHECKING:
    # Type-only: `ports` imports `models`, which imports this module for
    # `TagContext.presence`. A runtime import here would close that cycle.
    from .ports import AdapterHealth

#: Share network display names below both renderers because language passes cannot import the
#: agent.
PLATFORM_NAMES: dict[str, str] = {
    "signal": "Signal",
    "discord": "Discord",
    "whatsapp": "WhatsApp",
    "instagram": "Instagram",
    "telegram": "Telegram",
    "x": "X",
    "threads": "Threads",
}


def platform_name(platform: str) -> str:
    """The display name for `platform`, or the key itself when it has none."""
    return PLATFORM_NAMES.get(platform, platform)


#: A checkpoint overrides connectivity because an open socket can still refuse every send.
TransportState = Literal["up", "reconnecting", "needs_a_person", "not_running", "unknown"]


def transport_state(health: AdapterHealth) -> TransportState:
    """Report whether messages can get through without exposing adapter-specific diagnostic text."""
    if health.detail == NOT_SET_UP:
        return "not_running"
    if health.degraded or health.signed_out:
        return "needs_a_person"
    return "up" if health.connected else "reconnecting"


@dataclass(frozen=True)
class PresenceRoom:
    """Empty labels select the network name because room identifiers must remain private."""

    platform: str
    label: str
    state: TransportState


@dataclass(frozen=True)
class Presence:
    """With unit_rooms=None omit the claim because the room is unknown to policy. An empty tuple
    confirms no other rooms. Reveal only whether other groups exist.
    """

    platform: str
    label: str = ""
    direct: bool = False
    here_state: TransportState | None = None
    unit_rooms: tuple[PresenceRoom, ...] | None = None
    other_groups: bool = False
    handles: tuple[tuple[str, str], ...] = ()
    directory: tuple[KnownRoom, ...] = ()

    @classmethod
    def minimal(cls, platform: str, *, direct: bool = False) -> Presence:
        """Without a reader, report only the known network because health and other rooms are
        unverified.
        """
        return cls(platform=platform, direct=direct)


@dataclass(frozen=True)
class KnownRoom:
    """Keep the native ID for routing and derive its public reference when rendering.
    A member count of None means the roster was unreadable, distinct from zero.
    `channel_name` is the name its channel shares with another room, when `label` had to differ.
    """

    platform: str
    label: str
    conversation_id: str
    here: bool
    state: TransportState
    members: int | None = None
    kind: str | None = None
    channel_name: str = ""


@dataclass(frozen=True)
class UnitRooms:
    """A rooms value of None means no unit can be listed, distinct from a single-room unit.
    Expose only whether other groups exist so their identities cannot leak.
    """

    rooms: tuple[KnownRoom, ...] | None
    direct: bool = False
    other_groups: bool = False
