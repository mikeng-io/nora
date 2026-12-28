"""One account on a member list belongs to nobody: the rest of the list goes on, and no reader
takes the room, or a room of the server that has the list, as one where everybody is known."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import replace
from itertools import count
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from nora._member_lists import rooms_with_unnamed
from nora.agent.lineage import LineagePolicy
from nora.conversation.adapters.tools.rooms import _make__open_rooms
from nora.documents.wire import shared_document_room
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.lineage import PORTAL, ROW, Lineage, LineageEntry, LiveRoom, RoomFacts, message
from nora.domain.managed import (
    AccountState,
    ObservedMember,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Actor, ActorKind, Identifier, Scope, ScopeKind
from nora.memory.adapters.query_engine_refusals import _may_recover
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.adapters.tools.search import GraphReadTools
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.retrieval import ReadingRoom
from nora.people.app.authentication import person_caller
from nora.people.app.managed import ManagedServices
from nora.people.app.roster_provisioning import RosterProvisioning
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

UNIT = Scope(ScopeKind.UNIT, "unit")
FRIENDS, GAMES = ("signal", "friends"), ("signal", "games")
LOUNGE, HALL = ("discord", "guild/lounge"), ("discord", "guild/hall")
ROOMS = (FRIENDS, GAMES, LOUNGE, HALL)
SERVER = Scope(ScopeKind.SPACE, "discord/guild")
_READ = count(1)


def _scope(room: tuple[str, str]) -> Scope:
    return Scope(ScopeKind.ROOM, room_scope_id(*room))


def _on(who: str, platform: str = "signal") -> Identifier:
    return Identifier(platform, "uuid" if platform == "signal" else "user_id", f"{platform}-{who}")


class _Grants(FakeGrantStore):
    down = False

    async def rebuild(self, registry, statements):
        if self.down:
            return Outcome(OutcomeStatus.UNAVAILABLE, "down")
        return await super().rebuild(registry, statements)


class _Counted:
    """A store that notes each question it is asked from outside."""

    def __init__(self, store) -> None:
        self._store, self.asked = store, Counter()

    def __getattr__(self, name):
        if callable(held := getattr(self._store, name)):
            self.asked[name] += 1
        return held


class _World:
    def __init__(self, more: int = 0) -> None:
        rooms = (*ROOMS, *(("signal", f"more-{n}") for n in range(more)))
        self.bindings, self.grants = FakeBindingStore(), _Grants()
        self.topology = FakeTopologySource(
            rooms={_scope(room).id: UNIT.id for room in rooms}, units={UNIT.id},
            spaces={SERVER.id: UNIT.id},
            room_spaces={_scope(room).id: SERVER.id for room in (LOUNGE, HALL)},
            room_aliases={"signal/friends-before": "signal/friends"}, primary_unit=UNIT.id)
        self.statements = FakeStatementRecord()
        self.services = ManagedServices(
            self.bindings, self.statements, self.grants, self.topology,
            FakeIdentityRegistry(), FakeLinkRequests())
        self.access = self.services.access
        lineage = LineagePolicy(rooms=tuple(
            RoomFacts(platform, frozenset({chat}), UNIT.id, None, location=True, primary_id=chat)
            for platform, chat in rooms), mode="on", _access=self.access,
            _portal=lambda who: RoomFacts(PORTAL, frozenset({who}), UNIT.id, frozenset({who}),
                                          primary_id=who))
        self.lineage, self.reader = lineage, RetrievalAccess(self.access, lineage)

    async def listed(self, *who: str, scope=None, collection="friends", whole=True, also=(),
                     at=None):
        """One new read of a member list."""
        platform = "discord" if collection == "guild" else "signal"
        of = self.services
        return (await RosterProvisioning(
            of.bindings, of.registry, of.topology, of.registration, of.authority).apply(
                operation_id=f"read-{next(_READ)}", scope=scope or _scope(FRIENDS),
                actor=Actor(ActorKind.SERVICE, service_id="bridge", sources=frozenset({platform})),
                collection=collection, complete_roster=whole,
                members=[ObservedMember(frozenset({_on(one, platform)})) for one in who]
                + [ObservedMember(group, "person" if group else "unknown") for group in also],
                observed_ms=int(time.time() * 1000) - 5000 + next(_READ) if at is None else at)
                ).status

    async def id(self, who: str, platform: str = "signal") -> str:
        account = _on(who, platform)
        return (await self.bindings.account_for(account.platform, account.kind, account.value)
                ).person_id

    async def unlink(self, who: str, platform: str = "signal") -> None:
        await self.bindings.revoke_binding(account=_on(who, platform))

    async def link_again(self, who: str) -> str:
        (held,) = await self.bindings.accounts_naming([_on(who)])
        self.bindings.accounts[held.account_id] = replace(held, state=AccountState.BOUND)
        return held.person_id

    async def snapshot(self, room=FRIENDS):
        return await self.access.lineage_snapshot((_scope(room),))

    async def known(self, room=FRIENDS) -> bool:
        """Whether a room is taken as one whose people are all known, asked of both ways."""
        by_lineage = (await self.snapshot(room)).members[_scope(room).id]
        (by_name,) = await self.access.audiences([room])
        assert by_lineage == by_name
        return by_lineage is not None


@pytest.fixture
async def world() -> _World:
    made = _World()
    assert await made.listed("anna", "ben", "carl") is OutcomeStatus.COMPLETE
    assert await made.listed("anna", "ben", "carl", scope=_scope(GAMES), collection="games") is (
        OutcomeStatus.COMPLETE)
    assert await made.known() and await made.known(GAMES)
    return made


async def test_who_left_loses_the_room_while_somebody_unlinked_is_still_in_it(world):
    anna, ben = await world.id("anna"), await world.id("ben")
    await world.unlink("carl")
    assert await world.listed("anna", "carl", "dora") is OutcomeStatus.COMPLETE

    assert {m.person_id for m in await world.bindings.members_of(_scope(FRIENDS))} == {
        anna, await world.id("dora")}
    assert not (await world.access.check(
        scope=_scope(FRIENDS), person_id=ben, permit="view")).allowed
    seen = await world.snapshot()
    assert seen.present[_scope(FRIENDS).id] == {anna, await world.id("dora")}
    assert (seen.unnamed, seen.unknown) == ({_scope(FRIENDS).id}, False)
    assert not await world.known() and await world.known(GAMES)
    assert await world.bindings.account_for("signal", "uuid", _on("carl").value) is None


async def _listed_grants(world: _World, person: str, room=FRIENDS) -> set[Action]:
    """What a member list, as it stands, gives this identity in this room."""
    address = await world.topology.address_of(_scope(room))
    return {s.action for s in await world.statements.all_statements()
            if s.resource == address and s.subject == Identity(person)
            and s.source != authored()}


async def _members(world: _World, room=FRIENDS) -> set[str]:
    return {m.person_id for m in await world.bindings.members_of(_scope(room))}


async def _may(world: _World, person: str, permit: str, scope: Scope) -> bool:
    return (await world.access.check(scope=scope, person_id=person, permit=permit)).allowed


async def _suspend(world: _World, person: str, to=PersonLifecycle.SUSPENDED) -> None:
    await world.bindings.set_lifecycle(person_id=person, lifecycle=to)


async def test_a_suspended_member_is_unknown_and_the_rest_of_the_list_takes_effect(world):
    anna, carl = await world.id("anna"), await world.id("carl")
    await _suspend(world, carl)
    assert await world.listed("anna", "carl", "dora") is OutcomeStatus.COMPLETE
    dora = await world.id("dora")
    assert await _members(world) == {anna, carl, dora}
    assert await _listed_grants(world, carl) == {Action.SPEAK, Action.VIEW}
    assert await _listed_grants(world, await world.id("ben")) == set()
    assert await world.bindings.person_lifecycle(carl) is PersonLifecycle.SUSPENDED
    assert not await world.known()
    for who, allowed in ((await world.id("ben"), False), (carl, False), (dora, True)):
        assert await _may(world, who, "view", _scope(FRIENDS)) is allowed

    await _suspend(world, carl, PersonLifecycle.ACTIVE)
    for permit in ("view", "speak"):
        assert await _may(world, carl, permit, _scope(FRIENDS))
    assert not await world.known()  # until the list is read again, as it counted carl then
    assert await world.listed("anna", "carl", "dora") is OutcomeStatus.COMPLETE
    assert await world.id("carl") == carl
    assert await world.known()


async def test_what_a_suspended_member_keeps_opens_nothing(world):
    anna, carl = await world.id("anna"), await world.id("carl")
    address = await world.topology.address_of(UNIT)
    await world.statements.change(add=(Statement(
        Identity(carl), Action.DIRECT, address, Effect.ALLOW, authored()),),
        operation_id="direct-for-carl")
    assert await world.services.authority.publish() == Outcome(OutcomeStatus.COMPLETE)
    asked = (("view", _scope(FRIENDS)), ("speak", _scope(FRIENDS)), ("direct", UNIT))

    async def signs_in() -> bool:
        return await person_caller(carl, session_id=None, bindings=world.bindings) is not None

    async def reads_the_room() -> tuple[bool, ...]:
        seen = await world.snapshot()
        (by_name,) = await world.access.audiences([FRIENDS])
        room = _scope(FRIENDS).id
        return (carl in (seen.members[room] or ()), carl in seen.present[room],
                carl in (by_name or ()))

    assert [await _may(world, carl, *one) for one in asked] == [True, True, True]
    assert await signs_in() and await reads_the_room() == (True, True, True)

    await _suspend(world, carl)
    for listed_again in (False, True):
        if listed_again:
            assert await world.listed("anna", "ben", "carl") is OutcomeStatus.COMPLETE
        # Both are still on record: it is the suspension alone that refuses.
        assert carl in await _members(world)
        assert await _listed_grants(world, carl) == {Action.SPEAK, Action.VIEW}
        assert [await _may(world, carl, *one) for one in asked] == [False, False, False]
        assert not await signs_in()
        assert await reads_the_room() == (False, False, False)
    assert await _may(world, anna, "view", _scope(FRIENDS))
    assert not await world.known()


async def test_a_suspended_member_who_left_loses_the_room(world):
    carl = await world.id("carl")
    await _suspend(world, carl)
    assert await world.listed("anna", "carl") is OutcomeStatus.COMPLETE
    assert carl in await _members(world)
    assert await world.listed("anna", "ben") is OutcomeStatus.COMPLETE
    assert carl not in await _members(world)
    assert await _listed_grants(world, carl) == set()
    assert carl in await _members(world, GAMES)  # another room's list says its own
    await _suspend(world, carl, PersonLifecycle.ACTIVE)
    assert not await _may(world, carl, "view", _scope(FRIENDS))


async def test_a_suspended_member_stays_through_a_partial_list(world):
    carl = await world.id("carl")
    await _suspend(world, carl)
    assert await world.listed("anna", whole=False) is OutcomeStatus.COMPLETE
    assert carl in await _members(world)
    assert await _listed_grants(world, carl) == {Action.SPEAK, Action.VIEW}


async def test_a_list_gives_a_suspended_identity_nothing_it_had_not_given(world):
    assert await world.listed("dora", scope=_scope(LOUNGE), collection="lounge") is (
        OutcomeStatus.COMPLETE)
    dora = await world.id("dora")
    await _suspend(world, dora)
    assert await world.listed("anna", "dora") is OutcomeStatus.COMPLETE
    assert dora not in await _members(world)
    assert await _listed_grants(world, dora) == set()
    await _suspend(world, dora, PersonLifecycle.ACTIVE)
    assert not await _may(world, dora, "view", _scope(FRIENDS))


@pytest.mark.parametrize("shared", [False, True])
async def test_a_new_identifier_on_a_suspended_account_gives_nobody_the_room(world, shared):
    carl, extra = await world.id("carl"), _on("zara")
    await world.bindings.set_lifecycle(person_id=carl, lifecycle=PersonLifecycle.SUSPENDED)
    entries = [frozenset({_on("carl"), extra})]
    if shared:
        entries.append(frozenset({extra}))
    outcome = await world.listed("anna", also=entries)
    assert outcome is (OutcomeStatus.INCOMPLETE if shared else OutcomeStatus.COMPLETE)
    assert await world.bindings.record_for(account=extra) is None
    assert not await world.known()


@pytest.mark.parametrize("kept_under", [SERVER, _scope(HALL)], ids=["the server", "one channel"])
async def test_the_people_of_a_channel_are_those_its_server_lets_view_it(world, kept_under):
    """A server has one list, whatever it is kept under. Who may view a channel by a right over
    everything, as an administrator may, is not in it for that."""
    assert await world.listed("anna", "ben", "dora", scope=kept_under, collection="guild") is (
        OutcomeStatus.COMPLETE)
    anna, ben, dora = [await world.id(who, "discord") for who in ("anna", "ben", "dora")]
    carl = await world.id("carl")

    async def may_view(who, scope, effect=Effect.ALLOW):
        address = await world.topology.address_of(scope)
        await world.statements.change(operation_id=f"{who}-{scope.id}-{effect}", add=(
            Statement(Identity(who), Action.VIEW, address, effect, authored()),))

    for who in (anna, ben, dora):
        await may_view(who, SERVER)
    for who in (dora, carl):  # one is on the server's list, one is not
        await may_view(who, UNIT)
    await may_view(ben, _scope(LOUNGE), Effect.DENY)  # a channel that is not for everybody
    assert await world.services.authority.publish() == Outcome(OutcomeStatus.COMPLETE)
    seen, room = await world.snapshot(LOUNGE), _scope(LOUNGE).id
    assert seen.members[room] == {anna, dora, carl}
    assert seen.present[room] == {anna}
    seen, room = await world.snapshot(HALL), _scope(HALL).id
    assert seen.members[room] == {anna, ben, dora, carl}
    assert seen.present[room] == {anna, ben}
    both = await world.access.lineage_snapshot((_scope(LOUNGE), _scope(GAMES)))
    assert carl in both.present[_scope(GAMES).id], "a room's own list says who is in it"


async def test_a_later_owner_of_an_unbound_identifier_cannot_join_on_replay(world):
    await world.bindings.set_lifecycle(
        person_id=await world.id("carl"), lifecycle=PersonLifecycle.SUSPENDED)
    change = world.statements.change

    async def fails(**asked):
        return Outcome(OutcomeStatus.UNAVAILABLE, "down")

    world.statements.change = fails
    entry = frozenset({_on("carl"), _on("zara")})
    assert await world.listed("anna", also=[entry]) is OutcomeStatus.UNAVAILABLE
    world.statements.change = change
    assert await world.listed("zara", scope=_scope(GAMES), collection="games") is (
        OutcomeStatus.COMPLETE)
    assert await _members(world) == {await world.id("anna"), await world.id("carl")}
    zara = await world.id("zara")
    for room, allowed in ((FRIENDS, False), (GAMES, True)):
        result = await world.access.check(scope=_scope(room), person_id=zara, permit="view")
        assert result.allowed is allowed


async def test_an_entry_naming_a_suspended_and_an_active_account_still_stops_the_list(world):
    await world.bindings.set_lifecycle(
        person_id=await world.id("carl"), lifecycle=PersonLifecycle.SUSPENDED)
    both = frozenset({_on("ben"), _on("carl")})
    assert await world.listed("anna", also=[both]) is OutcomeStatus.INCOMPLETE
    assert not await world.known()


@pytest.mark.parametrize("stopped", [True, False], ids=["registry down", "publication failed"])
async def test_a_suspended_member_closes_the_room_before_the_list_is_in_force(world, stopped):
    await world.bindings.set_lifecycle(
        person_id=await world.id("carl"), lifecycle=PersonLifecycle.SUSPENDED)
    world.services.registry.down = stopped
    world.grants.down = not stopped
    assert await world.listed("anna", "carl") is OutcomeStatus.INCOMPLETE
    world.services.registry.down = False
    world.grants.down = False
    await world.services.authority.publish()
    assert not await world.known()


@pytest.mark.parametrize("ends", ["linked again", "left"])
async def test_the_room_is_known_again_once_the_account_is_somebodys_or_left(world, ends):
    await world.unlink("carl")
    await world.listed("anna", "carl")
    assert not await world.known()
    if ends == "left":
        await world.listed("anna")
    else:
        await world.link_again("carl")
        assert not await world.known(), "the list was not read since"
        await world.listed("anna", "carl")
    assert await world.known()


async def test_an_entry_that_names_an_unlinked_and_a_linked_account_still_stops_the_list(world):
    ben = await world.id("ben")
    await world.unlink("carl")
    assert await world.listed("anna", also=[frozenset({_on("carl"), _on("ben")})]) is (
        OutcomeStatus.INCOMPLETE)
    assert ben in {m.person_id for m in await world.bindings.members_of(_scope(FRIENDS))}
    assert not await world.known() and await world.known(GAMES)
    await world.listed("anna", "ben")
    assert await world.known()


@pytest.mark.parametrize("entry", [frozenset(), frozenset({_on("anna"), _on("ben")})],
                         ids=["names nobody", "names two people"])
async def test_a_list_that_stops_before_it_is_accepted_still_tells_of_who_is_unknown(world, entry):
    assert await world.listed("anna", also=[entry]) is not OutcomeStatus.COMPLETE
    assert not await world.known()
    assert await world.listed("anna", "ben", "carl") is OutcomeStatus.COMPLETE
    assert await world.known()


async def test_a_first_list_that_stops_closes_its_room_and_can_be_accepted_later():
    world = _World()
    mixed = [frozenset({_on("anna"), _on("ben")})]
    await world.listed("anna", "ben", scope=_scope(GAMES), collection="games")
    at = int(time.time() * 1000)
    assert await world.listed(also=mixed, at=at) is OutcomeStatus.INCOMPLETE
    assert not await world.known() and await world.known(GAMES)
    assert await world.listed("anna", "ben", at=at) is OutcomeStatus.COMPLETE
    assert await world.known()


async def test_a_list_that_is_older_undated_or_from_the_future_says_nothing_by_stopping(world):
    mixed = [frozenset({_on("anna"), _on("ben")})]
    now = int(time.time() * 1000)
    for at in (now - 50_000, 0, now + 86_400_000):
        assert await world.listed(also=mixed, at=at) is OutcomeStatus.INCOMPLETE
        assert await world.known()


async def test_an_earlier_list_that_is_finished_later_lowers_nothing_said_since(world):
    change, down = world.statements.change, True

    async def fails(**asked):
        return Outcome(OutcomeStatus.UNAVAILABLE, "down") if down else await change(**asked)

    world.statements.change = fails
    assert await world.listed("anna", "ben") is not OutcomeStatus.COMPLETE
    down = False
    await world.listed("anna", also=[frozenset({_on("anna"), _on("ben")})])
    assert not await world.known()
    assert await world.services.authority.reconcile()
    assert not await world.known(), "an older list took back what a newer one told"


async def _on_the_server(world, *who, scope, whole=True):
    return await world.listed(*who, scope=scope, collection="guild", whole=whole)


@pytest.mark.parametrize("before", [1, None], ids=["somebody unknown", "never counted"])
async def test_a_rule_that_was_given_another_scope_leaves_no_room_closed(world, before):
    await _on_the_server(world, "anna", scope=UNIT)
    old = next(key for key, mark in world.bindings.marks.items() if mark.scope == UNIT)
    world.bindings.marks[old] = replace(world.bindings.marks[old], unnamed=before)
    assert not await world.known(LOUNGE)

    await _on_the_server(world, "anna", scope=SERVER, whole=False)
    assert not await world.known(LOUNGE), "a partial list is no count of all"
    await _on_the_server(world, "anna", scope=SERVER)
    assert await world.known(LOUNGE) and await world.known(HALL)


async def test_a_newer_list_opens_nothing_that_another_list_still_closes(world):
    await _on_the_server(world, "anna", scope=UNIT)
    (key, mark), = [(k, m) for k, m in world.bindings.marks.items() if m.scope == UNIT]
    others = {
        "another service": replace(mark, service="another"),
        "another list": replace(mark, collection="by another name", scope=SERVER),
        "read last": replace(mark, observed_ms=mark.observed_ms + 60_000),
        "read at once": mark,
    }
    for name, other in others.items():
        later = mark.observed_ms if name == "read at once" else mark.observed_ms + 1
        world.bindings.marks = {
            "closes": replace(other, unnamed=1, operation_id="other"),
            key: replace(mark, scope=SERVER, observed_ms=later, unnamed=0)}
        assert not await world.known(LOUNGE), name
    # One name for the lists of two rooms: what is read of one says nothing of the other.
    world.bindings.marks = {
        room: replace(mark, platform="signal", collection="members", scope=_scope(room),
                      observed_ms=mark.observed_ms + at, unnamed=unnamed)
        for at, (room, unnamed) in enumerate(((FRIENDS, 1), (GAMES, 0)))}
    assert not await world.known() and await world.known(GAMES)


async def test_a_newer_list_that_may_be_of_this_room_does_not_open_it(world):
    mark = next(iter(world.bindings.marks.values()))
    world.bindings.marks = {
        "closes": replace(mark, collection="members", unnamed=1),
        "unplaced": replace(mark, collection="members", unnamed=0,
                            scope=_scope(GAMES), observed_ms=mark.observed_ms + 1)}
    world.topology.address_of = None
    asked = [_scope(FRIENDS)]
    assert await rooms_with_unnamed(world.bindings, world.topology, asked) == set(asked)


async def test_a_newer_list_that_names_no_platform_opens_no_room_by_its_id(world):
    """An empty list says nothing of the platform it was read on."""
    await _on_the_server(world, "anna", scope=UNIT)
    (mark,) = [m for m in world.bindings.marks.values() if m.scope == UNIT]
    for platform, opens in ((None, False), ("signal", False), ("discord", True)):
        world.bindings.marks = {
            "closes": replace(mark, unnamed=1),
            "empty": replace(mark, scope=_scope(FRIENDS), observed_ms=mark.observed_ms + 1,
                             unnamed=0, platform=platform)}
        assert await world.known(LOUNGE) is opens, platform


async def test_what_another_scope_was_told_since_holds_until_the_next_list_is_in_force(world):
    await _on_the_server(world, "anna", "eve", scope=SERVER)
    await _on_the_server(world, "anna", "eve", scope=UNIT)
    await world.unlink("eve", "discord")
    await _on_the_server(world, "anna", "eve", scope=UNIT)
    world.grants.down = True
    assert await _on_the_server(world, "anna", scope=SERVER) is OutcomeStatus.INCOMPLETE
    world.grants.down = False
    await world.services.authority.publish()
    assert not await world.known(LOUNGE), "a list that isn't in force stood for a newer one"
    await _on_the_server(world, "anna", scope=SERVER, whole=False)
    assert not await world.known(LOUNGE), "a partial list stood for a whole one"
    await _on_the_server(world, "anna", scope=SERVER)
    assert await world.known(LOUNGE)
    # The list for one scope stops, while the one for the other was read since and had nobody.
    await _on_the_server(world, "anna", scope=UNIT)
    both = frozenset({_on("anna", "discord"), _on("eve", "discord")})
    await world.listed("anna", scope=SERVER, collection="guild", also=[both])
    assert not await world.known(LOUNGE), "the list that was read before stood for the stopped one"


async def test_the_same_id_on_another_platform_is_another_room(world):
    mark = next(iter(world.bindings.marks.values()))
    for platform, closed in (("telegram", set()), ("signal", {FRIENDS}), (None, {FRIENDS})):
        world.bindings.marks = {"one": replace(
            mark, scope=UNIT, collection="friends", unnamed=1, platform=platform)}
        assert {room for room in ROOMS if not await world.known(room)} == closed
    world.bindings.marks = {}
    await _on_the_server(world, "anna", scope=UNIT)
    assert [m.platform for m in await world.bindings.member_list_marks()] == ["discord"]
    await _on_the_server(world, scope=UNIT)
    assert [m.platform for m in await world.bindings.member_list_marks()] == ["discord"]


async def test_a_list_from_before_the_count_is_not_taken_as_one_without_anybody_unknown(world):
    marks = world.bindings.marks
    for key, mark in list(marks.items()):
        marks[key] = replace(mark, unnamed=None)
    assert not await world.known() and not await world.known(GAMES)
    await world.listed("anna", whole=False)
    assert not await world.known(), "a partial list was taken as a count of all"
    world.grants.down = True
    assert await world.listed("anna", "ben", "carl", "dora") is OutcomeStatus.INCOMPLETE
    world.grants.down = False
    await world.services.authority.publish()
    assert not await world.known(), "counted before it was in force"
    await world.listed("anna", "ben", "carl")
    assert await world.known() and not await world.known(GAMES)


@pytest.mark.parametrize(("scope", "collection"), [
    (SERVER, "guild"), (UNIT, "guild"), (Scope(ScopeKind.INSTANCE, "instance"), "guild"),
])
async def test_somebody_unknown_on_a_server_closes_its_rooms_and_no_other(
        world, scope, collection):
    await world.listed("anna", "eve", scope=scope, collection=collection)
    assert await world.known(LOUNGE) and await world.known(HALL)
    await world.unlink("eve", "discord")
    assert await world.listed("anna", "eve", scope=scope, collection=collection) is (
        OutcomeStatus.COMPLETE)
    assert not await world.known(LOUNGE) and not await world.known(HALL)
    assert await world.known(FRIENDS) and await world.known(GAMES)


async def test_a_list_counts_for_its_server_or_room_by_whatever_name_it_was_read(world):
    mark = next(iter(world.bindings.marks.values()))
    for scope, closed in ((SERVER, {LOUNGE, HALL}),
                          (Scope(ScopeKind.ROOM, "signal/friends-before"), {FRIENDS})):
        world.bindings.marks = {
            "one": replace(mark, scope=scope, collection="by another name", unnamed=1)}
        assert {room for room in ROOMS if not await world.known(room)} == closed
    # A room that nobody can place now may be the one on the list.
    world.topology.address_of = None
    asked = [_scope(FRIENDS), _scope(GAMES)]
    assert await rooms_with_unnamed(world.bindings, world.topology, asked) == set(asked)


async def test_a_partial_list_proves_nobody_gone_and_still_tells_of_somebody_unknown(world):
    await world.unlink("carl")
    await world.listed("carl", whole=False)
    assert not await world.known()
    await world.listed("anna", whole=False)
    assert not await world.known()
    await world.listed("anna")
    assert await world.known()


async def test_a_list_that_is_not_in_force_yet_closes_its_room_and_opens_none(world):
    await world.unlink("carl")
    world.grants.down = True
    assert await world.listed("anna", "carl") is OutcomeStatus.INCOMPLETE
    world.grants.down = False
    await world.services.authority.publish()
    assert not await world.known(), "closed before the list took anybody away"
    # Linked again before that list is finished: it says nothing of who holds the account now.
    carl = await world.link_again("carl")
    assert await world.services.authority.reconcile()
    assert carl not in {
        m.person_id for m in await world.bindings.members_of(_scope(FRIENDS))}
    assert not await world.known()

    world.grants.down = True
    assert await world.listed("anna", "carl") is OutcomeStatus.INCOMPLETE
    world.grants.down = False
    await world.services.authority.publish()
    assert not await world.known(), "the count fell before its list was in force"


async def test_a_first_list_opens_nothing_before_it_is_in_force():
    world = _World()
    world.grants.down = True
    assert await world.listed("anna") is OutcomeStatus.INCOMPLETE
    world.grants.down = False
    await world.services.authority.publish()
    assert not await world.known()


async def test_a_room_that_anyone_may_view_is_closed_for_that_and_not_for_who_is_unknown(world):
    await world.statements.change(add=[Statement(
        ANYONE, Action.VIEW, await world.topology.address_of(_scope(FRIENDS)), Effect.ALLOW,
        authored())], operation_id="open")
    await world.services.authority.publish()
    await world.unlink("carl")
    await world.listed("anna", "carl")
    seen = await world.snapshot()
    assert (seen.members, seen.unnamed) == ({_scope(FRIENDS).id: None}, frozenset())


# ---- what each reader does with such a room ---------------------------------------------------


@pytest.fixture
async def unknown(world) -> _World:
    """Friends with an unlinked account on its list; everybody in Games is known."""
    await world.unlink("carl")
    await world.listed("anna", "ben", "carl")
    await world.listed("anna", "ben", scope=_scope(GAMES), collection="games")
    return world


async def _asks(world, room, *, live=None, source="claim", **stated) -> bool:
    platform, chat = room
    everybody = LiveRoom(frozenset({await world.id("anna"), await world.id("ben")}))
    _, scope, _ = await world.reader.authority(
        ReadingRoom(platform, chat, live or everybody), frozenset(), None)
    return scope.clearance.permits(
        stated.get("lineage", {}), origin=stated.get("origin"), source=source)


async def test_the_words_of_the_room_stay_there_and_no_others_come_in(unknown):
    # The live list is left as if it had missed the account: the stored one is enough to refuse.
    assert await _asks(unknown, FRIENDS, origin="signal:friends")
    assert not await _asks(unknown, FRIENDS, origin="signal:games")
    assert await _asks(unknown, GAMES, origin="signal:friends"), "both were there when it was said"
    joined = LiveRoom(frozenset({await unknown.id("anna"), "somebody of no other room"}))
    assert not await _asks(unknown, GAMES, live=joined, origin="signal:friends")
    assert await _asks(unknown, GAMES, origin="signal:games")


async def test_posts_play_and_saved_places_are_not_used_in_front_of_somebody_unknown(unknown):
    """Nobody shares location here, which would open the places."""
    ben = await unknown.id("ben")
    for room, shown in ((FRIENDS, False), (GAMES, True)):
        for kind in ("social", "play"):
            about = Lineage.of({ROW: [LineageEntry(kind, ben)]}).to_json()
            assert await _asks(unknown, room, lineage=about) is shown, (room, kind)
        assert await _asks(unknown, room, source="presence_places") is shown


@pytest.mark.parametrize("opened", ["survivor", "former"])
async def test_a_web_chat_is_whole_as_soon_as_two_identities_are_one(world, opened):
    """Nothing told this process yet: the read itself says whose ids they were."""
    anna = await world.id("anna")
    assert await world.listed("anna", "ben", "dora") is OutcomeStatus.COMPLETE
    dora = await world.id("dora")
    joined = await world.bindings.consolidate(survivor=anna, former=dora)
    assert joined.status is OutcomeStatus.COMPLETE and world.access.former_ids_for(anna) == ()
    _, scope, _ = await world.reader.authority(
        ReadingRoom(PORTAL, {"survivor": anna, "former": dora}[opened],
                    LiveRoom(frozenset({anna}))), frozenset(), None)
    for who in (anna, dora):
        assert scope.clearance.permits({}, origin=f"{PORTAL}:{who}", source="messages"), who


@pytest.mark.parametrize("private", [False, True])
async def test_a_read_asks_as_much_of_the_identity_store_for_thirty_rooms_as_for_four(private):
    asked = []
    for more in (0, 26):
        world = _World(more)
        assert await world.listed("anna", "ben") is OutcomeStatus.COMPLETE
        anna = await world.id("anna")
        reading = (ReadingRoom(PORTAL, anna, LiveRoom(frozenset({anna}))) if private
                   else ReadingRoom(*FRIENDS, LiveRoom(frozenset({anna, await world.id("ben")}))))
        world.access._bindings = counted = _Counted(world.bindings)
        _, scope, _ = await world.reader.authority(reading, frozenset(), None)
        assert scope.clearance.permits({}, origin="signal:friends", source="claim")
        asked.append(counted.asked)
    assert asked[0] == asked[1] and sum(asked[0].values()) <= 12, asked


async def test_documents_of_the_room_are_found_nowhere(unknown):
    _, here, _ = await unknown.reader.authority(
        ReadingRoom(*FRIENDS, LiveRoom(frozenset({await unknown.id("anna")}))), frozenset(), None)
    _, unit, _ = await unknown.reader.authority(
        ReadingRoom("", "", expected_unit=UNIT.id, whole_unit=True), frozenset(), None)
    assert here.document_rooms == frozenset()
    assert unit.document_rooms == {"signal:games"}

    async def refresh():
        return None

    shared = shared_document_room(access=unknown.access, allowlist=SimpleNamespace(
        refresh=refresh, conversation=lambda *_: SimpleNamespace(unit=UNIT.id)))
    assert not await shared(UNIT.id, *FRIENDS)
    assert await shared(UNIT.id, *GAMES)


async def _waits(world, reading, *, origin=None, entries=()) -> bool:
    """Whether a row that is refused there is refused only for now."""
    target, scope, _ = await world.reader.authority(reading, frozenset(), None)
    return _may_recover(SimpleNamespace(target=target, scope=scope, reading=reading), {
        "origin_room": origin, "lineage": Lineage.of({ROW: entries}).to_json() if entries else {}})


async def test_a_thought_about_the_unit_counts_nobody_by_that_room_and_waits(unknown):
    await unknown.listed("anna", scope=_scope(GAMES), collection="games")
    whole = ReadingRoom("", "", expected_unit=UNIT.id, whole_unit=True)
    _, scope, _ = await unknown.reader.authority(whole, frozenset(), None)
    assert scope.clearance.players == frozenset()
    played = [LineageEntry("play", await unknown.id("ben"))]
    assert await _waits(unknown, whole, entries=played), "it was taken as refused for good"
    assert not await _waits(unknown, whole, origin="signal:friends"), "no room decides this one"
    await unknown.listed("anna", "ben")
    assert not await _waits(unknown, whole, entries=played)


async def test_a_refused_row_waits_only_where_the_room_with_somebody_unknown_decides(unknown):
    known = LiveRoom(frozenset({await unknown.id("anna"), await unknown.id("ben")}))
    here, there = ReadingRoom(*GAMES, known), ReadingRoom(*FRIENDS, known)
    assert await _waits(unknown, here, origin="signal:friends")
    assert await _waits(unknown, here, entries=[message("signal:games"), message("signal:friends")])
    assert not await _waits(unknown, here, origin="discord:guild/hall")
    assert await _waits(unknown, there, origin="discord:guild/hall"), "who reads isn't known"
    assert not await _waits(unknown, here), "everybody here is of the unit all the same"
    guest = ReadingRoom(*GAMES, LiveRoom(known.person_ids | {"known only from friends"}))
    assert await _waits(unknown, guest), "the guest may be of the unit by that room"
    posted = [LineageEntry("social", await unknown.id("ben"))]
    assert await _waits(unknown, guest, origin="signal:games", entries=posted)
    assert not await _waits(unknown, here, origin="signal:games", entries=posted)


async def test_the_room_itself_can_still_be_read_and_searched(unknown):
    anna, carl = await unknown.id("anna"), "somebody-who-may-not-view"
    asked = ReadingRoom(*FRIENDS)  # as a background read asks, with nobody seen there
    _, scope, _ = await unknown.reader.authority(asked, frozenset(), None)
    assert scope.clearance.permits({}, origin="signal:friends", source="claim")

    async def determine(reading, _historical):
        found = await unknown.reader.authority(reading, frozenset(), None)
        return SimpleNamespace(target=found[0], scope=found[1], reading=reading)

    search = object.__new__(GraphReadTools)
    search._engine, search._access = SimpleNamespace(determine=determine), unknown.access
    held, room = await search._reader(asked, None, None, None)
    assert room.is_room("signal:friends")
    view = SimpleNamespace(available=True, find=lambda _name: (), people=tuple(
        SimpleNamespace(person_id=who) for who in (anna, carl)))
    here = SimpleNamespace(platform="signal")
    assert [p.person_id for p in await search._named(anna, held, here, view, "friends")] == [anna]
    assert await search._named(carl, held, here, view, "friends") == ()


class _KnownRoom(NamedTuple):
    platform: str
    conversation_id: str
    here: bool


async def test_other_rooms_are_listed_and_read_without_that_one(unknown):
    live = LiveRoom(frozenset({await unknown.id("anna")}))

    async def target(_tool, *, always):
        found = await unknown.lineage.read_room(
            platform="signal", conversation_id="games", live=live)
        return found, found.room, SimpleNamespace(available=True, degraded=False)

    rooms = [_KnownRoom(*FRIENDS, here=False), _KnownRoom(*GAMES, here=False)]
    opened = await _make__open_rooms(SimpleNamespace(_lineage_target=target))(
        "room_list", rooms)
    assert opened is not None, "one room closed every other"
    assert {room.conversation_id for room in opened} == {"games"}


async def test_what_is_delivered_later_is_read_as_with_somebody_unknown_there(unknown):
    async def stored(room, _unit):
        return SimpleNamespace(id=room, unit=UNIT.id, is_dm=False, location=True)

    admission = object.__new__(AdmissionIdentity)
    admission._lineage, admission._access, admission.stored_room = (
        unknown.lineage, unknown.access, stored)

    async def circles():
        return {"circle": {await unknown.id("anna"), await unknown.id("ben")}}

    unknown.access.current_circles = circles
    there = await admission.audience(UNIT.id, "signal:friends")
    assert there.live.unnamed and not there.live.everybody_known
    assert there.live.recorded, "nobody was asked who is there now"
    assert (await admission.audience(UNIT.id, "signal:games")).live.everybody_known
    assert await admission.circles_around(UNIT.id, "signal:friends") == {}
    assert set(await admission.circles_around(UNIT.id, "signal:games")) == {"circle"}
    for room, passes in (("friends", False), ("games", True)):
        row = SimpleNamespace(unit=UNIT.id, origin_room=f"signal:{room}", lineage=Lineage.of(
            {ROW: [message("signal:games")]}))
        assert await admission.delivery_permits(
            row, SimpleNamespace(id=f"signal:{room}", is_dm=False)) is passes
