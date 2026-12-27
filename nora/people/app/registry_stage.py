"""What a change of the registry is decided on: the request, the rows as they stand with what the
servers' listings give, what comes out, and why it is refused."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Literal

from nora.domain.access_contract import RegisteredResource, ResourceAddress, ResourceKind, Statement
from nora.domain.registry_rows import (
    AddressRow,
    NamedResource,
    RegistryRows,
    RoomRow,
    SpaceRow,
    State,
    UnitRow,
)
from nora.domain.resource_registry import Conversation, unit_address, workspace_address
from nora.people.app.registry_change import name_refusal

Kind = Literal[
    "add_unit", "add_room", "add_space", "change_resource", "move_resource", "remove_resource",
    "restore_resource",
]
Rejected = Literal[
    "at_host", "stale_revision", "unconfirmed", "already_registered", "no_such_place",
    "no_such_unit", "name_taken", "names_a_network", "no_name", "not_empty", "primary",
    "other_unit", "with_its_server", "loses_denial", "opens_history", "not_a_setting", "waiting",
    "not_removed", "not_possible",
]
#: What one setting is called in a request.
Setting = Literal[
    "name", "purpose", "ambient", "location_disclosure", "tools", "home_room", "proactive",
    "voice", "takes_new_channels",
]
SETTINGS_OF: Mapping[ResourceKind, frozenset[Setting]] = MappingProxyType({
    ResourceKind.UNIT: frozenset({"name"}),
    ResourceKind.SPACE: frozenset({
        "name", "ambient", "location_disclosure", "tools", "takes_new_channels"}),
    ResourceKind.GROUP_ROOM: frozenset({
        "name", "purpose", "ambient", "location_disclosure", "tools", "home_room", "proactive",
        "voice"}),
})
#: Those that need `manage_rooms` on the instance.
INSTANCE_SETTINGS = frozenset({"location_disclosure", "tools"})
_SNOWFLAKE = r"\d{17,20}"
#: The ids of groups. A private chat has another shape where a platform has any for them.
GROUP_IDS: Mapping[str, re.Pattern[str]] = MappingProxyType({
    "discord": re.compile(rf"{_SNOWFLAKE}/{_SNOWFLAKE}", re.ASCII),
    "signal": re.compile(r"[A-Za-z0-9+/]{43}="),
    "telegram": re.compile(r"-\d{5,20}", re.ASCII),
    "whatsapp": re.compile(r"\d[\d-]{4,40}@g\.us", re.ASCII),
    "instagram": re.compile(r"\d{5,30}", re.ASCII),
})
SERVER_IDS: Mapping[str, re.Pattern[str]] = MappingProxyType({
    "discord": re.compile(_SNOWFLAKE, re.ASCII)})


class ChangeRefusedError(Exception):
    """Why the change is not made; `denied` where the caller may not, whatever they send."""

    def __init__(self, reason: Rejected | Literal["not_allowed"], *, revision: str | None = None,
                 effects: Effects | None = None) -> None:
        super().__init__(reason)
        self.reason, self.revision, self.effects = reason, revision, effects

    @property
    def denied(self) -> bool:
        return self.reason == "not_allowed"


@dataclass(frozen=True)
class Effects:
    """What a change does besides, told before it is made."""

    #: People who are new to the unit and come in with it; None where nobody can tell how many.
    new_people: int | None = 0
    #: What anyone at all may do there now, and no longer afterwards.
    anyone_loses: tuple[str, ...] = ()
    #: How many people lose what a member list gave them there.
    listed_people_lose: int = 0
    reminders: int = 0
    #: Whether the unit has no home room afterwards.
    home_room: bool = False
    #: The rooms of the server that go with it.
    rooms: int = 0
    #: Whether what was said there stays with the unit it leaves.
    history_stays: bool = False
    #: Whether others can come in by it whom nobody lets in; None where nobody can tell.
    others_can_join: bool | None = False
    #: What somebody may do there from now on, and what somebody no longer may, by where it lies.
    gained: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()
    #: Names all this for this one request: whoever says yes to it sends it back.
    digest: str = ""

    def of(self, asked: Mapping[str, object]) -> Effects:
        """These effects with their digest, which is another one for another request."""
        raw = json.dumps([asked, asdict(replace(self, digest=""))], sort_keys=True, default=str)
        return replace(self, digest=hashlib.sha256(raw.encode()).hexdigest()[:32])


@dataclass(frozen=True)
class RegistryAsked:
    """One request to change the registry. `subject` and `revision` name what the caller saw;
    `unit`, `platform` and `native_id` say where something is added or moved."""

    id: str
    kind: Kind
    subject: str | None = None
    revision: str | None = None
    unit: str | None = None
    platform: str = ""
    native_id: str = ""
    name: str | None = None
    settings: Mapping[Setting, object] = field(default_factory=dict)
    #: The digest of the effects that were told, once somebody said yes to them.
    confirmed: str | None = None

    def snapshot(self) -> dict[str, object]:
        """The effect asked for, as it is journaled: another one under the same id is refused."""
        asked = asdict(self) | {"settings": dict(self.settings)}
        # Said again with `confirmed` it is the same change, once its effects were told.
        return {key: value for key, value in asked.items() if key not in ("id", "confirmed")}


@dataclass(frozen=True)
class Edited:
    """What the registry becomes, the statements that change with it, and what it does besides."""

    rows: RegistryRows
    place: ResourceAddress
    effects: Effects | None = None
    add: tuple[Statement, ...] = ()
    release: tuple[Statement, ...] = ()


@dataclass(frozen=True)
class Stage:
    """All a change is decided on: the rows with what the servers' listings give, and who asks."""

    rows: RegistryRows
    statements: frozenset[Statement]
    person: str
    now: datetime
    #: Whether the caller may manage rooms on a place, or on what it lies in when it is not there.
    may: Callable[[ResourceAddress], bool]
    #: The addresses of what the caller reaches, by the ids they know them under.
    known: Mapping[str, ResourceAddress]
    #: A label for each discovered room whose channel is called as another room is.
    told_apart: Mapping[str, str]
    tool_servers: Collection[str]
    may_grant: bool = False


