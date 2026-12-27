"""What moving, removing and bringing back a group, a server or a room makes of the registry's rows,
and what goes along with it: nobody is let in to what they could not see, and no denial is lost."""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from dataclasses import replace

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    ResourceAddress,
    ResourceKind,
    SourceKind,
    Statement,
    Subject,
)
from nora.domain.registry_rows import RegistryRows, RoomRow, SpaceRow, State, UnitRow, Waiting
from nora.domain.resource_registry import room_address, unit_address
from nora.people.app.registry_change import name_refusal
from nora.people.app.registry_stage import (
    KINDS,
    ChangeRefusedError,
    Edited,
    Effects,
    RegistryAsked,
    Stage,
    free_label,
    instance_of,
    is_unit,
    main_id,
    placed,
    refuse_names,
    rooms_with,
    row_of,
)


def move(
    stage: Stage, asked: RegistryAsked, place: ResourceAddress, row: UnitRow | SpaceRow | RoomRow,
) -> Edited:
    """Into another unit. What was said there stays with the unit that had it."""
    unit = stage.known.get(asked.unit or "")
    if isinstance(row, UnitRow) or not stage.may(instance_of(stage.rows)):
        raise ChangeRefusedError("not_allowed")
    if isinstance(row, RoomRow) and row.space_key is not None:
        raise ChangeRefusedError("with_its_server")
    if unit is None or not is_unit(stage.rows, unit) or unit.key == row.unit_key:
        raise ChangeRefusedError("no_such_unit")
    rows = stage.rows
    moving = rooms_with(rows, place)
    for room in moving:
        gone = room.state in ("removed", "retired")
        rows = placed(rows, room, replace(
            room, unit_key=unit.key, is_home=False, label=None if gone else (
                room.label or stage.told_apart.get(room.key))))
    if isinstance(row, SpaceRow):
        rows = placed(rows, row, replace(row, unit_key=unit.key))
    for room in moving:
        now = row_of(rows, room_address(*main_id(rows, room)))
        if isinstance(now, RoomRow):
            rows = free_label(rows, now)
    refuse_names(rows, stage.rows)
    places = [place, *(ResourceAddress(ResourceKind.GROUP_ROOM, room.key) for room in moving)]
    gained, lost = _changed_rights(stage, places, unit_address(row.unit_key), unit)
    return Edited(rows, place, Effects(
        new_people=None, home_room=any(room.is_home for room in moving), history_stays=True,
        rooms=_count(moving, row), others_can_join=None, gained=gained, lost=lost))


def _count(rooms: Collection[RoomRow], row: UnitRow | SpaceRow | RoomRow) -> int:
    return (sum(room.state in ("active", "waiting") for room in rooms)
            if isinstance(row, SpaceRow) else 0)


