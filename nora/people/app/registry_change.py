"""The one way the resource registry's rows are written: a change is made on the whole registry,
checked whole and stored with the operation that asked for it, or refused and nothing is stored."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Collection

from nora.domain.managed import OperationRecord
from nora.domain.registry_rows import (
    CHAT_PLATFORMS,
    NOTE_LENGTH,
    AddressRow,
    NamedResource,
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    RoomRow,
    SpaceRow,
)
from nora.domain.resource_registry import (
    fold_room_name,
    room_address,
    space_address,
    unit_address,
    workspace_address,
)
from nora.domain.self_presence import PLATFORM_NAMES
from nora.people.app.registry_policy import as_discovered

_NETWORKS = {fold_room_name(name): platform for platform, name in PLATFORM_NAMES.items()}


async def change_registry(
    record: RegistryRecord, operation: OperationRecord,
    make: Callable[[RegistryRows], RegistryRows], *, apply: bool = True,
) -> bool:
    """Store what `make` makes of the registry. False, with nothing recorded, if it is as it was.
    Without `apply` it is written and taken back, so that the database is asked too."""
    async with record.changing(keep=apply) as held:
        wanted = make(held.standing)
        if wanted == held.standing:
            return False
        if reasons := refusals(wanted, held.named):
            raise RegistryRefusedError(*reasons)
        await held.write_registry(wanted, operation)
        return True


def refusals(rows: RegistryRows, named: Collection[NamedResource] = ()) -> list[str]:
    """Why the registry may not be so: what a constraint of one table cannot see."""
    reasons = []
    if rows.instance is None and rows.units:
        reasons.append("there are units and no instance they belong to")
    reasons += [f"unit {unit.key!r}: its key may hold only letters, digits and - . _ ~"
                for unit in rows.units if unit_address(unit.key).key != unit.key]
    reasons += [f"{kind} {row.key}: {row.platform!r} is no chat platform"
                for kind, held in (("space", rows.spaces), ("room", rows.rooms))
                for row in held if row.platform not in CHAT_PLATFORMS]
    reasons += [f"room {room.key}: its note has {len(room.note)} characters, "
                f"and {NOTE_LENGTH} is the most"
                for room in rows.rooms if room.note is not None and len(room.note) > NOTE_LENGTH]
    reasons += _misplaced(rows) + _unclear_names(rows) + _unregistered(rows, named)
    return sorted(reasons)


def _misplaced(rows: RegistryRows) -> list[str]:
    """Keys that are not of the id they stand for, and channels outside the server they lie in."""
    reasons = [f"space {space.key}: its key is not of its id" for space in rows.spaces
               if space_address(space.platform, space.native_id).key != space.key]
    spaces = {(space.platform, space.native_id): space.key for space in rows.spaces}
    by_key = {space.key: space for space in rows.spaces}

    def lies_in(address: AddressRow) -> str | None:
        server, inside, _ = address.native_id.partition("/")
        return spaces.get((address.platform, server)) if inside else None

    ids = defaultdict(list)
    for address in rows.addresses:
        if address.room_key is not None:
            ids[address.room_key].append(address)
        elif lies_in(address) != address.space_key:
            reasons.append(f"address {address.platform} {address.native_id}: "
                           "it is not a channel of its server")
    for room in rows.rooms:
        main = [address for address in ids[room.key] if address.is_main]
        if len(main) != 1:
            reasons.append(f"room {room.key}: it needs one main id and has {len(main)}")
        elif room_address(room.platform, main[0].native_id).key != room.key:
            reasons.append(f"room {room.key}: its key is not of its main id")
        space = by_key.get(room.space_key or "")
        if space is not None and space.unit_key != room.unit_key:
            reasons.append(f"room {room.key}: its server is in another unit")
        if {lies_in(address) for address in ids[room.key]} - {room.space_key}:
            reasons.append(f"room {room.key}: its server is not the one its id lies in")
    return reasons


def _unclear_names(rows: RegistryRows) -> list[str]:
    """Two of a unit called the same but for case and spaces, or one called as a network is."""
    ids = defaultdict(list)
    for address in rows.addresses:
        ids[address.room_key].append(address)
    spaces = {space.key: space for space in rows.spaces}
    named: dict[tuple[str, str], list[tuple[str, SpaceRow | RoomRow]]] = defaultdict(list)
    on_network: Counter[tuple[str, str]] = Counter()
    for space in rows.spaces:
        # One nobody named, held only for the channels given, stands for no room of the unit.
        if space.label or space.takes_new_channels:
            on_network[space.unit_key, space.platform] += 1
            named[space.unit_key, fold_room_name(space.label or "")].append(("space", space))
    for room in rows.rooms:
        on_network[room.unit_key, room.platform] += 1
        its_space = spaces.get(room.space_key or "")
        if its_space is not None and as_discovered(
                room, its_space, ids[room.key], rows.permits):
            continue  # the registry tells these apart
        seen = next((address.name for address in ids[room.key] if address.is_main), None)
        named[room.unit_key, fold_room_name(room.label or seen or "")].append(("room", room))
    reasons = []
    for (unit, name), held in named.items():
        called = sorted(f"{kind} {row.key}" for kind, row in held)
        if name and len(called) > 1:
            reasons.append(f"{' and '.join(called)}: one name in unit {unit}")
        network = _NETWORKS.get(name)
        # A network's own name is for its one room of the unit.
        if network is not None and any(
                row.platform != network or on_network[unit, network] > 1 for _, row in held):
            reasons.append(f"{' and '.join(called)}: it is called as a network is")
    return reasons


def _unregistered(rows: RegistryRows, named: Collection[NamedResource]) -> list[str]:
    held = rows.resources()
    rooms = {f"{address.platform}/{address.native_id}": address.room_key
             for address in rows.addresses}

    def key(one: NamedResource) -> str | None:
        if not one.raw:
            return one.key
        if one.kind == "room":
            return rooms.get(one.key)
        if one.kind == "space":
            platform, _, server = one.key.partition("/")
            return space_address(platform, server).key
        return (unit_address if one.kind == "unit" else workspace_address)(one.key).key

    return [f"a {one.source} names {one.kind} {one.key}, which is not registered"
            for one in named if (one.kind, key(one)) not in held]
