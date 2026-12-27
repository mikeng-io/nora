"""What each change somebody asks for makes of the registry's rows, and why it may not be made.
Nothing here reads or writes: `registry_operations` decides who asks and stores what comes out."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from uuid import uuid4

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
)
from nora.domain.registry_rows import (
    AddressRow,
    PermitRow,
    RegistryRows,
    RoomRow,
    SpaceRow,
    State,
    UnitRow,
    Waiting,
)
from nora.domain.resource_registry import room_address, space_address, unit_address
from nora.people.app.registry_moves import move, remove, restore
from nora.people.app.registry_stage import (
    GROUP_IDS,
    INSTANCE_SETTINGS,
    SERVER_IDS,
    SETTINGS_OF,
    ChangeRefusedError,
    Edited,
    Effects,
    RegistryAsked,
    Rejected,
    Setting,
    Stage,
    free_label,
    instance_of,
    is_unit,
    parent_of,
    placed,
    refuse_names,
    revision_of,
    rooms_with,
    row_of,
    state_of,
)


def decide(stage: Stage, asked: RegistryAsked) -> Edited:
    """What `asked` makes of the registry, or `ChangeRefusedError`."""
    if asked.kind == "add_unit":
        return _add_unit(stage, asked)
    if asked.kind in ("add_room", "add_space"):
        return _add(stage, asked)
    place = stage.known.get(asked.subject or "")
    row = None if place is None else row_of(stage.rows, place)
    if place is None or row is None or not stage.may(place):
        # One answer, whether it is out of reach, not theirs to change or not there at all.
        raise ChangeRefusedError("not_allowed")
    now = revision_of(stage.rows, place)
    if asked.revision != now:
        raise ChangeRefusedError("stale_revision", revision=now)
    if asked.kind == "restore_resource":
        return restore(stage, asked, place, row)
    state = state_of(stage.rows, row)
    if state in ("removed", "retired"):
        raise ChangeRefusedError("not_allowed")
    if asked.kind == "remove_resource":
        return remove(stage, place, row)
    if state == "waiting" and asked.kind != "move_resource":
        raise ChangeRefusedError("waiting")
    return (move if asked.kind == "move_resource" else _change)(stage, asked, place, row)


def _add_unit(stage: Stage, asked: RegistryAsked) -> Edited:
    top = instance_of(stage.rows)
    if not stage.may(top):
        raise ChangeRefusedError("not_allowed")
    first = not any(unit.is_primary for unit in stage.rows.units)
    unit = UnitRow(f"unit-{uuid4().hex[:12]}", asked.name, is_primary=first)
    place = unit_address(unit.key)
    # Whoever makes the first group talks with her there and in private (connections.md, Set-up).
    given = (Action.SPEAK, Action.VIEW, Action.DIRECT) if first and stage.may_grant else ()
    return Edited(placed(stage.rows, None, unit), place, add=tuple(
        Statement(Identity(stage.person), action, place, Effect.ALLOW) for action in given))


def _add(stage: Stage, asked: RegistryAsked) -> Edited:
    """A room or a server by its platform's id. It waits for a sign from inside."""
    server = asked.kind == "add_space"
    shape = (SERVER_IDS if server else GROUP_IDS).get(asked.platform)
    if shape is None or shape.fullmatch(asked.native_id) is None:
        raise ChangeRefusedError("no_such_place")
    unit = stage.known.get(asked.unit or "")
    if unit is None or not is_unit(stage.rows, unit) or not stage.may(unit):
        raise ChangeRefusedError("no_such_unit")
    if server and not stage.may(instance_of(stage.rows)):
        raise ChangeRefusedError("not_allowed")
    place = (space_address if server else room_address)(asked.platform, asked.native_id)
    inside = None if server else _server_of(stage.rows, asked.platform, asked.native_id)
    if asked.platform in SERVER_IDS and not server and (
            inside is None or inside.unit_key != unit.key or inside.state != "active"
            or not stage.may(ResourceAddress(ResourceKind.SPACE, inside.key))):
        raise ChangeRefusedError("no_such_place")
    held = row_of(stage.rows, place)
    if held is not None and held.state == "removed" and not isinstance(held, UnitRow) and (
            held.unit_key == unit.key and stage.may(place)):
        return restore(stage, asked, place, held)
    taken = next((row for row in stage.rows.addresses
                  if (row.platform, row.native_id) == (asked.platform, asked.native_id)), None)
    if held is not None or taken is not None:
        raise ChangeRefusedError(_held_already(stage, place, held, taken))
    if inside is not None and inside.takes_new_channels:
        raise ChangeRefusedError("no_such_place")  # she has all the channels she is shown there
    waiting = None if inside is not None else Waiting(stage.now, stage.person)
    state: State = "active" if waiting is None else "waiting"
    if server:
        new: SpaceRow | RoomRow = SpaceRow(
            place.key, unit.key, asked.platform, asked.native_id, label=asked.name, state=state,
            waiting=waiting)
        rows = placed(stage.rows, None, new)
    else:
        own = None if inside is not None else False
        new = RoomRow(
            place.key, unit.key, asked.platform, None if inside is None else inside.key,
            label=asked.name, location=own, ambient=own, state=state, waiting=waiting)
        rows = replace(placed(stage.rows, None, new), addresses=stage.rows.addresses | {AddressRow(
            asked.platform, asked.native_id, "room", room_key=place.key, is_main=True)})
        rows = free_label(rows, new)
    refuse_names(rows, stage.rows)
    return Edited(rows, place, Effects(
        new_people=None, others_can_join=None if waiting is not None else False))


