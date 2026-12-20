"""Current SQL identity and authenticated circle facts at disclosure callers."""

from dataclasses import replace
from uuid import uuid4

import pytest

from nora.agent.lineage import LineagePolicy, entry_permits
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.lineage import LineageEntry, LiveRoom, message
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.location.adapters.tools import build
from nora.policy import load_policy
from nora.testing.eval_backends import CannedRouteSource
from tests.integration.test_managed_presence import PERSON
from tests.integration.test_managed_presence import case as case
from tests.integration.test_managed_presence import location as location


@pytest.fixture
async def boundary(case, location, tmp_path):
    source = Scope(ScopeKind.ROOM, "signal/generated-source-room")
    location.services.topology.rooms[source.id] = ("generated-location-unit", False)
    loc_addr = await location.services.topology.address_of(location.room_scope)
    src_addr = await location.services.topology.address_of(source)
    assert loc_addr is not None and src_addr is not None
    await location.services.statements.change(
        add=(
            Statement(Identity(PERSON), Action.SPEAK, loc_addr, Effect.ALLOW, authored()),
            Statement(Identity(PERSON), Action.VIEW, loc_addr, Effect.ALLOW, authored()),
            Statement(Identity(PERSON), Action.SPEAK, src_addr, Effect.ALLOW, authored()),
            Statement(Identity(PERSON), Action.VIEW, src_addr, Effect.ALLOW, authored()),
        ),
        operation_id="seed-lineage",
    )
    await location.services.authority.publish()
    await case.bindings.set_membership(person_id=PERSON, scope=source,
        member=True, source="generated-lineage")
    path = tmp_path / "generated-policy.toml"
    path.write_text('''[[conversations]]
platform="signal"
id="generated-source-room"
label="Generated Source"
unit="generated-location-unit"
persons=["generated-file-only"]
location=true
[[conversations]]
platform="signal"
id="generated-location-room"
label="Generated Target"
unit="generated-location-unit"
persons=["generated-file-only"]
location=true
[[conversations]]
platform="signal"
id="generated-sibling-room"
label="Generated Sibling"
unit="generated-sibling-unit"
persons="*"
location=true
''')
    return LineagePolicy.from_policy(load_policy(path), mode="on", access=location.access)


async def _target(boundary, person=PERSON):
    return await boundary.read_room(platform="signal", conversation_id="generated-location-room",
                                    live=LiveRoom(frozenset({person})))


async def test_cross_room_lineage_uses_current_sql_members_and_permission(case, location, boundary):
    entry = message("signal:generated-source-room")
    target = await _target(boundary)
    assert entry_permits(entry, target, origin=None)
    assert target.room.persons == frozenset({PERSON})
    assert len(target.rooms) == 2
    assert not entry_permits(message("signal:generated-sibling-room"), target, origin=None)
    source = Scope(ScopeKind.ROOM, "signal/generated-source-room")
    src_addr = await location.services.topology.address_of(source)
    assert src_addr is not None
    src_grants = (
        Statement(Identity(PERSON), Action.SPEAK, src_addr, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.VIEW, src_addr, Effect.ALLOW, authored()),
    )
    await location.services.statements.change(release=src_grants, operation_id="revoke-src")
    await location.services.authority.publish()
    assert not entry_permits(entry, await _target(boundary), origin=None)
    await location.services.statements.change(add=src_grants, operation_id="regrant-src")
    await location.services.authority.publish()
    assert entry_permits(entry, await _target(boundary), origin=None)


async def test_an_audience_counts_everyone_allowed_to_view_and_an_open_room_has_none(
    case, location, boundary,
):
    """A room's member list is not its audience: access on the unit, or to anyone, is."""
    admin = "generated-unit-admin"
    await case.bindings.register(person=ManagedPerson(admin, PersonLifecycle.ACTIVE),
        account=ManagedAccount(str(uuid4()), admin, "signal", frozenset(
            {Identifier("signal", "uuid", "generated-admin-account")}), AccountState.BOUND))
    entry = message("signal:generated-source-room")
    assert entry_permits(entry, await _target(boundary), origin=None)
    room = await location.services.topology.address_of(location.room_scope)
    wider = Statement(Identity(admin), Action.VIEW, room, Effect.ALLOW, authored())
    await location.services.statements.change(add=(wider,), operation_id="grant-wider")
    await location.services.authority.publish()
    target = await _target(boundary)
    assert target.room.persons == frozenset({PERSON, admin})
    assert not entry_permits(entry, target, origin=None)
    # Allowed to view is not in the room: nothing of theirs is shown in it.
    assert entry_permits(LineageEntry(kind="play", subject=PERSON), target, origin=None)
    assert not entry_permits(LineageEntry(kind="play", subject=admin), target, origin=None)
    await location.services.statements.change(release=(wider,), add=(
        Statement(ANYONE, Action.VIEW, room, Effect.ALLOW, authored()),), operation_id="open")
    await location.services.authority.publish()
    target = await _target(boundary)
    assert target.room.persons is None
    assert not entry_permits(entry, target, origin=None)


