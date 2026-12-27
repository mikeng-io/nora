"""The one way the resource registry's rows are written: a change is made on the whole registry,
checked whole and stored with the operation that asked for it, or refused and nothing is stored."""

from __future__ import annotations

from collections import defaultdict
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
    Conversation,
    room_address,
    space_address,
    unit_address,
    workspace_address,
)
from nora.policy import PolicyError, refuse_ambiguous_room_names


async def change_registry(
    record: RegistryRecord, operation: OperationRecord,
    edit: Callable[[RegistryRows], RegistryRows], *, apply: bool = True,
) -> bool:
    """Store what `edit` makes of the registry. False, with nothing recorded, if that is as it was.
    Without `apply` everything is checked and nothing stored."""
    async with record.changing() as held:
        wanted = edit(held.standing)
        if wanted == held.standing:
            return False
        if reasons := refusals(wanted, held.named):
            raise RegistryRefusedError(*reasons)
        if apply:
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
        if {lies_in(address) for address in ids[room.key]} - {room.space_key}:
            reasons.append(f"room {room.key}: its server is not the one its id lies in")
    return reasons


def _unclear_names(rows: RegistryRows) -> list[str]:
    """Two of a unit called the same but for case and spaces, or one called as a network."""
    # A server nobody named, held only for the channels given, stands for no room of the unit.
    spaces = [space for space in rows.spaces if space.label or space.takes_new_channels]
    held: tuple[SpaceRow | RoomRow, ...] = (*spaces, *rows.rooms)
    called = [
        Conversation(row.platform, frozenset({row.key}), frozenset(), label=row.label or row.key,
                     primary_id=row.key, unit=row.unit_key)
        for row in held
    ]
    try:
        refuse_ambiguous_room_names(sorted(called, key=lambda one: one.primary_id))
    except PolicyError as exc:
        return [str(exc)]
    return []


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
