"""How a change of groups, servers and rooms is decided and brought in force: read, stored and
published in one order, whoever asked for it (`docs/design/identity/access.md`, Two records)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
)
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.registry_rows import RegistryRecord, RegistryRows, RegistryTransaction
from nora.domain.resource_registry import PolicyRegistry, unit_address
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.managed_ops import ONLY_PUBLISH
from nora.people.app.management_reach import Reach, read_reach, resource_id
from nora.people.app.registry_change import store_change
from nora.people.app.registry_stage import (
    ChangeRefusedError,
    Edited,
    Effects,
    Stage,
    instance_of,
    parent_of,
    rooms_with,
    row_of,
    state_of,
    tree_of,
    with_discovered,
    without_untouched,
)
from nora.people.domain.member_lists import ListKey, MemberListReads, list_key
from nora.people.domain.statement_record import StatementRecord


def resources_of(rows: RegistryRows) -> dict[str, ResourceAddress]:
    """Every group, server and room there is a row of, by the id people know it under."""
    places = [unit_address(unit.key) for unit in rows.units]
    places += [ResourceAddress(ResourceKind.SPACE, space.key) for space in rows.spaces]
    places += [ResourceAddress(ResourceKind.GROUP_ROOM, room.key) for room in rows.rooms]
    return {resource_id(place): place for place in places}


def may_manage_rooms(
    rows: RegistryRows, reach: Reach, registry: PolicyRegistry, person: str,
    statements: frozenset[Statement],
) -> Callable[[ResourceAddress], bool]:
    """Whether `person` may manage rooms on a place. One that is not registered, for it waits or was
    taken away, is asked of what it lies in; a denial that stands on it counts still."""
    held = {item.address: item.actions for item in reach.resources if not item.retired}

    def may(place: ResourceAddress) -> bool:
        asked: ResourceAddress | None = place
        while asked is not None:
            live = registry.lookup(asked)
            if live is not None and not live.retired:
                return Action.MANAGE_ROOMS in held.get(asked, frozenset())
            if any((one.subject, one.action, one.effect, one.resource) == (
                    Identity(person), Action.MANAGE_ROOMS, Effect.DENY, asked)
                   for one in statements):
                return False
            asked = parent_of(rows, asked)
        return False
    return may


def agreed(
    effects: Effects | None, asked: Mapping[str, object], confirmed: str | None,
) -> Effects | None:
    """The effects with their digest. Refused until whoever asks said yes to just these."""
    if effects in (None, Effects()):
        return effects
    told = effects.of(asked)
    if confirmed != told.digest:
        raise ChangeRefusedError("unconfirmed", effects=told)
    return told


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class RegistryChanges:
    """What every change of the registry goes through. Without a `record` the host's file holds the
    rooms, and there is nothing to change."""

    bindings: BindingStore
    statements: StatementRecord
    topology: TopologySource
    authority: AuthorityService
    member_lists: MemberListReads | None = None
    #: Every tool server there is, by its id, with what it is called.
    tool_servers: Mapping[str, str] = MappingProxyType({})
    clock: Callable[[], datetime] = _now_utc

    @property
    def record(self) -> RegistryRecord | None:
        return self.topology.record

    async def stage(
        self, held: RegistryTransaction, person: str,
    ) -> tuple[Stage, Reach] | None:
        """What `person` decides on, as it stands under the lock that `held` keeps. None: a part of
        it cannot be told, so nothing is begun."""
        await self.topology.refresh()
        if not await self.authority.statements_settled():
            return None
        _, reach = await read_reach(
            Caller(CallerKind.PERSON, person), topology=self.topology, authority=self.authority)
        registry = await self.topology.registry()
        if reach is None or not isinstance(registry, PolicyRegistry):
            return None
        rows, told_apart = with_discovered(held.standing, registry.described())
        statements = frozenset(await self.statements.all_statements())
        top = next((item.actions for item in reach.resources
                    if item.address == instance_of(rows)), frozenset())
        return Stage(
            rows, statements, person, self.clock(),
            may_manage_rooms(rows, reach, registry, person, statements), resources_of(rows),
            told_apart, frozenset(self.tool_servers), may_grant=Action.MANAGE_GRANTS in top), reach

    async def store(
        self, held: RegistryTransaction, stage: Stage, done: Edited, kind: str, key: str,
        actor: str, snapshot: Mapping[str, object],
    ) -> OperationOutcome:
        """The rows, the statements that go with them and the operation, all or none. Complete, or
        incomplete while what is published is another tree."""
        before, after = tree_of(stage.rows), tree_of(done.rows)
        wanted = without_untouched(done.rows, stage.rows, held.standing, held.named)
        operation = OperationRecord(
            key, kind, (OperationJournalState.COMPLETE if before == after
                        else OperationJournalState.PENDING),
            MappingProxyType({}) if before == after else ONLY_PUBLISH,
            outcome=OperationOutcome.COMPLETE.value if before == after else "",
            snapshot=MappingProxyType({**snapshot, "resource": resource_id(done.place)}),
            actor=actor)
        if not await store_change(held, wanted, operation, before=stage.rows):
            await self.bindings.record_operation(operation)  # it was so already
            return OperationOutcome.COMPLETE
        await held.write_statements(add=done.add, release=done.release, operation_id=key)
        if before - after:
            # Somebody may do less by this tree than by the one that is published. What is only
            # added needs no block: until it is published it is denied.
            await held.block_everyone(key)
        await held.announce([done.place])
        return OperationOutcome.COMPLETE if before == after else OperationOutcome.INCOMPLETE

    async def in_force(self, key: str) -> OperationRecord | None:
        """Publish what is on record, and how the operation stands then. One that stays open is
        closed by whoever publishes next: the running Nora does at her next pass."""
        await self.authority.publish()
        return await self.bindings.operation(key)

    async def told(
        self, held: RegistryTransaction, stage: Stage, done: Edited,
    ) -> Effects | None:
        """What the change does besides, with what only the record can count."""
        effects = done.effects
        if effects is None:
            return None
        rooms = [room for room in ([] if done.place.kind is ResourceKind.UNIT
                                   else rooms_with(stage.rows, done.place))
                 if room.state == "active"]
        places = {(row.platform, row.native_id) for row in stage.rows.addresses
                  if row.room_key in {room.key for room in rooms}}
        return replace(
            effects, reminders=await held.reminders_in(places),
            new_people=(await self.new_people(done.rows, done.place)
                        if effects.new_people is None else effects.new_people))

    async def new_people(self, rows: RegistryRows, place: ResourceAddress) -> int | None:
        """How many on its member list are on no other of its unit; None where a list is missing."""
        row = row_of(rows, place)
        if self.member_lists is None or row is None or place.kind is ResourceKind.UNIT:
            return None
        own, others = set[ListKey](), set[ListKey]()
        unit_key = getattr(row, "unit_key", None)
        if place.kind is ResourceKind.SPACE:
            own = {(space.platform, space.native_id) for space in rows.spaces
                   if space.key == place.key}
        for room in rows.rooms:
            keys = {list_key(one.platform, one.native_id) for one in rows.addresses
                    if one.room_key == room.key and one.is_main}
            if room.key == place.key:
                own |= keys
            elif room.unit_key == unit_key and state_of(rows, room) == "active" and not (
                    place.kind is ResourceKind.SPACE and room.space_key == place.key):
                others |= keys
        found = await self.member_lists.newest(own | others)
        if (own | others) - found.keys():
            return None
        known = {person for key in others for person in found[key].people}
        strangers = {form for key in others for forms in found[key].strangers for form in forms}
        return len({person for key in own for person in found[key].people} - known) + sum(
            not (forms & strangers) for key in own for forms in found[key].strangers)
