"""The sign from inside that a room or a server added from outside waits for: somebody who manages
rooms says so there, or its member list shows whoever added it (`docs/design/identity/resources.md`,
Added and discovered)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    ResourceAddress,
    ResourceKind,
    Statement,
)
from nora.domain.api import OperationOutcome
from nora.domain.authentication import RoomAuthentication
from nora.domain.managed import OperationJournalState, OperationRecord, Verdict
from nora.domain.managed_ports import IdentityRegistry
from nora.domain.registry_rows import (
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    RegistryTransaction,
    RoomRow,
)
from nora.domain.resource_registry import room_address, unit_address
from nora.people.app.authentication import AccountSessions
from nora.people.app.management_reach import Reach
from nora.people.app.registry_edits import decide
from nora.people.app.registry_moves import let_in
from nora.people.app.registry_stage import (
    ChangeRefusedError,
    Edited,
    Effects,
    RegistryAsked,
    Stage,
    instance_of,
    is_unit,
    parent_of,
    row_of,
)
from nora.people.app.registry_steps import RegistryChanges, agreed
from nora.people.domain.member_lists import ListKey, list_key

log = logging.getLogger("nora.people.registry_inside")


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
    #: The digest of the effects that were told, once they said yes to them.
    confirmed: str | None = None


class SignsFromInside:
    """Registers what waits, once there is a sign. Without a record nothing waits."""

    def __init__(self, changes: RegistryChanges, identities: IdentityRegistry) -> None:
        self._changes, self._identities = changes, identities

    async def said_inside(
        self, authentication: RoomAuthentication, said: SaidInside,
    ) -> InsideAnswer:
        """Somebody who manages rooms says in a room that she is part of it: one that waits is
        registered, and so is one nobody added yet, in the unit they name. Whoever is new to the
        unit is told of first (`docs/design/identity/administration.md`, Registering a room)."""
        record, bindings = self._changes.record, self._changes.bindings
        if record is None:
            return InsideAnswer(OperationOutcome.REJECTED, "at_host")
        key = f"registry-said:{authentication.message_key}"
        try:
            async with record.changing() as held:
                before = await bindings.operation(key)
                done = (await self._said(held, authentication, said, key) if before is None
                        else InsideAnswer(_state(before)))
            if done.outcome is not OperationOutcome.INCOMPLETE:
                return done
            return replace(done, outcome=_state(await self._changes.in_force(key)))
        except Exception as exc:  # noqa: BLE001 — nobody is let in by a failure
            log.error("a room was not registered from inside: error=%s", type(exc).__name__)
            return InsideAnswer(OperationOutcome.UNAVAILABLE)

    async def _said(
        self, held: RegistryTransaction, authentication: RoomAuthentication, said: SaidInside,
        key: str,
    ) -> InsideAnswer:
        verified = await AccountSessions(self._changes.bindings, self._identities).check(
            authentication)
        if verified.principal is None:
            return (InsideAnswer(OperationOutcome.UNAVAILABLE)
                    if verified.verdict is Verdict.UNAVAILABLE
                    else InsideAnswer(OperationOutcome.DENIED, "not_allowed"))
        person = verified.principal.binding.person_id
        read = await self._changes.stage(held, person)
        if read is None:
            return InsideAnswer(OperationOutcome.UNAVAILABLE)
        stage, reach = read
        try:
            done = await self._let_in(stage, reach, said)
        except ChangeRefusedError as refused:
            return InsideAnswer(
                OperationOutcome.DENIED if refused.denied else OperationOutcome.REJECTED,
                refused.reason, refused.effects)
        return InsideAnswer(await self._changes.store(
            held, stage, done, "register_room", key, person, {}), effects=done.effects)

    async def _let_in(self, stage: Stage, reach: Reach, said: SaidInside) -> Edited:
        place = room_address(said.platform, said.native_id)
        row = row_of(stage.rows, place)
        done = Edited(stage.rows, place)
        if row is not None and row.state == "waiting":
            named = stage.known.get(said.unit or "")
            known = named is not None and is_unit(stage.rows, named) and stage.may(named)
            # Out of their reach, it is answered as an id is that nobody added or that is taken.
            if not known and (said.unit is not None or not stage.may(place)):
                raise ChangeRefusedError("no_such_unit")
            if not stage.may(place):
                raise ChangeRefusedError("no_such_place")
            if known and named != parent_of(stage.rows, place):
                raise ChangeRefusedError("other_unit")  # it waits for another one than they mean
        if row is None or row.state != "waiting":
            done = decide(stage, RegistryAsked(
                str(UUID(int=0)), "add_room", unit=said.unit, platform=said.platform,
                native_id=said.native_id))
            row = row_of(done.rows, place)
        if not isinstance(row, RoomRow) or not stage.may(
                place if row_of(stage.rows, place) else unit_address(row.unit_key)):
            raise ChangeRefusedError("not_allowed")
        rows = done.rows if row.state == "active" else let_in(done.rows, place, name=said.name)
        news = agreed(replace(
            done.effects or Effects(), others_can_join=not said.closed,
            new_people=await self._changes.new_people(rows, place)),
            {"platform": said.platform, "native_id": said.native_id, "unit": row.unit_key},
            said.confirmed)
        # Only its members can write in a group chat, so anyone there may be answered. A channel of
        # a server and an open group are written in by strangers, and get no such statement.
        grants = any(Action.MANAGE_GRANTS in item.actions for item in reach.resources
                     if item.address == unit_address(row.unit_key))
        speak = (Statement(ANYONE, Action.SPEAK, place, Effect.ALLOW),)
        return replace(done, rows=rows, effects=news,
                       add=speak if said.closed and row.space_key is None and grants else ())

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Register what waits where its platform's member list shows an account of whoever added
        it, as long as they may manage rooms there."""
        record = self._changes.record
        if record is None or self._changes.member_lists is None:
            return ()
        finished = []
        for place, by, wanted in _waiting(await record.read()):
            try:
                done = await self._seen(record, place, by, wanted)
            except RegistryRefusedError as exc:
                log.error("what waits was refused by the registry's rules: %s", exc)
                continue
            if done is not None:
                finished.append(done)
        return tuple(finished)

    async def _seen(
        self, record: RegistryRecord, place: ResourceAddress, by: str, wanted: ListKey,
    ) -> OperationRecord | None:
        assert self._changes.member_lists is not None  # noqa: S101 - asked by the one caller
        found = (await self._changes.member_lists.newest({wanted})).get(wanted)
        person = await self._changes.bindings.canonical_person(by)
        if found is None or person is None or person not in found.people:
            return None
        key = f"registry-seen:{uuid4()}"
        async with record.changing() as held:
            read = await self._changes.stage(held, person)
            # Taken away or registered meanwhile, or they may not any more: it goes on waiting.
            if (read is None or (place, by, wanted) not in _waiting(read[0].rows)
                    or not read[0].may(place)
                    # A server is added by whoever manages rooms on the instance, and by no other.
                    or (place.kind is ResourceKind.SPACE
                        and not read[0].may(instance_of(read[0].rows)))):
                return None
            await self._changes.store(held, read[0], Edited(
                let_in(read[0].rows, place, name=None), place), "room_seen_inside", key, person, {})
        return await self._changes.in_force(key)


def _state(record: OperationRecord | None) -> OperationOutcome:
    return (OperationOutcome.COMPLETE
            if record is not None and record.state is OperationJournalState.COMPLETE
            else OperationOutcome.INCOMPLETE)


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