def _held_already(
    stage: Stage, place: ResourceAddress, held: UnitRow | SpaceRow | RoomRow | None,
    taken: AddressRow | None,
) -> Rejected:
    """What is said of an id that means something: nothing of a place beyond the caller's reach."""
    where = place
    if taken is not None:
        kind, key = ((ResourceKind.GROUP_ROOM, taken.room_key) if taken.room_key is not None
                     else (ResourceKind.SPACE, taken.space_key))
        where = ResourceAddress(kind, key or "")
    if not stage.may(where):
        return "no_such_place"
    return "other_unit" if held is not None and held.state == "removed" else "already_registered"


def _server_of(rows: RegistryRows, platform: str, native_id: str) -> SpaceRow | None:
    guild, _, _ = native_id.partition("/")
    return next((space for space in rows.spaces
                 if (space.platform, space.native_id) == (platform, guild)), None)


def _change(
    stage: Stage, asked: RegistryAsked, place: ResourceAddress, row: UnitRow | SpaceRow | RoomRow,
) -> Edited:
    names = frozenset(asked.settings)
    if not names or names - SETTINGS_OF[place.kind]:
        raise ChangeRefusedError("not_a_setting")
    needed: set[ResourceAddress | None] = (
        {instance_of(stage.rows)} if names & INSTANCE_SETTINGS else set())
    if isinstance(row, RoomRow):
        # Either is taken from another room: the home from any of the unit, the voice in one server.
        needed |= {unit_address(row.unit_key)} if "home_room" in names else set()
        needed |= {parent_of(stage.rows, place)} if "voice" in names else set()
    if not all(where is not None and stage.may(where) for where in needed):
        raise ChangeRefusedError("not_allowed")
    rows, values = stage.rows, asked.settings
    if isinstance(row, UnitRow):
        return Edited(placed(rows, row, replace(row, name=_text(values["name"]))), place)
    if isinstance(row, SpaceRow):
        rows = _change_server(stage, row, values)
    else:
        rows = _change_room(stage, row, values)
    refuse_names(rows, stage.rows)
    return Edited(rows, place)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _switch(value: object) -> bool:
    if not isinstance(value, bool):
        raise ChangeRefusedError("not_a_setting")
    return value


