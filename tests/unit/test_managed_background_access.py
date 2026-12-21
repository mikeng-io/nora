"""Background tool construction reads the selected identity scope and fails closed."""

from types import SimpleNamespace

import pytest

from nora.agent.dreamer import AdaptorGrant
from nora.agent.room import Room
from nora.app.composition_dream import _dream_tool_source
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import FakeRosterSource
from tests.unit.test_dreamer_runtime import _RecordingRegistry
from tests.unit.test_scoped_engagement_names import (
    _M_PERSON,
    _M_ROOM,
    _M_SIBLING,
    _M_UNIT,
    _managed,
    _managed_person,
)


async def test_dreamer_tools_use_live_scoped_identity_and_refuse_a_lookup_outage(example_config):
    bindings, access = _managed()
    await _managed_person(bindings)
    await bindings.set_scoped_name(person_id=_M_PERSON, scope=_M_ROOM,
        nickname="Generated Background Nick", operation_id="generated-background-name")
    registry = _RecordingRegistry()
    source = _dream_tool_source(
        allowlist=SimpleNamespace(rooms=lambda: [SimpleNamespace(
            platform="signal", primary_id="g1", ids=("g1",), location=False, unit=_M_UNIT.id,
        )]), audit=None, cfg=example_config,
        metrics=Metrics(), persons=Persons(by_person={}, index={}),
        registry=SimpleNamespace(self_aliases=lambda: frozenset()),
        rosters={"signal": FakeRosterSource(groups={"g1": (frozenset({"+852111"}),)})},
        tool_registry=registry, access=access)
    source.build(key="g1", names=frozenset({"clock_read"}),
                 grant=AdaptorGrant(home_room=True))
    room = registry.calls[-1]["room"]
    first = await room.members()
    assert [(p.person_id, p.name) for p in first.people] == [
        (_M_PERSON, "Generated Background Nick")]
    await bindings.set_scoped_name(person_id=_M_PERSON, scope=_M_ROOM,
        nickname="Generated Renamed Nick", operation_id="generated-background-rename")
    assert [p.name for p in (await room.members()).people] == ["Generated Renamed Nick"]
    bindings.down = True
    with pytest.raises(RuntimeError):
        await room.members()
    bindings.down = False
    assert [p.name for p in (await room.members()).people] == ["Generated Renamed Nick"]


async def test_a_room_without_identity_wiring_returns_unavailable():
    room = Room(platform="signal", conversation_id="g1", roster_source=FakeRosterSource(
        groups={"g1": (frozenset({"+852111"}),)}))
    result = await room.members()
    assert not result.available
    assert result.people == ()


async def _background_identity_case():
    from nora.domain.identity import Identifier
    from nora.domain.managed import (
        AccountState,
        ManagedAccount,
        ManagedMembership,
        ManagedPerson,
        MembershipState,
        PersonLifecycle,
        room_scope_id,
    )
    from nora.domain.management import Scope, ScopeKind
    from nora.people.app.managed import ManagedServices
    from nora.testing.grant_store import FakeGrantStore
    from nora.testing.managed import (
        FakeBindingStore,
        FakeIdentityRegistry,
        FakeLinkRequests,
        FakeTopologySource,
    )
    from nora.testing.statement_record import FakeStatementRecord

    bindings, registry = FakeBindingStore(), FakeIdentityRegistry()
    other_unit = Scope(ScopeKind.UNIT, "generated-profile-other")
    other_room = Scope(ScopeKind.ROOM, room_scope_id("signal", "g3"))
    people = (_M_PERSON, "generated-profile-peer", "generated-profile-outsider")
    phones = ("+85290000110", "+85290000111", "+85290000112")
    for i, person in enumerate(people):
        scope = other_room if i == 2 else _M_ROOM
        await bindings.register(person=ManagedPerson(
            person, PersonLifecycle.ACTIVE, display_name=f"Generated Global {i}"),
            account=ManagedAccount(f"generated-profile-account-{i}", person, "signal",
                frozenset({Identifier("signal", "phone", phones[i])}),
                AccountState.BOUND), membership=ManagedMembership(
                    person, scope, MembershipState.MEMBER, "generated"))
        await registry.ensure_identity(external_id=person, traits={
            "display_name": f"Generated Global {i}", "social": True})
        await bindings.set_scoped_name(person_id=person,
            scope=other_unit if i == 2 else _M_UNIT,
            nickname=f"Generated Unit Name {i}", operation_id=f"generated-profile-name-{i}")
    topology = FakeTopologySource(
        rooms={_M_ROOM.id: (_M_UNIT.id, False), _M_SIBLING.id: (_M_UNIT.id, False),
               other_room.id: (other_unit.id, False)},
        units={_M_UNIT.id: "generated-workspace", other_unit.id: "generated-workspace"},
        workspaces={"generated-workspace"})
    access = ManagedServices(bindings, FakeStatementRecord(), FakeGrantStore(), topology,
                             registry, FakeLinkRequests()).access
    return SimpleNamespace(bindings=bindings, registry=registry, access=access,
                           people=people, topology=topology)


async def test_room_membership_excludes_a_sibling_units_members():
    from nora.domain.managed import room_scope_id
    from nora.domain.management import Scope, ScopeKind

    case = await _background_identity_case()
    person, peer, outsider = case.people
    other_room = Scope(ScopeKind.ROOM, room_scope_id("signal", "g3"))

    assert [m.person_id for m in await case.access.members_of(other_room)] == [outsider]
    assert [r.person_id for r in await case.access.room_refs("signal", "g1")] == [person, peer]


@pytest.mark.parametrize("circle_source", [True, False])
async def test_lineage_snapshot_answers_while_a_writer_holds_the_mutation_lock(circle_source):
    import asyncio

    from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
    from nora.domain.identity import Identifier
    from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
    from nora.domain.presence_circles import CircleObservation
    from nora.people.app.managed import ManagedServices
    from nora.testing.grant_store import FakeGrantStore
    from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeLinkRequests
    from nora.testing.managed import FakeTopologySource as Topology
    from nora.testing.statement_record import FakeStatementRecord

    class _Circles:
        async def read(self):
            return (CircleObservation("generated-circle", 1, ("generated-member",)),)

    bindings, registry = FakeBindingStore(), FakeIdentityRegistry()
    await bindings.register(
        person=ManagedPerson(_M_PERSON, PersonLifecycle.ACTIVE, display_name="Generated"),
        account=ManagedAccount("generated-l360", _M_PERSON, "life360",
            frozenset({Identifier("life360", "member_id", "generated-member")}),
            AccountState.BOUND))
    await registry.ensure_identity(external_id=_M_PERSON, traits={"display_name": "Generated"})
    statements = FakeStatementRecord()
    services = ManagedServices(
        bindings, statements, FakeGrantStore(),
        Topology(rooms={_M_ROOM.id: (_M_UNIT.id, False)}, units={_M_UNIT.id: "generated-ws"},
                 workspaces={"generated-ws"}),
        registry, FakeLinkRequests(), circle_observations=_Circles() if circle_source else None)
    room = await services.topology.address_of(_M_ROOM)
    await statements.change(add=(Statement(
        Identity(_M_PERSON), Action.VIEW, room, Effect.ALLOW, authored()),),
        operation_id="generated-view")
    await services.authority.publish()

    async with bindings.mutation():
        snapshot = await asyncio.wait_for(
            services.access.lineage_snapshot((_M_ROOM,)), timeout=10)

    assert snapshot.members[_M_ROOM.id] == frozenset({_M_PERSON})
    assert snapshot.circles == ((frozenset({_M_PERSON}),) if circle_source else ())
