"""Source-owned statement holds: revoking an authored grant preserves roster holds, and a roster
departure releases only its own holds without touching authored grants."""

from __future__ import annotations

import time

import pytest

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    Statement,
    authored,
    derived_from,
)
from nora.domain.managed import (
    OperationJournalState,
    OutcomeStatus,
    Verdict,
)
from nora.domain.management import (
    AccessChange,
    ActorKind,
    RosterSync,
    Target,
    TargetKind,
)
from nora.people.app.managed_authority import AuthorityService
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord
from tests.unit.test_managed_authority import (
    PERSON,
    ROOM,
    ROOM_ADDR,
    UNIT,
    WS,
    _grant_operator,
    _op,
    _person,
    _RebuildFails,
    _seed,
    _service,
)


@pytest.mark.parametrize(
    "roster_sources",
    [
        frozenset(),
        frozenset({'sync:["bridge","collection-a"]'}),
        frozenset({'sync:["bridge","collection-a"]', 'sync:["bridge","collection-b"]'}),
    ],
)
async def test_authored_revoke_preserves_roster_holds(roster_sources: frozenset[str]) -> None:
    store, statements, _grants, service = _service()
    await _person(store, PERSON)
    await _grant_operator(store, statements, service, Action.MANAGE_GRANTS)
    seed_stmts = [
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
        *(
            Statement(Identity(PERSON), action, ROOM_ADDR, Effect.ALLOW, derived_from(src))
            for src in sorted(roster_sources)
            for action in (Action.SPEAK, Action.VIEW)
        ),
    ]
    await _seed(statements, service, *seed_stmts)
    assert (await service.check(scope=ROOM, person_id=PERSON, permit=Action.VIEW)).allowed

    operation = _op(
        "generated-authored-revoke",
        "revoke_access",
        target=Target(TargetKind.SCOPE, scope=ROOM),
        payload=AccessChange(
            effect=Effect.ALLOW,
            subject=Identity(PERSON),
            actions=frozenset({Action.SPEAK, Action.VIEW}),
        ),
    )
    outcome = await service.apply(operation)
    assert outcome.status is OutcomeStatus.COMPLETE

    permission = await service.check(scope=ROOM, person_id=PERSON, permit=Action.VIEW)
    assert permission.verdict is (Verdict.ALLOWED if roster_sources else Verdict.DENIED)
    record = await store.operation(operation.operation_id)
    assert record is not None and record.state is OperationJournalState.COMPLETE
    replay = await service.apply(operation)
    assert replay.status is OutcomeStatus.COMPLETE and replay.detail == "replayed"


async def test_roster_departure_releases_only_its_own_holds_not_authored() -> None:
    store, statements, _grants, service = _service()
    await _person(store, PERSON)
    roster = derived_from('sync:["bridge","collection-a"]')
    other_roster = derived_from('sync:["bridge","collection-b"]')
    await _seed(
        statements,
        service,
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, roster),
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, roster),
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, other_roster),
    )
    outcome = await service.apply(
        _op(
            "generated-roster-departure",
            "sync_membership",
            actor_kind=ActorKind.SERVICE,
            target=Target(TargetKind.SCOPE, scope=ROOM),
            payload=RosterSync(
                members=frozenset(),
                complete=True,
                collection="collection-a",
                observed_ms=int(time.time() * 1000),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    remaining = set(await statements.all_statements())
    assert (
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, roster)
        not in remaining
    )
    assert (
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored())
        in remaining
    )
    assert (
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, other_roster)
        in remaining
    )
    assert (await service.check(scope=ROOM, person_id=PERSON, permit=Action.SPEAK)).allowed


async def test_reconciliation_clears_block_after_interrupted_revoke() -> None:
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = _RebuildFails()
    topology = FakeTopologySource(
        rooms={ROOM.id: (UNIT.id, False)}, units={UNIT.id: WS.id}, workspaces={WS.id}
    )
    service = AuthorityService(store, statements, grants, topology)
    await _person(store, PERSON)
    await _grant_operator(store, statements, service, Action.MANAGE_GRANTS)
    roster = derived_from('sync:["bridge","collection-a"]')
    await _seed(
        statements,
        service,
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, roster),
    )
    grants.fail_rebuild = True
    operation = _op(
        "generated-interrupted-revoke",
        "revoke_access",
        target=Target(TargetKind.SCOPE, scope=ROOM),
        payload=AccessChange(
            effect=Effect.ALLOW,
            subject=Identity(PERSON),
            actions=frozenset({Action.VIEW}),
        ),
    )
    result = await service.apply(operation)
    assert result.status is OutcomeStatus.INCOMPLETE
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit=Action.VIEW)
    ).verdict is Verdict.UNAVAILABLE
    grants.fail_rebuild = False
    resumed = AuthorityService(store, statements, grants, topology)
    finished = await resumed.reconcile()
    assert [r.operation_id for r in finished] == [operation.operation_id]
    assert (await resumed.check(scope=ROOM, person_id=PERSON, permit=Action.VIEW)).allowed
