"""What `resources` tells besides of a group, a server or a room to whoever may manage rooms on it:
how it is set, what of that is its server's, what waits for a sign from inside, and what was taken
away. Of the rest it tells nothing, and nobody else is told that there is any."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from nora.domain.access_contract import Action, ResourceAddress, ResourceKind
from nora.domain.api import Caller
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.registry_rows import RegistryRows, RoomRow, SpaceRow, UnitRow
from nora.domain.resource_registry import PolicyRegistry
from nora.people.app.management_reach import Reach, ReachedResource, address_parts, resource_id
from nora.people.app.registry_stage import (
    instance_of,
    parent_of,
    revision_of,
    row_of,
    with_discovered,
)
from nora.people.app.registry_steps import may_manage_rooms, resources_of
from nora.people.domain.statement_record import StatementRecord

#: Platforms that give a group's member list, or a server's; elsewhere only a word in the room is a
#: sign from inside.
_LISTED = frozenset({"signal", "discord", "whatsapp", "instagram"})
_MANAGES = frozenset({Action.MANAGE_ROOMS})


@dataclass(frozen=True)
class ServerSettings:
    """What the rooms of a server have, unless they have their own."""

    takes_new_channels: bool
    ambient: bool
    location: bool
    tools: tuple[str, ...]


@dataclass(frozen=True)
class WaitsFor:
    since: datetime
    #: Whoever added it, by id and name.
    by: tuple[str, str | None]
    #: Whether its platform's member list can give the sign.
    listed: bool


@dataclass(frozen=True)
class Managed:
    """What is told of one resource besides."""

    revision: str | None = None
    label: str | None = None
    #: Of a room: what somebody wrote that it is for.
    purpose: str | None = None
    server: ServerSettings | None = None
    #: Of a room of a server: which of its settings are its own.
    own: tuple[str, ...] | None = None
    waiting: WaitsFor | None = None
    removed: bool = False
    #: Of a group: whether words said in a room put it there.
    words_inside: bool = False
    tool_servers: tuple[tuple[str, str], ...] | None = None


@dataclass(frozen=True)
class RegistryReads:
    """Reads the rows for whoever may change them; without a record the host's file holds them and
    there is nothing to tell."""

    topology: TopologySource
    bindings: BindingStore
    statements: StatementRecord
    #: Every tool server there is, by its id, with what it is called.
    tool_servers: Mapping[str, str]
    #: Whether whoever says in a room that she is part of it is heard (`registry_inside.py`).
    words_inside: bool = False

    async def told(
        self, caller: Caller, reach: Reach,
    ) -> tuple[tuple[ReachedResource, ...], Mapping[str, Managed]]:
        """What is in the caller's sight that nobody else asks for, for it is not registered, and
        what is told of each resource they may manage rooms on, by its id."""
        registry = await self.topology.registry()
        record = self.topology.record
        if (record is None or caller.person_id is None
                or not isinstance(registry, PolicyRegistry)):
            return (), {}
        rows, _ = with_discovered(await record.read(), registry.described())
        statements = frozenset(await self.statements.all_statements())
        may = may_manage_rooms(rows, reach, registry, caller.person_id, statements)
        ids = {item.id for item in reach.resources}
        shown = {item.id: item.address for item in reach.resources}
        beside = []
        for rid, place in resources_of(rows).items():
            row = row_of(rows, place)
            if row is None or rid in ids or row.state not in ("waiting", "removed") or (
                    not may(place)):
                continue
            beside.append(_unregistered(rows, place, row, shown))
            shown[rid] = place
        told = {rid: await self._managed(rows, place)
                for rid, place in shown.items() if may(place)}
        # A resource lies in what is told of itself, or it starts a tree of its own.
        return tuple(replace(item, parent=item.parent if item.parent in shown else None)
                     for item in beside), told

    async def _managed(self, rows: RegistryRows, place: ResourceAddress) -> Managed:
        if place == instance_of(rows):
            return Managed(tool_servers=tuple(sorted(self.tool_servers.items())))
        row = row_of(rows, place)
        if row is None:
            return Managed()
        label = row.name if isinstance(row, UnitRow) else row.label
        told = Managed(revision_of(rows, place), label, removed=row.state == "removed")
        if isinstance(row, UnitRow):
            return replace(told, words_inside=self.words_inside and row.state == "active")
        if row.waiting is not None:
            person = await self.bindings.person(row.waiting.by)
            told = replace(told, waiting=WaitsFor(
                row.waiting.since,
                (row.waiting.by, None if person is None else person.display_name or None),
                row.platform in _LISTED))
        permits = [one for one in rows.permits if one.resource_key == row.key
                   and one.resource_kind == ("space" if isinstance(row, SpaceRow) else "room")]
        if isinstance(row, SpaceRow):
            return replace(told, server=ServerSettings(
                row.takes_new_channels, row.ambient, row.location,
                tuple(sorted(one.tool_server for one in permits if one.allowed))))
        told = replace(told, purpose=row.note)
        if row.space_key is None:
            return told
        return replace(told, own=tuple(name for name, has in (
            ("ambient", row.ambient is not None), ("location_disclosure", row.location is not None),
            ("tools", bool(permits))) if has))


def _unregistered(
    rows: RegistryRows, place: ResourceAddress, row: UnitRow | SpaceRow | RoomRow,
    shown: Mapping[str, ResourceAddress],
) -> ReachedResource:
    """Something that waits or was taken away, as `resources` shows what is registered."""
    names = {one.room_key: one.name for one in rows.addresses if one.is_main}
    parent = parent_of(rows, place)
    kind = {ResourceKind.UNIT: "unit", ResourceKind.SPACE: "space"}.get(place.kind, "room")
    return ReachedResource(
        id=resource_id(place), kind=kind,
        name=row.name or row.key if isinstance(row, UnitRow) else row.label or names.get(row.key),
        parent=None if parent is None else resource_id(parent), actions=_MANAGES,
        platform=None if isinstance(row, UnitRow) else address_parts(place)[0],
        discovered=False, retired=row.state == "removed", listed=True, settings=None,
        address=place, primary=False if isinstance(row, UnitRow) else None)
