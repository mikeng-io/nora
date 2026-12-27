"""The `management` operations that change groups, servers and rooms, and the sign from inside that
a room or a server added from outside waits for (`docs/design/identity/resources.md`).

What is asked is decided and stored under the lock every change of access takes, on the rows as they
stand, and is `complete` once the grant store has the tree that came out."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID, uuid4

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
)
from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome, Read, ReadOutcome
from nora.domain.authentication import RoomAuthentication
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    Verdict,
)
from nora.domain.registry_rows import (
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    RegistryTransaction,
    RoomRow,
)
from nora.domain.resource_registry import PolicyRegistry, room_address, unit_address
from nora.people.app.authentication import AccountSessions, list_own_sessions
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import Reach, read_reach, resource_id
from nora.people.app.registry_change import store_change
from nora.people.app.registry_edits import decide
from nora.people.app.registry_moves import let_in
from nora.people.app.registry_stage import (
    ChangeRefusedError,
    Edited,
    Effects,
    RegistryAsked,
    Stage,
    instance_of,
    parent_of,
    revision_of,
    rooms_with,
    row_of,
    with_discovered,
    without_untouched,
)
from nora.people.app.session_operations import (
    REASONS,
    ManagementOperation,
    ManagementRejection,
    answer,
    journal_id,
    operation_read,
)
from nora.people.domain.member_lists import ListKey, MemberListReads, list_key
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.registry_operations")

#: What these operations are called in the journal: the kind a request has, and the two that a sign
#: from inside is recorded as.
REGISTRY_KINDS = frozenset({
    "add_unit", "add_room", "add_space", "change_resource", "move_resource", "remove_resource",
    "restore_resource"})
_SAID_INSIDE, _SEEN_INSIDE = "register_room", "room_seen_inside"
_PUBLISH = "publish"
_STORED = frozenset({OperationOutcome.COMPLETE, OperationOutcome.INCOMPLETE})


async def _as_it_is() -> None:
    """For a process that reads the registry anew at every question."""


@dataclass(frozen=True)
class InsideAnswer:
    """What became of it, for whoever answers in the room."""

    outcome: OperationOutcome
    reason: str | None = None
    effects: Effects | None = None


@dataclass(frozen=True)
class SaidInside:
    """Somebody said in a room that Nora is part of it, naming the unit where it is not known yet.
    `closed`: only its members can write there, as in a group chat that no link opens."""

    platform: str
    native_id: str
    name: str | None
    unit: str | None = None
    closed: bool = False
    confirmed: bool = False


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


def _unavailable(asked: RegistryAsked) -> ManagementOperation:
    return _ended(asked, OperationOutcome.UNAVAILABLE)


def _ended(
    asked: RegistryAsked, outcome: OperationOutcome, reason: ManagementRejection | None = None,
    *, revision: str | None = None, effects: Effects | None = None,
) -> ManagementOperation:
    return ManagementOperation(UUID(asked.id), asked.kind, asked.subject, outcome, reason,
                               revision=revision, effects=effects)


def _from_record(record: OperationRecord, operation_id: UUID) -> ManagementOperation:
    """The record as its actor reads it: one that is not in force yet is finished by Nora."""
    closed = record.state is OperationJournalState.COMPLETE
    return ManagementOperation(
        operation_id, record.kind, record.snapshot.get("resource"),
        OperationOutcome(record.outcome) if closed else OperationOutcome.INCOMPLETE,
        REASONS.get(record.detail), recorded_at=record.recorded_at)


def _now_utc() -> datetime:
    return datetime.now(UTC)


class RegistryOperations:
    """Changes the registry for whoever may, and reads their record of it back. Without `record` the
    host's file holds the rooms: everything is refused with that word and nothing is written."""

    def __init__(
        self, *, services: ManagedServices, sessions: SessionAuthority,
        record: RegistryRecord | None, member_lists: MemberListReads | None = None,
        tool_servers: Mapping[str, str] | None = None,
        reread: Callable[[], Awaitable[None]] = _as_it_is,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._services, self._sessions, self._record = services, sessions, record
        self._bindings, self._authority = services.bindings, services.authority
        self._lists, self._tools = member_lists, dict(tool_servers or {})
        self._reread, self._clock = reread, clock

    # --- what a signed-in person asks for ---------------------------------

    async def refused_first(
        self, caller: Caller, asked: RegistryAsked,
    ) -> OperationAnswer[ManagementOperation] | None:
        """What no fresh proof would help: the host's file holds the rooms, or the caller has no
        passkey and no second factor. Nothing is recorded."""
        if self._record is None:
            done = _ended(asked, OperationOutcome.REJECTED, "at_host")
        elif caller.person_id is not None and await self._strong(caller.person_id) is False:
            done = _ended(asked, OperationOutcome.DENIED, "no_second_factor")
        else:
            return None
        return answer(done.outcome, done, self._clock())

    async def submit(
        self, caller: Caller, asked: RegistryAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """Carry `asked` out as the caller, or answer what became of it when sent before."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        refused = await self.refused_first(caller, asked)
        if refused is not None or self._record is None:
            return refused or answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        key = journal_id(caller.person_id, UUID(asked.id))
        try:
            listed, _ = await list_own_sessions(
                caller, bindings=self._bindings, sessions=self._sessions)
            signed_in = (listed.status is OutcomeStatus.COMPLETE
                         and await self._strong(caller.person_id) is True)
            async with self._record.changing() as held:
                before = await self._bindings.operation(key)
                if before is not None:
                    done = self._replayed(before, asked)
                elif not signed_in or not await self._authority.statements_settled():
                    done = _unavailable(asked)
                else:
                    done = await self._carry_out(held, caller, caller.person_id, asked, key)
            if before is None and done.outcome in _STORED:
                done = await self._followed(done, key)
        except RegistryRefusedError as exc:
            log.error("a change of the registry was refused by its rules: %s", exc)
            done = _ended(asked, OperationOutcome.REJECTED, "not_possible")
        except Exception as exc:  # noqa: BLE001 — the journal says whether anything was begun
            log.error("registry change not finished: error=%s", type(exc).__name__)
            done = await self._after_failure(asked, key)
        return answer(done.outcome, done, observed_at)

    async def get(self, caller: Caller, *, operation_id: str) -> Read[ManagementOperation]:
        """Read back one of the caller's own changes of the registry."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        try:
            parsed = UUID(operation_id)
        except ValueError:
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        try:
            record = await self._bindings.operation(journal_id(caller.person_id, parsed))
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("registry change record not read: error=%s", type(exc).__name__)
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        if record is None or record.kind not in REGISTRY_KINDS:
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        return operation_read(ReadOutcome.OK, _from_record(record, parsed), observed_at)

    async def _strong(self, person: str) -> bool | None:
        """Whether `person` has a passkey or a second factor; None when that is unknown."""
        outcome, strong = await self._sessions.strong_proofs(external_id=person)
        if outcome.status is OutcomeStatus.DENIED:
            return False
        return None if strong is None else bool(strong.kinds)

    def _replayed(self, record: OperationRecord, asked: RegistryAsked) -> ManagementOperation:
        same = record.kind == asked.kind and record.snapshot.get("asked") == asked.snapshot()
        return (_from_record(record, UUID(asked.id)) if same
                else _ended(asked, OperationOutcome.REJECTED, "operation_conflict"))

    async def _after_failure(self, asked: RegistryAsked, key: str) -> ManagementOperation:
        try:
            record = await self._bindings.operation(key)
        except Exception:  # noqa: BLE001 — whether it was begun is unknown
            return _ended(asked, OperationOutcome.UNCERTAIN)
        return _unavailable(asked) if record is None else self._replayed(record, asked)

    async def _carry_out(
        self, held: RegistryTransaction, caller: Caller, person: str, asked: RegistryAsked,
        key: str,
    ) -> ManagementOperation:
        """Decide and store under the lock that `held` keeps. Incomplete: it is not in force yet."""
        _, reach = await read_reach(
            caller, topology=self._services.topology, authority=self._authority)
        registry = await self._services.topology.registry()
        if reach is None or not isinstance(registry, PolicyRegistry):
            return _unavailable(asked)
        stage = await self._stage(held.standing, reach, registry, person)
        try:
            done = decide(stage, asked)
            effects = await self._told(held, stage, done)
            if effects not in (None, Effects()) and not asked.confirmed:
                raise ChangeRefusedError("unconfirmed", effects=effects)
        except ChangeRefusedError as refused:
            return await self._refuse(person, asked, key, refused)
        await self._store(held, stage, done, asked.kind, key, person, {"asked": asked.snapshot()})
        return ManagementOperation(
            UUID(asked.id), asked.kind, resource_id(done.place),
            OperationOutcome.INCOMPLETE if done.tree else OperationOutcome.COMPLETE,
            effects=effects, revision=revision_of(done.rows, done.place))

    async def _followed(self, done: ManagementOperation, key: str) -> ManagementOperation:
        """What was stored, read by this process and in force; it is stored whatever comes now."""
        if done.outcome is OperationOutcome.INCOMPLETE:
            done = replace(done, outcome=await self._in_force(key))
        else:
            try:
                await self._reread()
            except Exception as exc:  # noqa: BLE001 — the next look reads it
                log.warning("a changed registry was not read anew: %s", type(exc).__name__)
        record = await self._bindings.operation(key)
        return replace(done, recorded_at=None if record is None else record.recorded_at)

    async def _stage(
        self, standing: RegistryRows, reach: Reach, registry: PolicyRegistry, person: str,
    ) -> Stage:
        rows, told_apart = with_discovered(standing, registry.described())
        statements = frozenset(await self._services.statements.all_statements())
        top = next((item.actions for item in reach.resources
                    if item.address == instance_of(rows)), frozenset())
        return Stage(
            rows, statements, person, self._clock(),
            may_manage_rooms(rows, reach, registry, person, statements), resources_of(rows),
            told_apart, frozenset(self._tools), may_grant=Action.MANAGE_GRANTS in top)

    async def _store(
        self, held: RegistryTransaction, stage: Stage, done: Edited, kind: str, key: str,
        actor: str, snapshot: Mapping[str, object],
    ) -> None:
        """The rows, the statements that go with them and the operation, all or none."""
        wanted = without_untouched(done.rows, stage.rows, held.standing)
        operation = OperationRecord(
            key, kind, (OperationJournalState.PENDING if done.tree
                        else OperationJournalState.COMPLETE),
            MappingProxyType({_PUBLISH: "pending"} if done.tree else {}),
            outcome="" if done.tree else OperationOutcome.COMPLETE.value,
            snapshot=MappingProxyType({
                **snapshot, "resource": resource_id(done.place),
                "place": [done.place.kind.value, done.place.key]}), actor=actor)
        if not await store_change(held, wanted, operation):
            await self._bindings.record_operation(operation)  # it was so already
            return
        await held.write_statements(add=done.add, release=done.release, operation_id=key)
        if done.tree:
            await held.block_everyone(key)
        await held.announce([done.place])

    async def _refuse(
        self, person: str, asked: RegistryAsked, key: str, refused: ChangeRefusedError,
    ) -> ManagementOperation:
        """End it with nothing applied. The id is spent, but not by a question that is open yet."""
        outcome = OperationOutcome.DENIED if refused.denied else OperationOutcome.REJECTED
        done = _ended(asked, outcome, refused.reason, revision=refused.revision,
                      effects=refused.effects)
        if refused.reason == "unconfirmed":
            return done
        written = await self._bindings.record_operation(OperationRecord(
            key, asked.kind, OperationJournalState.COMPLETE, MappingProxyType({}),
            outcome=outcome.value, detail=refused.reason, actor=person,
            snapshot=MappingProxyType({"asked": asked.snapshot(), "resource": asked.subject})))
        record = await self._bindings.operation(key)
        if written.status is not OutcomeStatus.COMPLETE or record is None:
            return _unavailable(asked)
        return replace(done, recorded_at=record.recorded_at)

    async def _told(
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
            new_people=(await self._new_people(done.rows, done.place)
                        if effects.new_people is None else effects.new_people))

    async def _new_people(self, rows: RegistryRows, place: ResourceAddress) -> int | None:
        """How many on its member list are on no other of its unit; None where a list is missing."""
        row = row_of(rows, place)
        if self._lists is None or row is None or place.kind is ResourceKind.UNIT:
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
            elif room.unit_key == unit_key and room.state == "active":
                others |= keys
        others -= own
        found = await self._lists.newest(own | others)
        if (own | others) - found.keys():
            return None
        known = {person for key in others for person in found[key].people}
        strangers = {form for key in others for forms in found[key].strangers for form in forms}
        return len({person for key in own for person in found[key].people} - known) + sum(
            not (forms & strangers) for key in own for forms in found[key].strangers)

    # --- in force ---------------------------------------------------------

    async def _in_force(self, key: str) -> OperationOutcome:
        """Read anew, publish and close; what this process cannot publish waits for `settle`."""
        try:
            await self._reread()
            record = await self._bindings.operation(key)
            if self._record is None or record is None or not await self._reads_it(record):
                return OperationOutcome.INCOMPLETE
            published = await self._authority.publish()
            if published.status is not OutcomeStatus.COMPLETE:
                return OperationOutcome.INCOMPLETE
            closed = await self._bindings.update_operation(replace(
                record, state=OperationJournalState.COMPLETE,
                steps=MappingProxyType({_PUBLISH: "done"}),
                outcome=OperationOutcome.COMPLETE.value))
        except Exception as exc:  # noqa: BLE001 — stored, so it is owed and never lost
            log.error("registry change not in force yet: error=%s", type(exc).__name__)
            return OperationOutcome.INCOMPLETE
        return (OperationOutcome.COMPLETE if closed.status is OutcomeStatus.COMPLETE
                else OperationOutcome.INCOMPLETE)

    async def _reads_it(self, record: OperationRecord) -> bool:
        """Whether this process has the changed place where the rows have it."""
        assert self._record is not None  # noqa: S101 - asked by the one caller
        kind, key = record.snapshot["place"]
        place, rows = ResourceAddress(ResourceKind(kind), key), await self._record.read()
        row = row_of(rows, place)
        held = (await self._services.topology.registry()).lookup(place)
        live = held is not None and not held.retired
        if row is None or row.state != "active":
            return not live
        return live and held is not None and held.parent == parent_of(rows, place)

    async def settle(self) -> None:
        """Bring in force what another process stored and could not publish."""
        for record in await self._bindings.incomplete_operations():
            if record.kind in REGISTRY_KINDS | {_SAID_INSIDE, _SEEN_INSIDE}:
                await self._in_force(record.operation_id)

    # --- the sign from inside ---------------------------------------------

    async def said_inside(
        self, authentication: RoomAuthentication, said: SaidInside,
    ) -> InsideAnswer:
        """Somebody who manages rooms says in a room that she is part of it: one that waits is
        registered, and so is one nobody added yet, in the unit they name. Whoever is new to the
        unit is told of first (`docs/design/identity/administration.md`, Registering a room)."""
        if self._record is None:
            return InsideAnswer(OperationOutcome.REJECTED, "at_host")
        key = f"registry-said:{authentication.message_key}"
        try:
            async with self._record.changing() as held:
                before = await self._bindings.operation(key)
                done = (await self._said(held, authentication, said, key) if before is None
                        else InsideAnswer(OperationOutcome.COMPLETE if before.outcome
                                          else OperationOutcome.INCOMPLETE))
            return (done if done.outcome is not OperationOutcome.INCOMPLETE
                    else replace(done, outcome=await self._in_force(key)))
        except Exception as exc:  # noqa: BLE001 — nobody is let in by a failure
            log.error("a room was not registered from inside: error=%s", type(exc).__name__)
            return InsideAnswer(OperationOutcome.UNAVAILABLE)

    async def _said(
        self, held: RegistryTransaction, authentication: RoomAuthentication, said: SaidInside,
        key: str,
    ) -> InsideAnswer:
        verified = await AccountSessions(self._bindings, self._services.registry).check(
            authentication)
        if verified.principal is None:
            return (InsideAnswer(OperationOutcome.UNAVAILABLE)
                    if verified.verdict is Verdict.UNAVAILABLE
                    else InsideAnswer(OperationOutcome.DENIED, "not_allowed"))
        person = verified.principal.binding.person_id
        _, reach = await read_reach(
            Caller(CallerKind.PERSON, person), topology=self._services.topology,
            authority=self._authority)
        registry = await self._services.topology.registry()
        if (reach is None or not isinstance(registry, PolicyRegistry)
                or not await self._authority.statements_settled()):
            return InsideAnswer(OperationOutcome.UNAVAILABLE)
        stage = await self._stage(held.standing, reach, registry, person)
        try:
            done = await self._let_in(stage, reach, said)
        except ChangeRefusedError as refused:
            return InsideAnswer(
                OperationOutcome.DENIED if refused.denied else OperationOutcome.REJECTED,
                refused.reason, refused.effects)
        await self._store(held, stage, done, _SAID_INSIDE, key, person, {})
        return InsideAnswer(OperationOutcome.INCOMPLETE, effects=done.effects)

    async def _let_in(self, stage: Stage, reach: Reach, said: SaidInside) -> Edited:
        place = room_address(said.platform, said.native_id)
        row = row_of(stage.rows, place)
        done = Edited(stage.rows, place)
        if row is None or row.state != "waiting":
            done = decide(stage, RegistryAsked(
                str(UUID(int=0)), "add_room", unit=said.unit, platform=said.platform,
                native_id=said.native_id))
            row = row_of(done.rows, place)
        if not isinstance(row, RoomRow) or not stage.may(
                place if row_of(stage.rows, place) else unit_address(row.unit_key)):
            raise ChangeRefusedError("not_allowed")
        rows = done.rows if row.state == "active" else let_in(done.rows, place, name=said.name)
        news = Effects(new_people=await self._new_people(rows, place))
        if news != Effects() and not said.confirmed:
            raise ChangeRefusedError("unconfirmed", effects=news)
        # Only its members can write in a group chat, so anyone there may be answered. A channel of
        # a server and an open group are written in by strangers, and get no such statement.
        grants = any(Action.MANAGE_GRANTS in item.actions for item in reach.resources
                     if item.address == unit_address(row.unit_key))
        speak = (Statement(ANYONE, Action.SPEAK, place, Effect.ALLOW),)
        return replace(done, rows=rows, effects=news, tree=True,
                       add=speak if said.closed and row.space_key is None and grants else ())

    async def seen_inside(self) -> int:
        """Register what waits where its platform's member list shows an account of whoever added
        it. How many there were."""
        if self._record is None or self._lists is None:
            return 0
        seen = 0
        for place, by, wanted in _waiting(await self._record.read()):
            found = (await self._lists.newest({wanted})).get(wanted)
            person = await self._bindings.canonical_person(by)
            if found is None or person is None or person not in found.people:
                continue
            key = f"registry-seen:{uuid4()}"
            async with self._record.changing() as held:
                rows = held.standing
                if (place, by, wanted) not in _waiting(rows):
                    continue  # taken away, or registered, meanwhile
                stage = Stage(rows, frozenset(), by, self._clock(), lambda _: False, {}, {}, ())
                await self._store(held, stage, Edited(
                    let_in(rows, place, name=None), place, tree=True), _SEEN_INSIDE, key, by, {})
            await self._in_force(key)
            seen += 1
        return seen


def _waiting(rows: RegistryRows) -> list[tuple[ResourceAddress, str, ListKey]]:
    """Each room and server that waits, who added it, and the member list that could show them."""
    found = [(ResourceAddress(ResourceKind.SPACE, space.key), space.waiting.by,
              (space.platform, space.native_id))
             for space in rows.spaces if space.waiting is not None]
    ids = {row.room_key: (row.platform, row.native_id) for row in rows.addresses if row.is_main}
    found += [(ResourceAddress(ResourceKind.GROUP_ROOM, room.key), room.waiting.by,
               list_key(*ids[room.key]))
              for room in rows.rooms if room.waiting is not None]
    return sorted(found, key=lambda one: one[0].key)
