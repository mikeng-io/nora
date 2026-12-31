"""The registry's rows that say what `policy.toml` says. `identity.toml` gives them nothing, and
whom the policy lists is left to the statements on record."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace

from nora.domain.access_contract import RegisteredResource, ResourceKind
from nora.domain.registry_rows import (
    AddressRow,
    PermitRow,
    RegistryRefusedError,
    RegistryRows,
    RoomRow,
    SpaceRow,
    UnitRow,
    Use,
)
from nora.domain.resource_registry import (
    INSTANCE,
    ChannelObservation,
    Conversation,
    fold_room_name,
    space_address,
    unit_address,
)
from nora.policy import Policy

_SERVERS = "discord"


def rows_from_policy(policy: Policy, observed: Collection[ChannelObservation]) -> RegistryRows:
    """The rows that say what the file says, given the channels Nora last saw. Refuses what they
    cannot hold, every reason at once."""
    reasons: list[str] = []
    rows = _rows(policy, observed, reasons)
    if reasons:
        raise RegistryRefusedError(*sorted(reasons))
    return rows


def rows_followed(policy: Policy, observed: Collection[ChannelObservation]) -> RegistryRows:
    """The same without a refusal, for who only points at them: what cannot be held is left out."""
    rows = _rows(policy, observed, [])
    units = {space.key: space.unit_key for space in rows.spaces}
    return replace(rows, rooms=frozenset(
        room if room.space_key is None or units[room.space_key] == room.unit_key
        else replace(room, space_key=None, is_voice=False) for room in rows.rooms))


def _rows(
    policy: Policy, observed: Collection[ChannelObservation], reasons: list[str],
) -> RegistryRows:
    registry = policy.registry
    described = registry.described()
    reasons += [f"space {space.key}: its channels were never listed"
                for space in registry.unlisted_spaces]
    entries = [entry for entry in policy.conversations if entry.guild]
    reasons += [f"space {_server(entry.guild)}: a server's description has no place in the rows"
                for entry in entries if entry.description]
    rooms = [(held, room) for held, room in described
             if room is not None and held.address.kind is ResourceKind.GROUP_ROOM]
    seen = {(row.guild_id, row.channel_id): row for row in observed}
    spaces = {entry.guild: _space(entry) for entry in entries}
    spaces |= _unlisted_servers(rooms, spaces, reasons)
    addresses = {(address.platform, address.native_id): address
                 for held, room in rooms for address in _ids(held, room, seen)}
    for _, room in rooms:
        if room.music_channel is not None:
            guild = room.primary_id.partition("/")[0]
            _kept_out(addresses, spaces[guild], room.music_channel, seen, use="music")
    for entry in entries:
        for channel in _chosen(entry, entry.ignore, "ignore", observed, reasons):
            _kept_out(addresses, spaces[entry.guild], channel, seen, use="excluded")
        _chosen(entry, entry.ambient_channels, "ambient", observed, reasons)
    tools = {entry.guild: entry.tools for entry in entries}
    return RegistryRows(
        instance=INSTANCE.key,
        units=frozenset(_units(policy)),
        spaces=frozenset(spaces.values()),
        rooms=frozenset(_room(held, room, spaces) for held, room in rooms),
        addresses=frozenset(addresses.values()),
        permits=frozenset(_permits(policy, rooms, spaces, tools)),
    )


def _server(guild: str) -> str:
    return space_address(_SERVERS, guild).key


def _units(policy: Policy) -> Iterable[UnitRow]:
    declared = policy.declared_units or {room.unit for room in policy.conversations}
    primary = policy.registry.primary_unit()
    return (UnitRow(key, policy._unit_names.get(key), unit_address(key) == primary,
                    policy.tells_across_rooms(key))
            for key in declared)


def _space(entry: Conversation) -> SpaceRow:
    return SpaceRow(
        _server(entry.guild), entry.unit, entry.platform, entry.guild, label=entry.label or None,
        takes_new_channels=True, location=entry.location, ambient=entry.ambient)


def _unlisted_servers(
    rooms: Collection[tuple[RegisteredResource, Conversation]], named: Mapping[str, SpaceRow],
    reasons: list[str],
) -> dict[str, SpaceRow]:
    """The servers of rooms the file lists without their server: it takes no other channel."""
    units = defaultdict(set)
    for _, room in rooms:
        guild, inside, _ = room.primary_id.partition("/")
        if room.platform == _SERVERS and inside and guild not in named:
            units[guild].add(room.unit)
    reasons += [f"space {_server(guild)}: its rooms are in {len(held)} units"
                for guild, held in units.items() if len(held) > 1]
    return {guild: SpaceRow(_server(guild), min(held), _SERVERS, guild)
            for guild, held in units.items()}


def _room(
    held: RegisteredResource, room: Conversation, spaces: Mapping[str, SpaceRow],
) -> RoomRow:
    space = _space_of(room, spaces)
    if room.discovered:
        assert space is not None  # noqa: S101 - a room is discovered in a space alone
        return RoomRow(
            held.address.key, room.unit, room.platform, space.key,
            ambient=True if room.ambient and not space.ambient else None,
            state="retired" if held.retired else "active")
    return RoomRow(
        held.address.key, room.unit, room.platform, space.key if space is not None else None,
        label=room.label, location=room.location, ambient=room.ambient, proactive=room.proactive,
        is_home=room.home_room, is_voice=room.voice, note=room.description)


def _space_of(room: Conversation, spaces: Mapping[str, SpaceRow]) -> SpaceRow | None:
    guild, inside, _ = room.primary_id.partition("/")
    return spaces.get(guild) if room.platform == _SERVERS and inside else None


def _ids(
    held: RegisteredResource, room: Conversation,
    seen: Mapping[tuple[str, str], ChannelObservation],
) -> Iterable[AddressRow]:
    for native_id in room.ids:
        guild, _, channel = native_id.partition("/")
        row = seen.get((guild, channel)) if room.platform == _SERVERS else None
        yield AddressRow(
            room.platform, native_id, "room", room_key=held.address.key,
            is_main=native_id == room.primary_id,
            name=row.name if row is not None else None,
            category=row.category if row is not None else None)


def _chosen(
    entry: Conversation, names: Iterable[str], setting: str,
    observed: Iterable[ChannelObservation], reasons: list[str],
) -> set[str]:
    """The channels a setting of the file names, by id. One it names in vain refuses the import."""
    by_name = defaultdict(set)
    for row in observed:
        if row.guild_id == entry.guild:
            by_name[fold_room_name(row.name)].add(row.channel_id)
    wanted = {fold_room_name(name) for name in names}
    if missing := sum(name not in by_name for name in wanted):
        reasons.append(f"space {_server(entry.guild)}: {missing} of the channels under {setting} "
                       "were never seen, so their ids are not known")
    return {channel for name in wanted for channel in by_name.get(name, ())}


def _kept_out(
    addresses: dict[tuple[str, str], AddressRow], space: SpaceRow, channel: str,
    seen: Mapping[tuple[str, str], ChannelObservation], *, use: Use,
) -> None:
    """A channel that is never a room, unless its id already means something."""
    row = seen.get((space.native_id, channel))
    native_id = f"{space.native_id}/{channel}"
    addresses.setdefault((space.platform, native_id), AddressRow(
        space.platform, native_id, use, space_key=space.key,
        name=row.name if row is not None else None,
        category=row.category if row is not None else None))


def _permits(
    policy: Policy, rooms: Collection[tuple[RegisteredResource, Conversation]],
    spaces: Mapping[str, SpaceRow], tools: Mapping[str, frozenset[str]],
) -> Iterable[PermitRow]:
    primary = policy.registry.primary_unit()
    for tool in policy.registry.direct_tools if primary is not None else ():
        yield PermitRow("unit", primary.key if primary is not None else "", "private", tool, True)
    for guild, offered in tools.items():
        for tool in offered:
            yield PermitRow("space", _server(guild), "group", tool, True)
    for held, room in rooms:
        if room.discovered:
            continue
        space = _space_of(room, spaces)
        inherited = tools.get(space.native_id, frozenset()) if space is not None else frozenset()
        for tool in room.tools | inherited:
            yield PermitRow("room", held.address.key, "group", tool, tool in room.tools)