async def test_directory_outage_withholds_presence_without_disabling_message_lineage(
    case, location, boundary,
):
    presence = LineageEntry(kind="presence", subject=PERSON)
    assert entry_permits(presence, await _target(boundary), origin=None)
    await location.server.close()
    target = await _target(boundary)
    assert not entry_permits(presence, target, origin=None)
    assert entry_permits(message("signal:generated-source-room"), target, origin=None)


async def test_authority_outage_never_substitutes_file_membership(case, location, boundary):
    entry = message("signal:generated-source-room")
    assert entry_permits(entry, await _target(boundary), origin=None)
    location.services.grants.down = True
    target = await _target(boundary)
    assert target.room.persons is None
    assert not entry_permits(entry, target, origin=None)
    location.services.grants.down = False
    assert entry_permits(entry, await _target(boundary), origin=None)


async def test_lineage_folds_retired_subject_without_rewriting_provenance(
    case, location, boundary,
):
    survivor = "generated-lineage-survivor"
    await case.bindings.register(person=ManagedPerson(survivor, PersonLifecycle.ACTIVE,
        display_name="Generated Survivor"), account=ManagedAccount(str(uuid4()), survivor,
        "signal", frozenset({Identifier("signal", "uuid", "generated-survivor-account")}),
        AccountState.BOUND))
    await case.registry.ensure_identity(external_id=survivor, traits={})
    entry = LineageEntry(kind="presence", subject=PERSON)
    original = entry.to_json()
    await case.bindings.consolidate(survivor=survivor, former=PERSON)
    target = await _target(boundary)
    assert target.live.person_ids == frozenset({survivor})
    assert entry_permits(entry, target, origin=None)
    assert entry.to_json() == original




async def test_implicit_parking_reads_current_circle_but_explicit_public_place_is_independent(
    case, location,
):
    deps = replace(location.deps, route_source=CannedRouteSource())
    tools = {tool.name: tool.call for tool in build(deps)}
    assert (await tools["parking_search"]())["status"] == "ok"
    await case.bindings.revoke_binding(account=case.ident)
    assert (await tools["parking_search"]())["status"] == "unavailable"
    await location.server.close()
    assert (await tools["parking_search"]("Generated Public Plaza"))["status"] == "ok"


async def test_tool_lineage_target_reads_current_selected_members(case, location, boundary):
    deps = replace(location.deps, lineage=boundary)
    result = await deps._lineage_target("generated-read")
    assert result is not None
    target, _, view = result
    assert view.available and target.live.person_ids == frozenset({PERSON})
    assert entry_permits(message("signal:generated-source-room"), target, origin=None)
    location.services.grants.down = True
    result = await deps._lineage_target("generated-read")
    assert result is not None
    assert not entry_permits(message("signal:generated-source-room"), result[0], origin=None)


async def test_implicit_parking_rechecks_after_provider_await(case, location):
    class HoldAfterSearch(CannedRouteSource):
        async def nearby_parking(self, **kwargs):
            rows = await super().nearby_parking(**kwargs)
            await case.bindings.hold_identity(
                person_id=PERSON, operation_id="generated-search-hold")
            return rows

    tools = {tool.name: tool.call for tool in build(
        replace(location.deps, route_source=HoldAfterSearch()))}
    result = await tools["parking_search"]()
    assert result["status"] == "unavailable" and "parking" not in result
    await case.bindings.release_identity_hold(person_id=PERSON,
                                             operation_id="generated-search-hold")
    positive = {tool.name: tool.call for tool in build(
        replace(location.deps, route_source=CannedRouteSource()))}
    assert (await positive["parking_search"]())["status"] == "ok"
