"""The `Policy` every consumer reads, built from the registry's rows instead of the file."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace

from nora.domain.access_contract import (
    ANYONE_ACTIONS,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
)
from nora.domain.ports import ChannelDirectory
from nora.domain.registry_rows import AddressRow, PermitRow, RegistryRows, RoomRow, SpaceRow
from nora.domain.resource_registry import (
    Conversation,
    DiscoveredRooms,
    unit_address,
    workspace_address,
)
from nora.policy import Policy


def policy_from_rows(
    rows: RegistryRows, statements: Collection[Statement], *,
    channels: ChannelDirectory | None = None, discovery: DiscoveredRooms | None = None,
) -> Policy:
    """`statements` are those on record: they say who is listed in a room, as the file did. What
    waits is left out, and so is what is retired, but for a channel nobody set anything on: its
    server's listing says whether that one is there."""
    # A server that takes no new channels is left out too, and its rooms read as the file's entries
    # of a server it does not name: a space in a `Policy` is one whose channels are discovered.
    # So no statement may stand on such a server (`refusals`).
    instance = rows.instance
    units = {unit.key: unit for unit in rows.units if unit.state == "active"}
    if instance is None:
        units = {}
    spaces = {space.key: space for space in rows.spaces
              if space.state == "active" and space.unit_key in units}
    ids = defaultdict(list)
    for address in rows.addresses:
        ids[address.room_key or address.space_key or ""].append(address)
    tools = _tools(rows.permits)
    listed = _Listed(statements)
    declared: list[Conversation] = []
    ambient: dict[str, set[str]] = defaultdict(set)
    kept_out: dict[str, set[str]] = defaultdict(set)
    for room in rows.rooms:
        space = spaces.get(room.space_key or "")
        channels_of = {address.native_id.partition("/")[2] for address in ids[room.key]}
        if space is not None and as_discovered(room, space, ids[room.key], rows.permits):
            if room.ambient:
                ambient[space.key] |= channels_of
        elif room.state != "active":
            # Waiting, or taken away. Its server may still report the channel, which must not
            # register it with what the server has.
            kept_out[room.space_key or ""] |= channels_of
        elif room.unit_key in units and (room.space_key is None or space is not None):
            own = tools["room", room.key, "group"]
            offered = {**tools["space", space.key, "group"], **own} if space is not None else own
            declared.append(_room(room, space, ids[room.key], _allowed(offered), listed))
    servers = {}
    music = {}
    for space in spaces.values():
        where = space.platform, space.native_id
        for address in ids[space.key]:
            channel = address.native_id.partition("/")[2]
            if address.use == "excluded":
                kept_out[space.key].add(channel)
            else:
                music[where] = Conversation(
                    space.platform, frozenset(), frozenset(), unit=space.unit_key,
                    music_channel=channel)
        if space.takes_new_channels:
            servers[where] = Conversation(
                space.platform, frozenset(), listed.at(ResourceKind.SPACE, space.key),
                label=space.label or "", tools=_allowed(tools["space", space.key, "group"]),
                location=space.location, unit=space.unit_key, ambient=space.ambient,
                guild=space.native_id, ignored_ids=frozenset(kept_out[space.key]),
                ambient_ids=frozenset(ambient[space.key]))
    primary = next((key for key, unit in units.items() if unit.is_primary), None)
    conversations = sorted(
        (*servers.values(), *declared), key=lambda one: (one.unit, one.label, one.primary_id))
    return Policy(
        conversations=tuple(conversations),
        dm_persons=(listed.direct(unit_address(primary), workspace_address(instance or ""))
                    if primary is not None else frozenset()),
        _voice_by_guild={(room.platform, room.primary_id.partition("/")[0]): room
                         for room in declared if room.voice},
        _music_by_guild=music,
        _unit_workspace=dict.fromkeys(units, instance or ""),
        units_declared=True,
        _by_guild=servers,
        _channels=channels,
        _discovery=discovery,
        _primary=primary,
        _direct_tools=_allowed(tools["unit", primary or "", "private"]),
        _unit_names={key: unit.name for key, unit in units.items() if unit.name},
        _recorded=frozenset(statements),
    )


def _tools(permits: Iterable[PermitRow]) -> Mapping[tuple[str, str, str], dict[str, bool]]:
    held: dict[tuple[str, str, str], dict[str, bool]] = defaultdict(dict)
    for permit in permits:
        held[permit.resource_kind, permit.resource_key, permit.audience][
            permit.tool_server] = permit.allowed
    return held


def _allowed(tools: Mapping[str, bool]) -> frozenset[str]:
    return frozenset(server for server, allowed in tools.items() if allowed)


def as_discovered(
    room: RoomRow, space: SpaceRow, ids: Collection[AddressRow], permits: Collection[PermitRow],
) -> bool:
    """Whether nobody set anything on it but that it is ambient. Its server's listing then gives
    it, there or gone, with a label that is told apart from the others'."""
    untouched = RoomRow(room.key, room.unit_key, room.platform, room.space_key)
    return (
        room.state != "waiting" and room.ambient is not False
        and space.takes_new_channels and len(ids) == 1
        and replace(room, ambient=None, state="active") == untouched
        and not any((one.resource_kind, one.resource_key) == ("room", room.key) for one in permits)
    )


def _room(
    room: RoomRow, space: SpaceRow | None, ids: Collection[AddressRow], tools: frozenset[str],
    listed: _Listed,
) -> Conversation:
    main = next(address for address in ids if address.is_main)
    location, ambient = room.location, room.ambient
    if space is not None:
        location = space.location if location is None else location
        ambient = space.ambient if ambient is None else ambient
    return Conversation(
        room.platform, frozenset(address.native_id for address in ids),
        listed.at(ResourceKind.GROUP_ROOM, room.key), label=room.label or main.name or "",
        tools=tools, location=bool(location), primary_id=main.native_id, unit=room.unit_key,
        ambient=bool(ambient), home_room=room.is_home, proactive=room.proactive,
        description=room.note, voice=room.is_voice,
        # Mention-only unless it is ambient, until somebody both named it and decided that.
        discovered=space is not None and (room.label is None or room.ambient is None),
    )


class _Listed:
    """Whom the statements on record name on a resource itself, as a listing of the file would."""

    def __init__(self, statements: Iterable[Statement]) -> None:
        self._held: dict[tuple[ResourceAddress, Action, Effect], set[str | None]] = (
            defaultdict(set))
        for one in statements:
            subject = one.subject.id if isinstance(one.subject, Identity) else None
            self._held[one.resource, one.action, one.effect].add(subject)

    def at(self, kind: ResourceKind, key: str) -> frozenset[str] | None:
        """Who may both speak and look, or None where anyone may."""
        where = ResourceAddress(kind, key)
        allowed = set.intersection(
            *(self._held[where, action, Effect.ALLOW] for action in ANYONE_ACTIONS))
        denied = set.union(*(self._held[where, action, Effect.DENY] for action in ANYONE_ACTIONS))
        if None in allowed:
            return None
        return frozenset(person for person in allowed - denied if person is not None)

    def direct(self, primary: ResourceAddress, instance: ResourceAddress) -> frozenset[str]:
        """Who may talk privately: allowed on the unit, and denied neither there nor above."""
        allowed = self._held[primary, Action.DIRECT, Effect.ALLOW]
        denied = set.union(*(self._held[where, Action.DIRECT, Effect.DENY]
                             for where in (primary, instance)))
        return frozenset(person for person in allowed - denied if person is not None)
