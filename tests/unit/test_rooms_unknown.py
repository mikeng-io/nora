"""A process that cannot list every room takes nobody off a member list for good."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from nora._member_lists import member_lists, on_any_list
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement
from nora.domain.managed import (
    AccessQuestion,
    MembershipState,
    OutcomeStatus,
    Verdict,
    room_scope_id,
)
from nora.domain.management import ActorKind, RosterSync, Scope, ScopeKind, Target, TargetKind
from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms, unit_address
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.grant_store import fake_access
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from tests.unit.test_managed_authority import (
    PERSON,
    ROOM,
    SPACE,
    SPACE_ROOM,
    UNIT,
    _op,
    _person,
    _service,
)
from tests.web.test_management_reach_api import CHANNEL, GUILD, policy_text


async def test_a_roster_that_somebody_left_waits_for_the_process_that_knows_every_room() -> None:
    store, statements, grants = FakeBindingStore(), *fake_access()
    topology = FakeTopologySource(rooms={ROOM.id: UNIT.id}, units={UNIT.id})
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


async def test_a_server_that_cannot_be_listed_closes_only_its_own_rooms():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await statements.change(add=[Statement(
        Identity(PERSON), Action.SPEAK, unit_address(UNIT.id), Effect.ALLOW)], operation_id="op")
    asked = [AccessQuestion(scope, who, Action.SPEAK)
             for scope in (SPACE_ROOM, ROOM, SPACE, UNIT) for who in (PERSON, None)]
    svc._topology.unlisted = {SPACE_ROOM.id}
    answers = await svc.check_many(asked)
    assert [(a.verdict, a.detail) for a in answers[:2]] == [
        (Verdict.UNAVAILABLE, "rooms-unknown")] * 2
    assert [a.verdict for a in answers[2:]] == [Verdict.ALLOWED, Verdict.DENIED] * 3
    # A tree that cannot be read at all is another matter: it answers nothing.
    svc._topology.down = True
    assert {a.verdict for a in await svc.check_many(asked)} == {Verdict.UNAVAILABLE}


async def test_what_anyone_may_do_is_answered_only_where_the_unlisted_servers_room_is_configured(
    tmp_path: Path,
) -> None:
    own, seen, gone, never = (f"30000000000000000{n}" for n in range(4))
    (tmp_path / "policy.toml").write_text(
        policy_text(other_unit=False, second_space=False)
        + f'\n[[conversations]]\nplatform = "discord"\nid = "{GUILD}/{own}"\nlabel = "Own"\n'
          'unit = "family"\npersons = ["alice"]\n')
    listed: dict[str, dict[str, str]] = {"another server": {}}
    follows = DiscoveredRooms(live_only=True)
    follows.restore([ChannelObservation(GUILD, seen, "seen", registered=True),
                     ChannelObservation(GUILD, gone, "gone", registered=True, retired=True)])
    topology = FileTopologySource(load_policy(
        tmp_path / "policy.toml", channels=StaticChannelDirectory(listed), discovery=follows))
    store, statements, grants = FakeBindingStore(), *fake_access()
    svc = AuthorityService(store, statements, grants, topology)
    await _person(store, PERSON)
    await statements.change(add=[
        Statement(ANYONE, Action.SPEAK, unit_address("family"), Effect.ALLOW)], operation_id="op")

    async def answers() -> list[Verdict]:
        """For the person and for a stranger, who are always told the same here."""
        told = await svc.check_many([
            AccessQuestion(Scope(ScopeKind.ROOM, room_scope_id(platform, room)), who, Action.SPEAK)
            for who in (PERSON, None) for platform, room in (
                ("discord", f"{GUILD}/{own}"), ("discord", f"{GUILD}/{seen}"),
                ("discord", f"{GUILD}/{gone}"), ("discord", f"{GUILD}/{never}"),
                ("signal", "sig-north"))])
        assert [one.verdict for one in told[:5]] == [one.verdict for one in told[5:]]
        return [one.verdict for one in told[:5]]

    yes, untold = Verdict.ALLOWED, Verdict.UNAVAILABLE
    assert await answers() == [yes, untold, untold, untold, yes]
    listed[GUILD] = {own: "own", seen: "seen"}
    assert await answers() == [yes, yes, Verdict.UNKNOWN_SCOPE, Verdict.UNKNOWN_SCOPE, yes]
