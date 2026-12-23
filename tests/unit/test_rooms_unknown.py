"""A process that cannot list every room takes nobody off a member list for good."""

from __future__ import annotations

import time

from nora.domain.managed import MembershipState, OutcomeStatus
from nora.domain.management import ActorKind, RosterSync, Target, TargetKind
from nora.people.app.managed_authority import AuthorityService
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord
from tests.unit.test_managed_authority import PERSON, ROOM, UNIT, WS, _op, _person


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