def _change_server(
    stage: Stage, space: SpaceRow, values: Mapping[Setting, object],
) -> RegistryRows:
    new = replace(
        space,
        label=_text(values["name"]) if "name" in values else space.label,
        ambient=_switch(values.get("ambient", space.ambient)),
        location=_switch(values.get("location_disclosure", space.location)),
        takes_new_channels=_switch(values.get("takes_new_channels", space.takes_new_channels)))
    rows = placed(stage.rows, space, new)
    if space.takes_new_channels and not new.takes_new_channels:
        # What the listing gave until now stays, by the name it has: those are the channels given.
        for room in rooms_with(rows, space_address(space.platform, space.native_id)):
            label = stage.told_apart.get(room.key)
            if room.label is None and label is not None:
                rows = placed(rows, room, replace(room, label=label))
    if "tools" not in values:
        return rows
    chosen = _tools(stage, values["tools"])
    own = {one.resource_key for one in rows.permits if one.resource_kind == "room"}
    theirs = {(one.resource_key, one.tool_server) for one in rows.permits
              if one.resource_kind == "room"}
    return replace(rows, permits=frozenset(
        one for one in rows.permits
        if (one.resource_kind, one.resource_key) != ("space", space.key)
    ) | {PermitRow("space", space.key, "group", tool, True) for tool in chosen} | {
        # A room with tools of its own keeps them, whatever its server's become.
        PermitRow("room", room.key, "group", tool, False)
        for room in rows.rooms if room.space_key == space.key and room.key in own
        for tool in chosen if (room.key, tool) not in theirs})


def _tools(stage: Stage, value: object) -> frozenset[str]:
    chosen = frozenset(value) if isinstance(value, (tuple, list, frozenset)) else None
    if chosen is None or chosen - frozenset(stage.tool_servers):
        raise ChangeRefusedError("not_a_setting")
    return chosen


def _change_room(
    stage: Stage, room: RoomRow, values: Mapping[Setting, object],
) -> RegistryRows:
    def inherits(name: Setting, now: bool | None) -> bool | None:
        value = values.get(name, now)
        if value is None and room.space_key is None:
            raise ChangeRefusedError("not_a_setting")  # it lies in no server that has one
        return None if value is None else _switch(value)

    new = replace(
        room,
        label=_text(values["name"]) if "name" in values else (
            room.label or stage.told_apart.get(room.key)),
        note=_text(values["purpose"]) if "purpose" in values else room.note,
        ambient=inherits("ambient", room.ambient),
        location=inherits("location_disclosure", room.location),
        proactive=_switch(values.get("proactive", room.proactive)),
        is_home=_switch(values.get("home_room", room.is_home)),
        is_voice=_switch(values.get("voice", room.is_voice)))
    if new.is_voice and room.space_key is None:
        raise ChangeRefusedError("not_a_setting")
    rows = placed(stage.rows, room, new)
    for other in rows.rooms - {new}:
        kept = replace(
            other,
            is_home=other.is_home and not (new.is_home and other.unit_key == new.unit_key),
            is_voice=other.is_voice and not (new.is_voice and other.space_key == new.space_key))
        if kept != other:
            rows = placed(rows, other, kept)
    if "tools" in values:
        rows = _room_tools(stage, rows, new, values["tools"])
    return free_label(rows, new)


def _room_tools(
    stage: Stage, rows: RegistryRows, room: RoomRow, value: object,
) -> RegistryRows:
    """Its own choice says yes or no of every tool server, so a later one of its server is out."""
    others = frozenset(one for one in rows.permits
                       if (one.resource_kind, one.resource_key) != ("room", room.key))
    if value is None:
        if room.space_key is None:
            raise ChangeRefusedError("not_a_setting")
        return replace(rows, permits=others)
    chosen = _tools(stage, value)
    every = frozenset(stage.tool_servers) | {
        one.tool_server for one in others if one.resource_key == room.space_key}
    return replace(rows, permits=others | {
        PermitRow("room", room.key, "group", tool, tool in chosen) for tool in every})
