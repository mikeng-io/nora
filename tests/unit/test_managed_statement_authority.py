"""Delegation bounds, open-room admission and removed-room publish tolerance."""

from __future__ import annotations

import time

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.managed import CheckResult, OutcomeStatus, Verdict
from nora.domain.management import (
    AccessChange,
    ActorKind,
    Delegation,
    RosterSync,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.people import PortalScopes
from nora.people.app.managed import ManagedServices
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.statement_record import FakeStatementRecord
from tests.unit.test_managed_authority import (
    MEMBER_ID,
    OPERATOR,
    PERSON,
    ROOM,
    ROOM_ADDR,
    UNIT,
    WS,
    _grant_operator,
    _op,
    _person,
    _seed,
    _service,
)


async def test_an_observed_member_without_delegation_holds_no_management():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON, MEMBER_ID)
    await _grant_operator(store, statements, svc, Action.DELEGATE)
    synced = await svc.apply(
        _op(
            "op-sync",
            "sync_membership",
            actor_kind=ActorKind.SERVICE,
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=RosterSync(
                members=frozenset({MEMBER_ID}),
                complete=False,
                observed_ms=int(time.time() * 1000),
            ),
        )
    )
    assert synced.status is OutcomeStatus.COMPLETE
    for permit in (Action.SPEAK, Action.VIEW):
        assert (
            await svc.check(scope=ROOM, person_id=PERSON, permit=permit)
        ).verdict is Verdict.ALLOWED
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit=Action.MANAGE_MEMBERS)
    ).verdict is Verdict.DENIED
    for kind, payload in (
        (
            "grant_access",
            AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(OPERATOR),
                actions=frozenset({Action.SPEAK}),
            ),
        ),
        (
            "delegate",
            Delegation(subject=Identity(OPERATOR), actions=frozenset({Action.DELEGATE})),
        ),
    ):
        outcome = await svc.apply(
            _op(
                f"op-{kind}",
                kind,
                actor_person=PERSON,
                target=Target(kind=TargetKind.SCOPE, scope=ROOM),
                payload=payload,
            )
        )
        assert outcome.status is OutcomeStatus.DENIED
        assert "lacks" in outcome.detail
    delegated = await svc.apply(
        _op(
            "op-delegate",
            "delegate",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity(PERSON), actions=frozenset({Action.MANAGE_MEMBERS})
            ),
        )
    )
    assert delegated.status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit=Action.MANAGE_MEMBERS)
    ).verdict is Verdict.ALLOWED
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit=Action.MANAGE_GRANTS)
    ).verdict is Verdict.DENIED
    revoked = await svc.apply(
        _op(
            "op-revoke",
            "revoke_delegation",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity(PERSON), actions=frozenset({Action.MANAGE_MEMBERS})
            ),
        )
    )
    assert revoked.status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit=Action.MANAGE_MEMBERS)
    ).verdict is Verdict.DENIED


async def test_a_delegation_carries_exactly_its_named_permits():
    store, statements, _grants, svc = _service()
    await _grant_operator(store, statements, svc, Action.DELEGATE)
    await _person(store, PERSON)
    assert (
        await svc.apply(
            _op(
                "op-1",
                "delegate",
                target=Target(kind=TargetKind.SCOPE, scope=ROOM),
                payload=Delegation(
                    subject=Identity(PERSON), actions=frozenset({Action.MANAGE_MEMBERS})
                ),
            )
        )
    ).status is OutcomeStatus.COMPLETE
    outcome = await svc.apply(
        _op(
            "op-2",
            "grant_access",
            actor_person=PERSON,
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert "manage_grants" in outcome.detail


async def test_an_open_room_admits_an_unmapped_sender_without_widening():
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={"signal/conv-open": (UNIT.id, False), ROOM.id: (UNIT.id, False)},
        units={UNIT.id: WS.id},
        workspaces={WS.id},
    )
    services = ManagedServices(
        store, statements, grants, topology, FakeIdentityRegistry(), FakeLinkRequests()
    )
    open_addr = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/conv-open")
    await _seed(
        statements,
        services.authority,
        Statement(ANYONE, Action.SPEAK, open_addr, Effect.ALLOW, authored()),
        Statement(ANYONE, Action.VIEW, open_addr, Effect.ALLOW, authored()),
    )
    admitted = await services.access.permitted(
        platform="signal", conversation_id="conv-open", person_id=None
    )
    assert admitted.verdict is Verdict.ALLOWED
    closed = await services.access.permitted(
        platform="signal", conversation_id="conv-1", person_id=None
    )
    assert closed.verdict is Verdict.DENIED
    unknown = await services.access.permitted(
        platform="signal", conversation_id="nowhere", person_id=None
    )
    assert unknown.verdict is Verdict.UNKNOWN_SCOPE
    read = await services.access.permitted(
        platform="signal", conversation_id="conv-1", person_id=None, permit="view"
    )
    assert read.verdict is Verdict.DENIED
    assert await store.members_of(Scope(ScopeKind.ROOM, "signal/conv-open")) == ()


async def test_open_room_admission_grants_no_portal_principal_and_no_sibling_read():
    open_room = Scope(ScopeKind.ROOM, "signal/conv-open")
    open_addr = ResourceAddress(ResourceKind.GROUP_ROOM, open_room.id)
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={open_room.id: (UNIT.id, False), ROOM.id: (UNIT.id, False)},
        units={UNIT.id: WS.id},
        workspaces={WS.id},
    )
    services = ManagedServices(
        store, statements, grants, topology, FakeIdentityRegistry(), FakeLinkRequests()
    )
    await _seed(
        statements,
        services.authority,
        Statement(ANYONE, Action.SPEAK, open_addr, Effect.ALLOW, authored()),
        Statement(ANYONE, Action.VIEW, open_addr, Effect.ALLOW, authored()),
    )
    admitted = await services.access.permitted(
        platform="signal", conversation_id="conv-open", person_id=None
    )
    assert admitted.verdict is Verdict.ALLOWED

    scopes = PortalScopes(store, topology, services.authority)
    ghost = await scopes.snapshot("person_ghost")
    assert isinstance(ghost, CheckResult)
    assert ghost.verdict is Verdict.UNAVAILABLE

    await _person(store, PERSON)
    await store.set_membership(
        person_id=PERSON, scope=open_room, member=True, source="generated"
    )
    access = await scopes.snapshot(PERSON)
    assert not isinstance(access, CheckResult)
    assert access.rooms == frozenset({("signal", "conv-open")})
    assert dict(access.units) == {UNIT.id: WS.id}
    assert (
        await services.authority.check(scope=ROOM, person_id=PERSON, permit="view")
    ).verdict is Verdict.DENIED


async def test_statement_on_removed_room_does_not_stop_other_statements_publishing():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    removed = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/gone")
    assert (
        await statements.change(
            add=(
                Statement(Identity(PERSON), Action.SPEAK, removed, Effect.ALLOW, authored()),
                Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
            ),
            operation_id="op-mixed",
        )
    ).status is OutcomeStatus.COMPLETE
    assert (await svc.publish()).status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.ALLOWED