def instance_of(rows: RegistryRows) -> ResourceAddress:
    return workspace_address(rows.instance or "")


def with_discovered(
    rows: RegistryRows, described: Iterable[tuple[RegisteredResource, Conversation | None]],
) -> tuple[RegistryRows, dict[str, str]]:
    """The rows with one for each room that a server's listing alone gives, and the labels that
    tell apart those whose names are not their own."""
    known = {room.key for room in rows.rooms}
    spaces = {space.key: space for space in rows.spaces}
    rooms, addresses, labels = set(), set(), {}
    for held, entry in described:
        if (entry is None or not entry.discovered or held.parent is None
                or held.address.kind is not ResourceKind.GROUP_ROOM):
            continue
        if entry.channel_name:
            labels[held.address.key] = entry.label
        space = spaces.get(held.parent.key)
        if held.address.key in known or space is None:
            continue
        rooms.add(RoomRow(held.address.key, space.unit_key, space.platform, space.key,
                          state="retired" if held.retired else "active"))
        addresses.add(AddressRow(
            space.platform, entry.primary_id, "room", room_key=held.address.key, is_main=True,
            name=entry.channel_name or entry.label))
    return replace(rows, rooms=rows.rooms | rooms, addresses=rows.addresses | addresses), labels


def without_untouched(
    wanted: RegistryRows, full: RegistryRows, standing: RegistryRows,
    named: Collection[NamedResource],
) -> RegistryRows:
    """`wanted` without the rooms that `full` has from a listing alone and nobody changed. One that
    a statement, a membership or a nickname names gets a row: those point at a resource."""
    names = {one.key for one in named if one.kind == "room"}
    given = full.rooms - standing.rooms
    takes = {space.key for space in wanted.spaces if space.takes_new_channels}
    left = {room.key for room in given & wanted.rooms if room.space_key in takes} - names
    return replace(
        wanted, rooms=frozenset(room for room in wanted.rooms if room.key not in left),
        addresses=frozenset(row for row in wanted.addresses if row.room_key not in left))


