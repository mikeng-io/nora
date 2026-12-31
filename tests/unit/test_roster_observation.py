"""`sync_membership` admission: the ONE producer-time freshness policy and
the durable per-source ordering mark, both inside the shared mutation gate.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
    derived_from,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    MembershipState,
    ObservationFreshness,
    OperationJournalState,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.management import (
    Actor,
    ActorKind,
    Operation,
    RosterSync,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.people.app.managed import AuthorityService
from nora.people.app.managed_ops import _journaled
from nora.testing.grant_store import FakeGrantStore, fake_access
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord

UNIT = Scope(ScopeKind.UNIT, "generated-unit")
ROOM = Scope(ScopeKind.ROOM, "signal/generated-conv")
ROOM_ADDR = ResourceAddress(ResourceKind.GROUP_ROOM, ROOM.id)
MEMBER = Identifier(platform="signal", kind="uuid", value="generated-member")
NOW = 1_760_000_000_000


def _service() -> tuple[FakeBindingStore, FakeStatementRecord, FakeGrantStore, AuthorityService]:
    store = FakeBindingStore()
    statements, grants = fake_access()
    topology = FakeTopologySource(
        rooms={ROOM.id: (UNIT.id, False)},
        units={UNIT.id},
    )
    freshness = ObservationFreshness(max_age_ms=60_000, wall_clock=lambda: NOW / 1000)
    return (
        store, statements, grants,
        AuthorityService(store, statements, grants, topology, freshness),
    )


async def _person(
    store: FakeBindingStore, person_id: str, ident: Identifier = MEMBER
) -> None:
    await store.register(
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()),
            person_id=person_id,
            platform="signal",
            identifiers=frozenset({ident}),
            state=AccountState.BOUND,
        ),
        membership=None,
    )


async def _member(
    store: FakeBindingStore,
    statements: FakeStatementRecord,
    svc: AuthorityService,
    person_id: str = "person_member",
    source: str = 'sync:["generated-bridge","generated-roster"]',
    scope: Scope = ROOM,
) -> None:
    await _person(store, person_id)
    await store.set_membership(person_id=person_id, scope=scope, member=True, source=source)
    src = derived_from(source)
    addr = ResourceAddress(ResourceKind.GROUP_ROOM, scope.id)
    assert (
        await statements.change(
            add=(
                Statement(Identity(person_id), Action.SPEAK, addr, Effect.ALLOW, src),
                Statement(Identity(person_id), Action.VIEW, addr, Effect.ALLOW, src),
            ),
            operation_id="seed-member",
        )
    ).status is OutcomeStatus.COMPLETE


def _roster(
    operation_id: str,
    observed_ms: int,
    *,
    members=(),
    complete: bool = True,
    collection: str = "generated-roster",
    scope: Scope = ROOM,
    service: str = "generated-bridge",
) -> Operation:
    return Operation(
        operation_id=operation_id,
        kind="sync_membership",
        actor=Actor(ActorKind.SERVICE, service_id=service, sources=frozenset({"signal"})),
        target=Target(kind=TargetKind.SCOPE, scope=scope),
        payload=RosterSync(
            members=frozenset(members),
            complete=complete,
            collection=collection,
            observed_ms=observed_ms,
        ),
        observed_revisions={"authority": "0"},
    )


async def test_an_undated_roster_is_unavailable_and_never_departs():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    for complete in (True, False):
        outcome = await svc.apply(_roster("op-undated", 0, complete=complete))
        assert outcome.status is OutcomeStatus.UNAVAILABLE
        assert outcome.detail == "observation-undated"
    assert await store.operation("op-undated") is None
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER


async def test_a_stale_complete_roster_is_unavailable_and_never_departs():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    outcome = await svc.apply(_roster("op-stale", NOW - 61_000))
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert outcome.detail == "observation-stale"
    assert await store.operation("op-stale") is None
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER
    assert (
        await svc.check(scope=ROOM, person_id="person_member", permit="speak")
    ).verdict is Verdict.ALLOWED


async def test_a_future_roster_is_unavailable_on_every_shape():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    for complete in (True, False):
        outcome = await svc.apply(
            _roster(f"op-future-{complete}", NOW + 61_000, members={MEMBER}, complete=complete)
        )
        assert outcome.status is OutcomeStatus.UNAVAILABLE
        assert outcome.detail == "observation-future"
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER


async def test_an_old_but_real_partial_still_adds():
    store, _statements, _grants, svc = _service()
    await _person(store, "person_member")
    outcome = await svc.apply(
        _roster("op-partial", NOW - 600_000, members={MEMBER}, complete=False)
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER


async def test_an_older_observation_never_supersedes_a_newer_one():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    newer = await svc.apply(_roster("op-newer", NOW - 10_000, members={MEMBER}))
    assert newer.status is OutcomeStatus.COMPLETE
    older = await svc.apply(_roster("op-older", NOW - 20_000, members=()))
    assert older.status is OutcomeStatus.UNAVAILABLE
    assert older.detail == "observation-superseded"
    assert await store.operation("op-older") is None
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER


async def test_a_newer_partial_supersedes_an_older_complete():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    partial = await svc.apply(_roster("op-partial", NOW - 10_000, members={MEMBER}, complete=False))
    assert partial.status is OutcomeStatus.COMPLETE
    older_complete = await svc.apply(_roster("op-older-complete", NOW - 20_000, members=()))
    assert older_complete.status is OutcomeStatus.UNAVAILABLE
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER


async def test_the_same_instant_with_different_content_is_a_conflict():
    store, _statements, _grants, svc = _service()
    await _person(store, "person_member")
    other = Identifier(platform="signal", kind="uuid", value="generated-other")
    await _person(store, "person_other", other)
    accepted = await svc.apply(_roster("op-accepted", NOW - 10_000, members={MEMBER}))
    assert accepted.status is OutcomeStatus.COMPLETE
    conflict = await svc.apply(_roster("op-conflict", NOW - 10_000, members={other}))
    assert conflict.status is OutcomeStatus.UNAVAILABLE
    assert conflict.detail == "observation-conflict"
    assert await store.operation("op-conflict") is None


async def test_an_exact_retry_of_the_same_instant_replays():
    store, _statements, _grants, svc = _service()
    await _person(store, "person_member")
    first = await svc.apply(_roster("op-snapshot", NOW - 10_000, members={MEMBER}))
    assert first.status is OutcomeStatus.COMPLETE
    again = await svc.apply(_roster("op-snapshot", NOW - 10_000, members={MEMBER}))
    assert again.status is OutcomeStatus.COMPLETE
    assert len(await store.members_of(ROOM)) == 1


async def test_a_new_operation_cannot_reapply_an_accepted_observation():
    store, statements, _grants, svc = _service()
    await _person(store, "person_member")
    accepted = _roster("op-accepted", NOW - 10_000, members={MEMBER})
    assert (await svc.apply(accepted)).status is OutcomeStatus.COMPLETE
    source = 'sync:["generated-bridge","generated-roster"]'
    await store.set_membership(person_id="person_member", scope=ROOM, member=False, source=source)
    src = derived_from(source)
    await statements.change(
        release=(
            Statement(Identity("person_member"), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, src),
            Statement(Identity("person_member"), Action.VIEW, ROOM_ADDR, Effect.ALLOW, src),
        ),
        operation_id="manual-clear",
    )
    assert (await svc.apply(accepted)).status is OutcomeStatus.COMPLETE
    assert not await store.members_of(ROOM)
    duplicate = await svc.apply(_roster("op-replacement", NOW - 10_000, members={MEMBER}))
    assert duplicate.status is OutcomeStatus.UNAVAILABLE
    assert duplicate.detail == "observation-conflict"
    assert await store.operation("op-replacement") is None
    assert not await store.members_of(ROOM)
    mark = await store.observation_for(
        service="generated-bridge", collection="generated-roster", scope=ROOM
    )
    assert mark is not None and mark.operation_id == accepted.operation_id
    fresh = await svc.apply(_roster("op-fresh", NOW - 9_000, members={MEMBER}))
    assert fresh.status is OutcomeStatus.COMPLETE
    assert [m.person_id for m in await store.members_of(ROOM)] == ["person_member"]


async def test_observation_marks_stay_inside_their_source():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    await svc.apply(_roster("op-anchor", NOW - 10_000, members={MEMBER}))
    foreign = await svc.apply(
        _roster("op-foreign", NOW - 20_000, members={MEMBER}, service="generated-other")
    )
    assert foreign.status is OutcomeStatus.COMPLETE
    other_collection = await svc.apply(
        _roster("op-collection", NOW - 20_000, members={MEMBER}, collection="generated-roster-two")
    )
    assert other_collection.status is OutcomeStatus.COMPLETE
    room_two = Scope(ScopeKind.ROOM, "signal/generated-conv-2")
    other_scope = await svc.apply(
        _roster("op-scope", NOW - 20_000, members={MEMBER}, scope=room_two)
    )
    assert other_scope.status is OutcomeStatus.DENIED


async def test_an_interrupted_roster_replays_as_superseded_after_a_newer_one():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    svc._topology.partial = True  # so nobody can be taken off a member list
    interrupted = await svc.apply(_roster("op-interrupted", NOW - 20_000))
    assert interrupted.status is OutcomeStatus.INCOMPLETE
    record = await store.operation("op-interrupted")
    assert record is not None and record.state is OperationJournalState.INCOMPLETE
    newer = await svc.apply(_roster("op-newer", NOW - 10_000, members={MEMBER}))
    assert newer.status is OutcomeStatus.COMPLETE
    svc._topology.partial = False
    replayed = await svc.apply_replay(record)
    assert replayed.status is OutcomeStatus.COMPLETE
    assert replayed.detail == "superseded"
    closed = await store.operation("op-interrupted")
    assert closed is not None and closed.state is OperationJournalState.COMPLETE
    assert (await store.members_of(ROOM))[0].state is MembershipState.MEMBER
    assert (
        await svc.check(scope=ROOM, person_id="person_member", permit="speak")
    ).verdict is Verdict.ALLOWED


async def test_a_complete_retraction_leaves_restrictions_and_other_support_in_place():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    allow_view = Statement(
        Identity("person_member"), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()
    )
    deny_view = Statement(
        Identity("person_member"), Action.VIEW, ROOM_ADDR, Effect.DENY, authored()
    )
    assert (
        await statements.change(add=(allow_view, deny_view), operation_id="seed-authored")
    ).status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=ROOM, person_id="person_member", permit="view")
    ).verdict is Verdict.DENIED
    outcome = await svc.apply(_roster("op-retract", NOW - 10_000, members=()))
    assert outcome.status is OutcomeStatus.COMPLETE
    assert not await store.members_of(ROOM)
    held = set(await statements.all_statements())
    assert allow_view in held and deny_view in held
    assert (
        await svc.check(scope=ROOM, person_id="person_member", permit="view")
    ).verdict is Verdict.DENIED


async def test_whoever_left_is_refused_at_once_also_while_the_member_list_has_to_wait():
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    svc._topology.partial = True
    owed = await svc.apply(_roster("op-owed", NOW - 20_000))
    assert (owed.status, owed.detail) == (OutcomeStatus.INCOMPLETE, "rooms-unknown")
    assert [m.person_id for m in await store.members_of(ROOM)] == ["person_member"]
    for finished in ((), ("op-owed",)):
        assert (
            await svc.check(scope=ROOM, person_id="person_member", permit="speak")
        ).verdict is Verdict.DENIED
        assert tuple(r.operation_id for r in await svc.reconcile()) == finished
        svc._topology.partial = False
    assert not await store.members_of(ROOM)


@pytest.mark.parametrize("lost", ["record_observation", "record_operation", "change",
                                  "set_membership", "drop_membership_support"])
async def test_a_list_that_fails_on_its_way_leaves_everything_and_can_be_sent_again(
    monkeypatch, lost,
):
    store, statements, _grants, svc = _service()
    await _member(store, statements, svc)
    newcomer = Identifier(platform="signal", kind="uuid", value="generated-newcomer")
    await _person(store, "person_newcomer", newcomer)
    before = await statements.all_statements()
    holder = statements if lost == "change" else store
    write = getattr(holder, lost)

    async def dies(*told, **asked):
        await write(*told, **asked)
        raise RuntimeError("generated crash")

    monkeypatch.setattr(holder, lost, dies)
    listed = _roster("op-list", NOW - 10_000, members=(newcomer,))
    assert (await svc.apply(listed)).status is OutcomeStatus.UNAVAILABLE
    assert await statements.all_statements() == before
    assert [m.person_id for m in await store.members_of(ROOM)] == ["person_member"]
    assert not store.marks and await store.operation("op-list") is None

    monkeypatch.undo()
    assert (await svc.apply(listed)).status is OutcomeStatus.COMPLETE
    assert [m.person_id for m in await store.members_of(ROOM)] == ["person_newcomer"]
    assert {s.subject.id for s in await statements.all_statements()} == {"person_newcomer"}


@pytest.mark.parametrize("elapsed_ms", [0, 120_000])
async def test_reconstructed_roster_rechecks_freshness_before_departure(elapsed_ms):
    store, statements, grants, initial = _service()
    await _member(store, statements, initial)
    statements.down = True
    interrupted = await initial.apply(_roster("op-aging", NOW - 20_000))
    assert interrupted.status is OutcomeStatus.UNAVAILABLE
    assert await store.operation("op-aging") is None and not store.marks
    statements.down = False
    # As a release that wrote step by step left it.
    journal = _journaled(_roster("op-aging", NOW - 20_000), ("record", "binding", "publish"))
    await store.record_operation(journal)
    current = AuthorityService(
        store,
        statements,
        grants,
        FakeTopologySource(
            rooms={ROOM.id: (UNIT.id, False)},
            units={UNIT.id},
        ),
        ObservationFreshness(max_age_ms=60_000, wall_clock=lambda: (NOW + elapsed_ms) / 1000),
    )
    result = await current.apply_replay(journal)
    if elapsed_ms:
        assert result.status is OutcomeStatus.UNAVAILABLE
        assert result.detail == "observation-stale"
        assert await store.members_of(ROOM)
        assert (await store.operation("op-aging")).state is OperationJournalState.INCOMPLETE
    else:
        assert result.status is OutcomeStatus.COMPLETE
        assert not await store.members_of(ROOM)
