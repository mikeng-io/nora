"""A process that cannot list every room takes nobody off a member list for good."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from nora._member_lists import member_lists, on_any_list
from nora.domain.managed import MembershipState, OutcomeStatus, room_scope_id
from nora.domain.management import ActorKind, RosterSync, Scope, ScopeKind, Target, TargetKind
from nora.domain.resource_registry import DiscoveredRooms
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.policy import load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord
from tests.unit.test_managed_authority import PERSON, ROOM, UNIT, WS, _op, _person
from tests.web.test_management_reach_api import CHANNEL, GUILD, policy_text


async def test_a_roster_that_somebody_left_waits_for_the_process_that_knows_every_room() -> None:
    store, statements, grants = FakeBindingStore(), FakeStatementRecord(), FakeGrantStore()
    topology = FakeTopologySource(rooms={ROOM.id: UNIT.id}, units={UNIT.id: WS.id},
                                  workspaces={WS.id})
    service = AuthorityService(store, statements, grants, topology)
    await _person(store, PERSON)
    await store.set_membership(
        person_id=PERSON, scope=ROOM, member=True, source='sync:["bridge",""]')

    async def _state() -> MembershipState:
        [held] = await store.memberships_for(PERSON)
        return held.state

    topology.partial = True
    empty = _op("op-roster", "sync_membership", actor_kind=ActorKind.SERVICE,
                target=Target(kind=TargetKind.SCOPE, scope=ROOM),
                payload=RosterSync(members=frozenset(), complete=True,
                                   observed_ms=int(time.time() * 1000)))
    answer = await service.apply(empty)
    assert (answer.status, answer.detail) == (OutcomeStatus.INCOMPLETE, "rooms-unknown")
    assert await _state() is MembershipState.MEMBER

    topology.partial = False
    await service.reconcile()
    assert await _state() is MembershipState.LEFT


async def test_one_list_that_can_be_placed_is_enough_beside_a_room_that_cannot(
    tmp_path: Path,
) -> None:
    (tmp_path / "policy.toml").write_text(policy_text(other_unit=False, second_space=False))
    # As the public door reads it while the running Nora has stored no listing of the server.
    topology = FileTopologySource(load_policy(
        tmp_path / "policy.toml", discovery=DiscoveredRooms(live_only=True)))
    store = FakeBindingStore()
    await _person(store, PERSON)

    async def member(platform: str, room: str, is_member: bool = True) -> None:
        await store.set_membership(
            person_id=PERSON, scope=Scope(ScopeKind.ROOM, room_scope_id(platform, room)),
            member=is_member, source="sync")

    assert await on_any_list(store, topology, PERSON) is False
    await member("discord", f"{GUILD}/{CHANNEL}")
    with pytest.raises(RuntimeError, match="discovery is incomplete"):
        await on_any_list(store, topology, PERSON)
    await member("signal", "sig-north")
    assert await on_any_list(store, topology, PERSON) is True
    with pytest.raises(RuntimeError, match="discovery is incomplete"):
        await member_lists(store, topology, PERSON)  # every list is not to be had
    await member("discord", f"{GUILD}/{CHANNEL}", False)
    await member("signal", "sig-north", False)
    await member("signal", "sig-gone")  # the settings name no such room
    assert await on_any_list(store, topology, PERSON) is False