def revision_of(rows: RegistryRows, place: ResourceAddress) -> str:
    """Names what is set on one resource: any change of it is another revision. What its server
    has and what its platform calls it are no part of it."""
    row = row_of(rows, place)
    said = None if row is None else {
        key: value for key, value in asdict(row).items() if key != "waiting"}
    kind = KINDS[place.kind]
    ids = sorted((one.use, one.native_id) for one in rows.addresses
                 if place.key == (one.room_key if kind == "room" else one.space_key))
    tools = sorted((one.tool_server, one.allowed) for one in rows.permits
                   if (one.resource_kind, one.resource_key) == (kind, place.key))
    raw = json.dumps([kind, said, ids, tools], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


KINDS: Mapping[ResourceKind, Literal["instance", "unit", "space", "room"]] = MappingProxyType({
    ResourceKind.WORKSPACE: "instance", ResourceKind.UNIT: "unit", ResourceKind.SPACE: "space",
    ResourceKind.GROUP_ROOM: "room"})


def row_of(rows: RegistryRows, place: ResourceAddress) -> UnitRow | SpaceRow | RoomRow | None:
    held: Mapping[ResourceKind, Collection[UnitRow | SpaceRow | RoomRow]] = {
        ResourceKind.UNIT: rows.units, ResourceKind.SPACE: rows.spaces,
        ResourceKind.GROUP_ROOM: rows.rooms}
    return next((row for row in held.get(place.kind, ()) if row.key == place.key), None)


def is_unit(rows: RegistryRows, place: ResourceAddress) -> bool:
    """Whether it is a unit that something can be put in."""
    row = row_of(rows, place)
    return isinstance(row, UnitRow) and row.state == "active"


def parent_of(rows: RegistryRows, place: ResourceAddress) -> ResourceAddress | None:
    """What a resource lies in, whether or not it is registered."""
    row = row_of(rows, place)
    if isinstance(row, UnitRow):
        return instance_of(rows)
    if isinstance(row, RoomRow) and row.space_key is not None:
        return ResourceAddress(ResourceKind.SPACE, row.space_key)
    return None if row is None else unit_address(row.unit_key)


def rooms_with(rows: RegistryRows, place: ResourceAddress) -> list[RoomRow]:
    """The room itself, or the rooms of the server."""
    return [room for room in rows.rooms if place.key == (
        room.key if place.kind is ResourceKind.GROUP_ROOM else room.space_key)]


def placed(rows: RegistryRows, old: RoomRow | SpaceRow | UnitRow | None,
         new: RoomRow | SpaceRow | UnitRow) -> RegistryRows:
    if isinstance(new, RoomRow):
        return replace(rows, rooms=frozenset({*(rows.rooms - {old}), new}))
    if isinstance(new, SpaceRow):
        return replace(rows, spaces=frozenset({*(rows.spaces - {old}), new}))
    return replace(rows, units=frozenset({*(rows.units - {old}), new}))


def state_of(rows: RegistryRows, row: RoomRow | SpaceRow | UnitRow) -> State:
    """Whether it is there: a room of a server that waits or was taken away is so with it."""
    space = next((one for one in rows.spaces if one.key == row.space_key), None) if isinstance(
        row, RoomRow) else None
    return row.state if row.state != "active" or space is None else space.state


def tree_of(rows: RegistryRows) -> frozenset[tuple[str, str, str]]:
    """What the grant store is told of the registry: what is registered, each with what it lies in,
    and which servers register a new channel by themselves. Without one of these somebody may do
    less, and with one more nobody does."""
    units = {unit.key for unit in rows.units if unit.state == "active"}
    spaces = [space for space in rows.spaces if space.state == "active" and space.unit_key in units]
    return frozenset({
        *(("unit", key, rows.instance or "") for key in units),
        *(("space", space.key, space.unit_key) for space in spaces),
        *(("new channels", space.key, "") for space in spaces if space.takes_new_channels),
        *(("room", room.key, room.space_key or room.unit_key) for room in rows.rooms
          if room.unit_key in units and state_of(rows, room) == "active")})


def free_label(rows: RegistryRows, room: RoomRow) -> RegistryRows:
    """Take the label of `room` from one of its unit that is gone and still holds it."""
    for other in rows.rooms:
        if (other.key != room.key and state_of(rows, other) != "active"
                and room.label is not None
                and (other.unit_key, other.label) == (room.unit_key, room.label)):
            return placed(rows, other, replace(other, label=None))
    return rows


def refuse_names(rows: RegistryRows, before: RegistryRows) -> None:
    reason = name_refusal(rows, before)
    if reason is not None:
        raise ChangeRefusedError(reason)  # type: ignore[arg-type]


def main_id(rows: RegistryRows, room: RoomRow) -> tuple[str, str]:
    return next((one.platform, one.native_id) for one in rows.addresses
                if one.room_key == room.key and one.is_main)
