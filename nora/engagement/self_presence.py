"""Share room presence across tagged and scheduled turns. Policy stays fixed until restart, but
health can change at any time, so read it on every call. Treat unreadable health as unknown and omit
failed context rather than losing the turn."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Set
from typing import Any, Protocol

from nora.domain.lineage import PORTAL, room_key
from nora.domain.ports import AdapterHealth, Roster, RosterSource
from nora.domain.self_presence import (
    KnownRoom,
    Presence,
    PresenceRoom,
    TransportState,
    UnitRooms,
    transport_state,
)
from nora.policy import Conversation, Policy

log = logging.getLogger(__name__)

#: How long one `health()` or one live handle read may take. Both are on the
#: front of a turn, gathered beside the transcript and memory reads; a bridge
#: that hangs must cost a sentence, not the turn.
DEFAULT_READ_TIMEOUT_SECONDS = 1.0


class _Reports(Protocol):
    """The one adapter verb this reader needs."""

    async def health(self) -> AdapterHealth: ...


def _as_handle(value: str) -> str:
    """`noraexample` and `@noraexample` are one handle; render it one way."""
    return "@" + value.strip().lstrip("@")


class PresenceReader:
    def __init__(
        self,
        *,
        policy: Policy,
        adapters: Mapping[str, _Reports],
        handles: Mapping[str, str] | None = None,
        live_handles: Mapping[str, Callable[[], Awaitable[str | None]]] | None = None,
        rosters: Mapping[str, RosterSource] | None = None,
        self_ids: Set[str] = frozenset(),
        timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._policy = policy
        self.activity: Any = None
        # For `rooms()` only (the room tools): the SAME per-platform roster
        # map `Room` reads, and her own ids so she is not counted as one of a
        # room's members. `<presence>` never reads either.
        self._rosters = dict(rosters or {})
        self._self_ids = self_ids  # the live view, never a copy
        # The SAME map the tag path sends through (`registry.adapters`): a
        # network with no adapter here is one she cannot hear or speak on in
        # this process, which is `not_running`, not `reconnecting`.
        self._adapters = adapters
        self._declared = {
            network: _as_handle(value)
            for network, value in (handles or {}).items()
            if value and value.strip().lstrip("@")
        }
        self._live = dict(live_handles or {})
        self._timeout = timeout_seconds

    def _resolve(
        self, platform: str, conversation_id: str, direct: bool,
        allowed_rooms: frozenset[str] | None,
    ) -> tuple[Conversation | None, tuple[Conversation, ...] | None, bool]:
        """Resolve the same unit boundary for presence and room enumeration."""
        convo = None if direct else self._policy.conversation(platform, conversation_id)
        unit_convos: tuple[Conversation, ...] | None = None
        other_groups = bool(self._policy.rooms()) if direct else False
        if convo is not None:
            unit_convos = tuple(
                c for c in self._policy.rooms()
                if c.unit == convo.unit and c != convo
                and (allowed_rooms is None or room_key(c.platform, c.primary_id) in allowed_rooms)
            )
            # D1 = B: THAT other groups exist, never which. Nothing about them
            # leaves this line — not a label, not a count.
            other_groups = any(c.unit != convo.unit for c in self._policy.rooms())
        return convo, unit_convos, other_groups

    async def read(
        self, *, platform: str, conversation_id: str, direct: bool = False,
        allowed_rooms: frozenset[str] | None = None,
    ) -> Presence:
        """Where she is, standing in `(platform, conversation_id)`, now."""
        convo, unit_convos, other_groups = self._resolve(
            platform, conversation_id, direct, allowed_rooms,
        )

        networks = {platform, *(c.platform for c in unit_convos or ())}
        states, handles = await asyncio.gather(
            self._states(networks), self._handles(),
        )
        return _presence(self._policy, platform, direct, convo, unit_convos, other_groups,
                         states, handles)

    async def unit(
        self, *, platform: str, conversation_id: str, allowed_rooms: frozenset[str],
        known: Mapping[str, Roster],
    ) -> tuple[Presence, UnitRooms]:
        """`read` and `rooms` from one health read per platform; a room in `known`
        (by room key) is counted from that roster, not read again."""
        convo, unit_convos, other_groups = self._resolve(
            platform, conversation_id, False, allowed_rooms,
        )
        convos = () if convo is None or unit_convos is None else (convo, *unit_convos)
        networks = {platform, *(c.platform for c in convos)}
        states, handles, counts = await asyncio.gather(
            self._states(networks), self._handles(),
            asyncio.gather(*(self._members(c, known) for c in convos)),
        )
        presence = _presence(self._policy, platform, False, convo, unit_convos, other_groups,
                         states, handles)
        if not convos:
            return presence, UnitRooms(rooms=None, direct=False, other_groups=other_groups)
        return presence, _unit_rooms(convos, states, counts, False, other_groups)

    async def rooms(
        self, *, platform: str, conversation_id: str, direct: bool = False,
        allowed_rooms: frozenset[str] | None = None,
    ) -> UnitRooms:
        """Bound each room read to this unit. Return members=None on a failed roster read because
        zero would assert an empty room."""
        convo, unit_convos, other_groups = self._resolve(
            platform, conversation_id, direct, allowed_rooms,
        )
        if convo is None or unit_convos is None:
            return UnitRooms(rooms=None, direct=direct, other_groups=other_groups)
        # This room first, then the rest in policy order: the order the
        # operator wrote them in is the only order that is not a guess.
        convos = (convo, *unit_convos)
        states, counts = await asyncio.gather(
            self._states({c.platform for c in convos}),
            asyncio.gather(*(self._members(c, {}) for c in convos)),
        )
        return _unit_rooms(convos, states, counts, direct, other_groups)

    async def _members(self, convo: Conversation, known: Mapping[str, Roster]) -> int | None:
        """Exclude Nora and return only a count. None means membership was unreadable."""
        source = self._rosters.get(convo.platform)
        if source is None:
            return None
        roster = known.get(room_key(convo.platform, convo.primary_id))
        try:
            if roster is None:
                roster = await asyncio.wait_for(
                    source.roster(conversation_id=convo.primary_id), self._timeout,
                )
        except Exception:
            log.warning("roster read failed for a %s room; its member count is "
                        "unchecked", convo.platform, exc_info=True)
            return None
        if not roster.available:
            return None
        return sum(1 for account in roster.readers if not account & self._self_ids)

    async def _states(self, networks: set[str]) -> dict[str, TransportState]:
        ordered = sorted(networks)
        results = await asyncio.gather(*(self.state(n) for n in ordered))
        return dict(zip(ordered, results, strict=True))

    async def state(self, network: str) -> TransportState:
        """Read current network health within a deadline for both presence and send admission."""
        if network == PORTAL:
            return "up"  # This process serves it, so there is no connection to lose.
        adapter = self._adapters.get(network)
        if adapter is None:
            return "not_running"
        try:
            health = await asyncio.wait_for(adapter.health(), self._timeout)
        except Exception:
            log.warning("health() failed for %s; rendering it as unchecked", network,
                        exc_info=True)
            return "unknown"
        return transport_state(health)

    async def _handles(self) -> tuple[tuple[str, str], ...]:
        handles = dict(self._declared)
        networks = sorted(self._live)
        answers = await asyncio.gather(*(self._live_handle(n) for n in networks))
        for network, answer in zip(networks, answers, strict=True):
            if answer:
                handles[network] = answer
        return tuple(handles.items())

    async def _live_handle(self, network: str) -> str | None:
        try:
            value = await asyncio.wait_for(self._live[network](), self._timeout)
        except Exception:
            log.debug("live handle read failed for %s", network, exc_info=True)
            return None
        if not value or not value.strip().lstrip("@"):
            return None
        return _as_handle(value)


def _presence(
    policy: Policy, platform: str, direct: bool, convo: Conversation | None,
    unit_convos: tuple[Conversation, ...] | None, other_groups: bool,
    states: Mapping[str, TransportState], handles: tuple[tuple[str, str], ...],
) -> Presence:
    rooms = (convo, *(unit_convos or ())) if convo else ()
    parents = {(r.platform, r.primary_id.partition("/")[0]) for r in rooms if "/" in r.primary_id}
    servers = tuple(c for c in policy.conversations
                    if c.guild and (c.platform, c.guild) in parents
                    and convo and c.unit == convo.unit)
    return Presence(
        directory=tuple(
            KnownRoom(c.platform, c.label, c.guild or c.primary_id, c == convo, states[c.platform],
                      kind="server" if c.guild else None)
            for c in (*servers, *rooms)
        ),
        platform=platform,
        # Omit an absent label because the primary ID is private.
        label=convo.label if convo is not None else "",
        direct=direct,
        here_state=states[platform],
        unit_rooms=None if unit_convos is None else tuple(
            PresenceRoom(platform=c.platform, label=c.label, state=states[c.platform])
            for c in unit_convos
        ),
        other_groups=other_groups,
        handles=handles,
    )


def _unit_rooms(
    convos: tuple[Conversation, ...], states: Mapping[str, TransportState],
    counts: list[int | None], direct: bool, other_groups: bool,
) -> UnitRooms:
    return UnitRooms(
        rooms=tuple(
            KnownRoom(
                platform=c.platform,
                # The operator's label or nothing, never `primary_id`.
                label=c.label,
                conversation_id=c.primary_id,
                here=c is convos[0],
                state=states[c.platform],
                members=count,
                channel_name=c.channel_name,
            )
            for c, count in zip(convos, counts, strict=True)
        ),
        direct=direct,
        other_groups=other_groups,
    )
