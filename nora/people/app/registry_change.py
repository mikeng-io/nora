"""The one way the resource registry's rows are written: a change is made on the whole registry,
checked whole and stored with the operation that asked for it, or refused and nothing is stored."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Collection
from itertools import combinations

from nora.domain.managed import OperationRecord
from nora.domain.registry_rows import (
    CHAT_PLATFORMS,
    NOTE_LENGTH,
    AddressRow,
    NamedResource,
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    RegistryTransaction,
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

#: A clash of a name with a network's, by the name and whose it is; one of two has both.
_NAME_AND_PLACE = 2
_NETWORKS = {fold_room_name(name): platform for platform, name in PLATFORM_NAMES.items()}


async def change_registry(
    record: RegistryRecord, operation: OperationRecord,
    make: Callable[[RegistryRows], RegistryRows], *, apply: bool = True,
) -> bool:
    """Store what `make` makes of the registry. False, with nothing recorded, if it is as it was.
    Without `apply` it is written and taken back, so that the database is asked too."""
    async with record.changing(keep=apply) as held:
        return await store_change(held, make(held.standing), operation)


async def store_change(
    held: RegistryTransaction, wanted: RegistryRows, operation: OperationRecord, *,
    before: RegistryRows | None = None,
) -> bool:
    """Check `wanted` whole and store it within the change that `held` is. `before`: what stands
    with the rooms that only a server's listing gives."""
    if wanted == held.standing:
        return False
    if reasons := refusals(wanted, held.named, standing=held.standing, before=before):
        raise RegistryRefusedError(*reasons)
    await held.write_registry(wanted, operation)
    return True


def name_refusal(rows: RegistryRows, standing: RegistryRows) -> str | None:
    """In one word, what is unclear about a name that `rows` brings in; None when nothing is."""
    before = _unclear_names(standing)
    clashes = [clash for clash in _unclear_names(rows) if clash not in before]
    if any(clash[0] in _NETWORKS and len(clash) == _NAME_AND_PLACE for clash in clashes):
        return "names_a_network"
    if any(not clash[0] for clash in clashes):
        return "no_name"
    return "name_taken" if clashes else None


def refusals(
    rows: RegistryRows, named: Collection[NamedResource] = (), *,
    standing: RegistryRows | None = None, before: RegistryRows | None = None,
) -> list[str]:
    """Why the registry may not be so: what a constraint of one table cannot see. What is wrong in
    `standing` already refuses nothing: a platform may call a channel as it likes, and one name of
    something that is not registered would keep everybody from every other change."""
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
    standing = standing or RegistryRows()
    unclear, known = _unclear_names(rows), _unclear_names(standing)
    reasons += [reason for clash, reason in unclear.items() if clash not in known]
    reasons += _misplaced(rows) + _unregistered(rows, named, standing, before or standing)
    return sorted(reasons)


def _misplaced(rows: RegistryRows) -> list[str]:
    """Keys that are not of the id they stand for, and channels outside the server they lie in."""
    reasons = [f"space {space.key}: its key is not of its id" for space in rows.spaces
               if space_address(space.platform, space.native_id).key != space.key]
    spaces = {(space.platform, space.native_id): space.key for space in rows.spaces}
    by_key = {space.key: space for space in rows.spaces}

    def lies_in(address: AddressRow) -> str | None:
        server, inside, channel = address.native_id.partition("/")
        space = spaces.get((address.platform, server)) if inside else None
        # An id of the server without a channel's own lies in no server and is no room beside one.
        return "" if space is not None and (not channel or channel != channel.strip()) else space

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
    gone = {unit.key for unit in rows.units if unit.state != "active"}
    reasons += [f"{kind} {row.key}: it lies in a unit that is gone"
                for kind, held in (("space", rows.spaces),
                                   ("room", [room for room in rows.rooms if not room.space_key]))
                for row in held if row.state != "removed" and row.unit_key in gone]
    return reasons


def _unclear_names(rows: RegistryRows) -> dict[tuple[str, ...], str]:
    """Two of a unit with one name, one called as a network is, a room without: why, by whose."""
    # Case and spaces tell no two apart. What waits or is gone holds no name, nor do its rooms.
    ids = defaultdict(list)
    for address in rows.addresses:
        ids[address.room_key].append(address)
    spaces = {space.key: space for space in rows.spaces}
    named: dict[tuple[str, str], list[tuple[str, SpaceRow | RoomRow]]] = defaultdict(list)
    on_network: Counter[tuple[str, str]] = Counter()
    for space in rows.spaces:
        if space.state != "active":
            continue
        # One nobody named, held only for the channels given, stands for no room of the unit.
        if space.label or space.takes_new_channels:
            on_network[space.unit_key, space.platform] += 1
            named[space.unit_key, fold_room_name(space.label or "")].append(("space", space))
    for room in rows.rooms:
        its_space = spaces.get(room.space_key or "")
        if room.state != "active" or (its_space is not None and its_space.state != "active"):
            continue
        on_network[room.unit_key, room.platform] += 1
        if its_space is not None and as_discovered(
                room, its_space, ids[room.key], rows.permits):
            continue  # the registry tells these apart
        seen = next((address.name for address in ids[room.key] if address.is_main), None)
        named[room.unit_key, fold_room_name(room.label or seen or "")].append(("room", room))
    reasons: dict[tuple[str, ...], str] = {}
    for (unit, name), held in named.items():
        called = {f"{kind} {row.key}": row for kind, row in held}
        if not name:
            reasons |= {("", where): f"{where}: it has no name"
                        for where in called if where.startswith("room ")}
            continue
        reasons |= {(name, one, other): f"{one} and {other}: one name in unit {unit}"
                    for one, other in combinations(sorted(called), 2)}
        network = _NETWORKS.get(name)
        # A network's own name is for its one room of the unit.
        reasons |= {(name, where): f"{where}: it is called as a network is"
                    for where, row in called.items() if network is not None
                    and (row.platform != network or on_network[unit, network] > 1)}
    return reasons


def _unregistered(
    rows: RegistryRows, named: Collection[NamedResource], standing: RegistryRows,
    before: RegistryRows,
) -> list[str]:
    missing = _missing(rows, named)
    if before.instance is not None:  # the first import takes in whatever is named, or nothing
        missing &= {*named} - _missing(before, named)
    # One the file does not name: what stands on it counted for nobody until now.
    closed = {space.key for space in rows.spaces if not space.takes_new_channels} - {
        space.key for space in standing.spaces}
    return [f"a {one.source} names {one.kind} {one.key}, which is not registered"
            for one in missing] + [
        f"a statement names space {one.key}, which takes no new channels: "
        "it did not count so far, and would from now on"
        for one in named if one.source == "statement" and one.kind == "space"
        and one.key in closed]


def _missing(rows: RegistryRows, named: Collection[NamedResource]) -> set[NamedResource]:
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

    return {one for one in named if (one.kind, key(one)) not in held}