def _changed_rights(
    stage: Stage, places: list[ResourceAddress], old: ResourceAddress, new: ResourceAddress,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What somebody may do there by the new unit, and what no longer, if nothing refuses it."""
    top = instance_of(stage.rows)
    held = [one for one in stage.statements if one.resource in (*places, old, new, top)]

    def on(*where: ResourceAddress) -> list[Statement]:
        return [one for one in held if one.resource in where]

    lost = {(one.subject, one.action) for one in on(old)
            if one.effect is Effect.DENY and one.action is not Action.DIRECT}
    if lost - {(one.subject, one.action) for one in on(new, top) if one.effect is Effect.DENY}:
        raise ChangeRefusedError("loses_denial")
    asked = {(one.subject, one.action) for one in held if one.action is not Action.DIRECT}
    more, less = set[Action](), set[Action]()
    for place in places:
        around = {place, places[0], top}  # the first is the server the others lie in
        for subject, action in asked:
            before, after = (_allowed(subject, action, on(*around, unit)) for unit in (old, new))
            if after and not before:
                more.add(action)
            elif before and not after:
                less.add(action)
    if Action.VIEW in more:
        raise ChangeRefusedError("opens_history")
    return tuple(sorted(one.value for one in more)), tuple(sorted(one.value for one in less))


def _allowed(subject: Subject, action: Action, statements: Collection[Statement]) -> bool:
    of = [one for one in statements
          if one.action is action and one.subject in (subject, ANYONE)]
    return bool(of) and all(one.effect is Effect.ALLOW for one in of)


def _ended(
    stage: Stage, places: Collection[ResourceAddress], *, listed: bool,
) -> tuple[tuple[Statement, ...], Effects]:
    """What anyone may do there, and with `listed` what a member list gives, as it ends."""
    ends = [one for one in stage.statements if one.resource in places
            and one.effect is Effect.ALLOW and (
                one.subject is ANYONE or (listed and one.source.kind is SourceKind.DERIVED))]
    return tuple(ends), Effects(
        anyone_loses=tuple(sorted({one.action.value for one in ends if one.subject is ANYONE})),
        listed_people_lose=len({one.subject for one in ends if one.subject is not ANYONE}))


def _all_of(rows: RegistryRows, place: ResourceAddress) -> list[ResourceAddress]:
    rooms = [] if place.kind is ResourceKind.UNIT else rooms_with(rows, place)
    return [place, *(ResourceAddress(ResourceKind.GROUP_ROOM, room.key) for room in rooms)]


def remove(
    stage: Stage, place: ResourceAddress, row: UnitRow | SpaceRow | RoomRow,
) -> Edited:
    """Nothing more is recorded or answered there. What stands on it stays and applies to nothing,
    but for what anyone may do."""
    if isinstance(row, UnitRow):
        if not stage.may(instance_of(stage.rows)):
            raise ChangeRefusedError("not_allowed")
        if row.is_primary:
            raise ChangeRefusedError("primary")
        servers = {space.key for space in stage.rows.spaces
                   if space.unit_key == row.key and space.state != "removed"}
        if servers or any(
                room.unit_key == row.key and room.space_key is None and room.state != "removed"
                for room in stage.rows.rooms):
            raise ChangeRefusedError("not_empty")
    release, effects = _ended(stage, _all_of(stage.rows, place), listed=False)
    rooms = [] if isinstance(row, UnitRow) else rooms_with(stage.rows, place)
    rows = placed(stage.rows, row, replace(row, state="removed", waiting=None)
                if not isinstance(row, UnitRow) else replace(row, state="removed"))
    for room in rooms:
        held = row_of(rows, ResourceAddress(ResourceKind.GROUP_ROOM, room.key))
        if isinstance(held, RoomRow):
            # Another room may be the home or take the voice from now on. One of a server keeps
            # what it was called, so that it comes back with it.
            label = held.label or stage.told_apart.get(room.key)
            rows = placed(rows, held, replace(
                held, is_home=False, is_voice=False,
                label=label if isinstance(row, SpaceRow) else held.label))
    return Edited(rows, place, replace(
        effects, home_room=any(room.is_home for room in rooms), rooms=_count(rooms, row)),
        release=release)


def restore(
    stage: Stage, asked: RegistryAsked, place: ResourceAddress, row: UnitRow | SpaceRow | RoomRow,
) -> Edited:
    """Back in the unit that had it, closed, and waiting for a sign from inside as if it were new.
    Denials and administrators stay."""
    if row.state != "removed":
        raise ChangeRefusedError("not_removed")
    if not isinstance(row, RoomRow) and not stage.may(instance_of(stage.rows)):
        raise ChangeRefusedError("not_allowed")
    if isinstance(row, UnitRow):
        return Edited(placed(stage.rows, row, replace(row, state="active")), place)
    unit = row_of(stage.rows, unit_address(row.unit_key))
    if unit is None or unit.state != "active":
        raise ChangeRefusedError("no_such_unit")
    inside = None
    if isinstance(row, RoomRow) and row.space_key is not None:
        inside = row_of(stage.rows, ResourceAddress(ResourceKind.SPACE, row.space_key))
        if inside is None or inside.state != "active":
            raise ChangeRefusedError("with_its_server")
    release, effects = _ended(stage, _all_of(stage.rows, place), listed=True)
    waiting = None if inside is not None else Waiting(stage.now, stage.person)
    state: State = "active" if waiting is None else "waiting"
    if isinstance(row, SpaceRow):
        new: SpaceRow | RoomRow = replace(
            row, state=state, waiting=waiting, takes_new_channels=False, location=False,
            ambient=False, label=asked.name or row.label)
    else:
        own = None if inside is not None else False
        new = RoomRow(
            row.key, row.unit_key, row.platform, row.space_key, label=asked.name or row.label,
            location=own, ambient=own, note=row.note, state=state, waiting=waiting)
    rows = placed(stage.rows, row, new)
    # Its rooms come back with it, as closed as one that is added.
    closed = [] if isinstance(row, RoomRow) else rooms_with(rows, place)
    for room in closed:
        rows = placed(rows, room, RoomRow(
            room.key, room.unit_key, room.platform, room.space_key, label=room.label,
            note=room.note, state=room.state))
    bare = {(KINDS[place.kind], place.key), *(("room", room.key) for room in closed)}
    rows = replace(rows, permits=frozenset(
        one for one in rows.permits if (one.resource_kind, one.resource_key) not in bare))
    refuse_names(rows, stage.rows)
    return Edited(rows, place, replace(
        effects, new_people=None, others_can_join=None if inside is None else False),
        release=release)


# --- the sign from inside -------------------------------------------------


def let_in(rows: RegistryRows, place: ResourceAddress, *, name: str | None) -> RegistryRows:
    """The rows with a waiting room or server registered. A name never keeps it out: where its own
    is another's, or it has none, the end of its id is said with it."""
    row = row_of(rows, place)
    if isinstance(row, SpaceRow):
        rows = placed(rows, row, replace(row, state="active", waiting=None))
        for room in sorted(rooms_with(rows, place), key=lambda one: one.key):
            if room.state == "active":
                rows = _called(rows, room, room.label or _seen_as(rows, room))
        return rows
    if not isinstance(row, RoomRow):
        raise ChangeRefusedError("not_allowed")
    platform, native_id = main_id(rows, row)
    if name:
        rows = replace(rows, addresses=frozenset(
            replace(one, name=name) if (one.platform, one.native_id) == (platform, native_id)
            else one for one in rows.addresses))
    return _called(rows, row, row.label or name or platform)


def _seen_as(rows: RegistryRows, room: RoomRow) -> str:
    return next((one.name for one in rows.addresses
                 if one.room_key == room.key and one.is_main and one.name), room.platform)


def _called(rows: RegistryRows, row: RoomRow, said: str) -> RegistryRows:
    """`row` registered under a name that is its own in the unit."""
    others = replace(rows, rooms=rows.rooms - {row})
    ending = hashlib.sha256(row.key.encode()).hexdigest()
    for label in (row.label, f"{said} ({ending[:4]})", f"{said} ({ending[:12]})"):
        new = replace(row, state="active", waiting=None, label=label)
        if name_refusal(placed(others, None, new), others) is None:
            return free_label(placed(others, None, new), new)
    raise ChangeRefusedError("not_possible")
