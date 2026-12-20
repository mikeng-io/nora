"""`AuthorityService` against the in-memory `StatementRecord` and `GrantStore` fakes.

Covers batched checks, whole-subject narrowing blocks (including `*anyone*`),
live operator revalidation, journaled replay/reconcile, and source-owned roster holds.
"""

from __future__ import annotations

import time
from dataclasses import replace
from uuid import uuid4

from nora.domain.access_contract import (
    ANYONE,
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
    AUTHORITY_BLOCKED,
    AccessQuestion,
    AccountState,
    ManagedAccount,
    ManagedPerson,
    MembershipState,
    OperationJournalState,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Delegation,
    Operation,
    RosterSync,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.people.app.managed import AuthorityService
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord

WS = Scope(ScopeKind.WORKSPACE, "ws-main")
UNIT = Scope(ScopeKind.UNIT, "unit-a")
SPACE = Scope(ScopeKind.SPACE, "discord/g-1")
ROOM = Scope(ScopeKind.ROOM, "signal/conv-1")
SPACE_ROOM = Scope(ScopeKind.ROOM, "discord/ch-1")
WS_ADDR = ResourceAddress(ResourceKind.WORKSPACE, WS.id)
UNIT_ADDR = ResourceAddress(ResourceKind.UNIT, UNIT.id)
SPACE_ADDR = ResourceAddress(ResourceKind.SPACE, SPACE.id)
ROOM_ADDR = ResourceAddress(ResourceKind.GROUP_ROOM, ROOM.id)
SPACE_ROOM_ADDR = ResourceAddress(ResourceKind.GROUP_ROOM, SPACE_ROOM.id)
PERSON = "person_alice"
OPERATOR = "person_op"
MEMBER_ID = Identifier(platform="signal", kind="uuid", value="85290000101")


class _RebuildFails(FakeGrantStore):
    """A grant store that answers reads but refuses `rebuild` — the outage a
    narrowing change meets between `record` and `publish`."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_rebuild = False

    async def rebuild(self, registry, statements) -> Outcome:
        if self.fail_rebuild:
            return Outcome(OutcomeStatus.UNAVAILABLE, "down")
        return await super().rebuild(registry, statements)


def _service(
    grants: FakeGrantStore | None = None, store: FakeBindingStore | None = None,
) -> tuple[FakeBindingStore, FakeStatementRecord, FakeGrantStore, AuthorityService]:
    store = store or FakeBindingStore()
    statements = FakeStatementRecord()
    grants = grants or FakeGrantStore()
    topology = FakeTopologySource(
        rooms={ROOM.id: (UNIT.id, False), SPACE_ROOM.id: (UNIT.id, False)},
        units={UNIT.id: WS.id},
        workspaces={WS.id},
        spaces={SPACE.id: UNIT.id},
        room_spaces={SPACE_ROOM.id: SPACE.id},
        primary_unit=UNIT.id,
    )
    return store, statements, grants, AuthorityService(store, statements, grants, topology)


async def _person(
    store: FakeBindingStore, person_id: str, ident: Identifier | None = None
) -> None:
    ident = ident or Identifier(
        platform="signal", kind="uuid", value=f"sig-{person_id}"
    )
    await store.register(
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person_id,
            platform="signal", identifiers=frozenset({ident}),
            state=AccountState.BOUND,
        ),
        membership=None,
    )


def _op(
    operation_id: str, kind: str, *, target: Target, payload: object,
    actor_kind: ActorKind = ActorKind.OPERATOR,
    actor_person: str = OPERATOR,
) -> Operation:
    actor = (
        Actor(kind=ActorKind.OPERATOR, person_id=actor_person, scope=WS)
        if actor_kind is ActorKind.OPERATOR
        else (
            Actor(kind=ActorKind.INSTALLATION, person_id=actor_person)
            if actor_kind is ActorKind.INSTALLATION
            else Actor(
                kind=ActorKind.SERVICE,
                service_id="bridge",
                sources=frozenset({"signal"}),
            )
        )
    )
    return Operation(
        operation_id=operation_id, kind=kind, actor=actor, target=target,
        payload=payload, observed_revisions={"authority": "0"},
    )


async def _seed(
    statements: FakeStatementRecord,
    svc: AuthorityService,
    *items: Statement,
) -> None:
    assert (
        await statements.change(add=items, operation_id=f"seed-{uuid4().hex[:8]}")
    ).status is OutcomeStatus.COMPLETE
    assert (await svc.publish()).status is OutcomeStatus.COMPLETE


async def _grant_operator(
    store: FakeBindingStore,
    statements: FakeStatementRecord,
    svc: AuthorityService,
    *actions: Action,
    person: str = OPERATOR,
    resource: ResourceAddress = ROOM_ADDR,
) -> None:
    await _person(store, person)
    await _seed(
        statements,
        svc,
        *(
            Statement(Identity(person), action, resource, Effect.ALLOW, authored())
            for action in actions
        ),
    )


async def test_retired_subject_checks_the_survivors_permissions_and_blocks():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    former = "generated-retired-person"
    assert (
        await store.add_alias(former_id=former, person_id=PERSON)
    ).status is OutcomeStatus.COMPLETE
    await _seed(
        statements,
        svc,
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
    )
    assert (await svc.check(scope=ROOM, person_id=former, permit="view")).verdict is Verdict.ALLOWED
    await _seed(
        statements,
        svc,
        Statement(Identity(former), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.DENY, authored()),
    )
    assert (await svc.check(scope=ROOM, person_id=former, permit="view")).verdict is Verdict.DENIED
    statements.blocks[Identity(PERSON)] = "generated-op"
    assert (
        await svc.check(scope=ROOM, person_id=former, permit="view")
    ).verdict is Verdict.UNAVAILABLE


async def test_publication_hold_blocks_checks_and_new_mutations_until_its_owner_releases():
    store, statements, _grants, service = _service()
    await _person(store, PERSON)
    await _grant_operator(store, statements, service, Action.MANAGE_GRANTS)
    await _seed(
        statements,
        service,
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
    )
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="view")
    ).verdict is Verdict.ALLOWED
    await store.hold_identity(person_id=PERSON, operation_id="generated-publication")
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="view")
    ).verdict is Verdict.UNAVAILABLE
    operation = _op(
        "generated-held-grant",
        "grant_access",
        target=Target(kind=TargetKind.SCOPE, scope=ROOM),
        payload=AccessChange(
            effect=Effect.ALLOW,
            subject=Identity(PERSON),
            actions=frozenset({Action.VIEW}),
        ),
    )
    assert (await service.apply(operation)).status is OutcomeStatus.UNAVAILABLE
    assert await store.operation(operation.operation_id) is None
    await store.release_identity_hold(person_id=PERSON, operation_id="generated-other")
    assert (await service.apply(operation)).status is OutcomeStatus.UNAVAILABLE
    await store.release_identity_hold(person_id=PERSON, operation_id="generated-publication")
    assert (await service.apply(operation)).status is OutcomeStatus.COMPLETE


async def test_membership_alone_allows_no_speak_or_view():
    """Membership rows carry roster/UI facts only — without a statement, speak and view deny."""
    store, _statements, _grants, svc = _service()
    await _person(store, PERSON)
    await store.set_membership(person_id=PERSON, scope=ROOM, member=True, source="registration")
    assert (await svc.publish()).status is OutcomeStatus.COMPLETE
    for action in (Action.SPEAK, Action.VIEW):
        assert (
            await svc.check(scope=ROOM, person_id=PERSON, permit=action)
        ).verdict is Verdict.DENIED


async def test_room_grant_confers_nothing_on_the_parent_unit():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(Identity(PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
    )
    assert (await svc.check(scope=ROOM, person_id=PERSON, permit="view")).verdict is Verdict.ALLOWED
    assert (await svc.check(scope=UNIT, person_id=PERSON, permit="view")).verdict is Verdict.DENIED


async def test_space_grant_reaches_rooms_in_that_space():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _grant_operator(store, statements, svc, Action.MANAGE_GRANTS, resource=UNIT_ADDR)
    outcome = await svc.apply(
        _op(
            "op-space",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=SPACE),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK, Action.VIEW}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=SPACE_ROOM, person_id=PERSON, permit=Action.SPEAK)
    ).verdict is Verdict.ALLOWED
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit=Action.SPEAK)
    ).verdict is Verdict.DENIED


async def test_direct_action_on_primary_unit():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _grant_operator(store, statements, svc, Action.MANAGE_GRANTS, resource=WS_ADDR)
    # Direct allow on a room is refused by refusal() before journaling.
    bad = await svc.apply(
        _op(
            "op-direct-bad",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.DIRECT}),
            ),
        )
    )
    assert bad.status is OutcomeStatus.DENIED
    assert await store.operation("op-direct-bad") is None
    # Direct allow on primary unit succeeds and answers ALLOWED on that unit.
    good = await svc.apply(
        _op(
            "op-direct-ok",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=UNIT),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.DIRECT}),
            ),
        )
    )
    assert good.status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=UNIT, person_id=PERSON, permit=Action.DIRECT)
    ).verdict is Verdict.ALLOWED


async def test_deny_wins_over_a_direct_grant():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.DENY, authored()),
    )
    result = await svc.check(scope=ROOM, person_id=PERSON, permit="speak")
    assert result.verdict is Verdict.DENIED


async def test_an_undeclared_scope_is_unknown_not_denied():
    store, _statements, _grants, svc = _service()
    await _person(store, PERSON)
    result = await svc.check(
        scope=Scope(ScopeKind.ROOM, "signal/nowhere"),
        person_id=PERSON,
        permit="speak",
    )
    assert result.verdict is Verdict.UNKNOWN_SCOPE


async def test_a_suspended_person_denies_every_check():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
    )
    await store.set_lifecycle(person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
    result = await svc.check(scope=ROOM, person_id=PERSON, permit="speak")
    assert result.verdict is Verdict.DENIED
    assert result.detail == "person-suspended"


async def test_an_authority_block_covers_whole_subject_across_unit_and_rooms():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(Identity(PERSON), Action.SPEAK, UNIT_ADDR, Effect.ALLOW, authored()),
    )
    statements.blocks[Identity(PERSON)] = "op-x"
    for scope in (UNIT, ROOM, SPACE_ROOM):
        result = await svc.check(scope=scope, person_id=PERSON, permit="speak")
        assert result.verdict is Verdict.UNAVAILABLE
        assert result.detail == AUTHORITY_BLOCKED


async def test_narrowing_anyone_blocks_every_question_until_published():
    grants = _RebuildFails()
    store, statements, grants, svc = _service(grants=grants)
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(ANYONE, Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON), Action.VIEW, UNIT_ADDR, Effect.ALLOW, authored()),
    )
    grants.fail_rebuild = True
    outcome = await svc.apply(
        _op(
            "op-revoke-anyone",
            "revoke_access",
            actor_kind=ActorKind.INSTALLATION,
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=ANYONE,
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.INCOMPLETE
    assert ANYONE in await statements.blocked_subjects()
    # Unresolved sender and unrelated resolved person are both unavailable while *anyone* is blocked
    answers = await svc.check_many(
        (
            AccessQuestion(ROOM, None, Action.SPEAK),
            AccessQuestion(UNIT, PERSON, Action.VIEW),
        )
    )
    assert [a.verdict for a in answers] == [Verdict.UNAVAILABLE, Verdict.UNAVAILABLE]
    grants.fail_rebuild = False
    finished = await svc.reconcile()
    assert [r.operation_id for r in finished] == ["op-revoke-anyone"]
    assert await statements.blocked_subjects() == frozenset()
    answers = await svc.check_many(
        (
            AccessQuestion(ROOM, None, Action.SPEAK),
            AccessQuestion(UNIT, PERSON, Action.VIEW),
        )
    )
    assert [a.verdict for a in answers] == [Verdict.DENIED, Verdict.ALLOWED]


async def test_operator_authority_is_revalidated_at_commitment():
    store, _statements, _grants, svc = _service()
    await _person(store, OPERATOR)
    await _person(store, PERSON)
    outcome = await svc.apply(
        _op(
            "op-1",
            "grant_access",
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


async def test_an_unreadable_actor_check_is_unavailable_not_denied():
    store, _statements, grants, svc = _service()
    await _person(store, OPERATOR)
    await _person(store, PERSON)
    grants.down = True
    outcome = await svc.apply(
        _op(
            "op-1",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.UNAVAILABLE


async def test_a_workspace_delegation_reaches_a_room_through_the_grant_store():
    store, statements, _grants, svc = _service()
    await _person(store, PERSON)
    await _grant_operator(store, statements, svc, Action.MANAGE_GRANTS, resource=WS_ADDR)
    outcome = await svc.apply(
        _op(
            "op-1",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    result = await svc.check(scope=ROOM, person_id=PERSON, permit="speak")
    assert result.verdict is Verdict.ALLOWED


async def test_a_multi_permit_grant_applies_every_permit():
    store, statements, _grants, svc = _service()
    await _grant_operator(store, statements, svc, Action.MANAGE_GRANTS)
    await _person(store, PERSON)
    outcome = await svc.apply(
        _op(
            "op-1",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK, Action.VIEW}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    for permit in (Action.SPEAK, Action.VIEW):
        result = await svc.check(scope=ROOM, person_id=PERSON, permit=permit)
        assert result.verdict is Verdict.ALLOWED


async def test_a_failed_narrowing_publish_blocks_person_in_unit_and_rooms_until_reconciled():
    grants = _RebuildFails()
    store, statements, grants, svc = _service(grants=grants)
    await _person(store, OPERATOR)
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(Identity(PERSON), Action.SPEAK, UNIT_ADDR, Effect.ALLOW, authored()),
    )
    grants.fail_rebuild = True
    outcome = await svc.apply(
        _op(
            "op-1",
            "revoke_access",
            actor_kind=ActorKind.INSTALLATION,
            target=Target(kind=TargetKind.SCOPE, scope=UNIT),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.INCOMPLETE
    assert await statements.blocked_subjects() == frozenset({Identity(PERSON)})
    assert (
        await svc.check(scope=UNIT, person_id=PERSON, permit="speak")
    ).verdict is Verdict.UNAVAILABLE
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.UNAVAILABLE

    grants.fail_rebuild = False
    finished = await svc.reconcile()
    assert [r.operation_id for r in finished] == ["op-1"]
    assert await statements.blocked_subjects() == frozenset()
    assert (await svc.check(scope=UNIT, person_id=PERSON, permit="speak")).verdict is Verdict.DENIED
    assert (await svc.check(scope=ROOM, person_id=PERSON, permit="speak")).verdict is Verdict.DENIED


async def test_a_stale_replay_cannot_revoke_a_later_completed_grant():
    grants = _RebuildFails()
    store, statements, grants, service = _service(grants=grants)
    await _person(store, PERSON)
    await _grant_operator(store, statements, service, Action.MANAGE_GRANTS)
    await _seed(
        statements,
        service,
        Statement(Identity(PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
    )
    payload = AccessChange(
        effect=Effect.ALLOW, subject=Identity(PERSON), actions=frozenset({Action.SPEAK})
    )
    target = Target(kind=TargetKind.SCOPE, scope=ROOM)
    grants.fail_rebuild = True
    failed = await service.apply(
        _op(
            "generated-old-revoke",
            "revoke_access",
            actor_kind=ActorKind.INSTALLATION,
            target=target,
            payload=payload,
        )
    )
    assert failed.status is OutcomeStatus.INCOMPLETE
    stale = await store.operation("generated-old-revoke")
    assert stale is not None and stale.state is OperationJournalState.INCOMPLETE
    grants.fail_rebuild = False
    assert (await service.apply_replay(replace(stale))).status is OutcomeStatus.COMPLETE
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.DENIED
    assert (
        await service.apply(
            _op("generated-later-grant", "grant_access", target=target, payload=payload)
        )
    ).status is OutcomeStatus.COMPLETE
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.ALLOWED
    assert (await service.apply_replay(stale)).status is OutcomeStatus.COMPLETE
    assert (
        await service.check(scope=ROOM, person_id=PERSON, permit="speak")
    ).verdict is Verdict.ALLOWED


async def test_a_reused_operation_id_with_a_different_effect_conflicts():
    store, statements, _grants, svc = _service()
    await _grant_operator(store, statements, svc, Action.MANAGE_GRANTS)
    await _person(store, PERSON)
    await svc.apply(
        _op(
            "op-1",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    outcome = await svc.apply(
        _op(
            "op-1",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.VIEW}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "operation-conflict"


async def test_sync_membership_removes_departed_and_keeps_authored_holds():
    """A complete roster releases only its own derived holds — an authored hold survives."""
    store, statements, _grants, svc = _service()
    await _person(store, "person_stay", MEMBER_ID)
    await _person(store, "person_go")
    await _person(store, "person_keep")
    roster_src = derived_from('sync:["bridge",""]')
    await store.set_membership(
        person_id="person_go", scope=ROOM, member=True, source='sync:["bridge",""]'
    )
    await store.set_membership(
        person_id="person_keep", scope=ROOM, member=True, source="registration"
    )
    await _seed(
        statements,
        svc,
        Statement(Identity("person_go"), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, roster_src),
        Statement(Identity("person_go"), Action.VIEW, ROOM_ADDR, Effect.ALLOW, roster_src),
        Statement(Identity("person_keep"), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity("person_keep"), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
    )
    outcome = await svc.apply(
        _op(
            "op-1",
            "sync_membership",
            actor_kind=ActorKind.SERVICE,
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=RosterSync(
                members=frozenset({MEMBER_ID}),
                complete=True,
                observed_ms=int(time.time() * 1000),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    standing = {m.person_id: m.state for m in await store.members_of(ROOM)}
    assert standing["person_stay"] is MembershipState.MEMBER
    assert "person_go" not in standing
    assert (await store.memberships_for("person_go"))[0].state is MembershipState.LEFT
    assert standing["person_keep"] is MembershipState.MEMBER
    assert (
        await svc.check(scope=ROOM, person_id="person_go", permit="speak")
    ).verdict is Verdict.DENIED
    assert (
        await svc.check(scope=ROOM, person_id="person_keep", permit="speak")
    ).verdict is Verdict.ALLOWED
    assert (
        await svc.check(scope=ROOM, person_id="person_stay", permit="speak")
    ).verdict is Verdict.ALLOWED


async def test_an_incomplete_roster_never_removes():
    store, statements, _grants, svc = _service()
    await _person(store, "person_go")
    roster_src = derived_from('sync:["bridge",""]')
    await store.set_membership(
        person_id="person_go", scope=ROOM, member=True, source='sync:["bridge",""]'
    )
    await _seed(
        statements,
        svc,
        Statement(Identity("person_go"), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, roster_src),
        Statement(Identity("person_go"), Action.VIEW, ROOM_ADDR, Effect.ALLOW, roster_src),
    )
    outcome = await svc.apply(
        _op(
            "op-1",
            "sync_membership",
            actor_kind=ActorKind.SERVICE,
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=RosterSync(
                members=frozenset(),
                complete=False,
                observed_ms=int(time.time() * 1000),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    standing = {m.person_id: m.state for m in await store.members_of(ROOM)}
    assert standing["person_go"] is MembershipState.MEMBER
    assert (
        await svc.check(scope=ROOM, person_id="person_go", permit="speak")
    ).verdict is Verdict.ALLOWED


async def test_a_down_store_is_unavailable_on_both_paths():
    store, _statements, _grants, svc = _service()
    await _person(store, PERSON)
    store.down = True
    outcome = await svc.apply(
        _op(
            "op-1",
            "grant_access",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    result = await svc.check(scope=ROOM, person_id=PERSON, permit="speak")
    assert result.verdict is Verdict.UNAVAILABLE


async def test_delegation_is_a_real_operation_not_a_side_effect():
    store, statements, _grants, svc = _service()
    await _grant_operator(store, statements, svc, Action.DELEGATE)
    await _person(store, PERSON)
    outcome = await svc.apply(
        _op(
            "op-1",
            "delegate",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity(PERSON), actions=frozenset({Action.MANAGE_GRANTS})
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    outcome = await svc.apply(
        _op(
            "op-2",
            "grant_access",
            actor_person=PERSON,
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(OPERATOR),
                actions=frozenset({Action.SPEAK}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=ROOM, person_id=OPERATOR, permit="speak")
    ).verdict is Verdict.ALLOWED


async def test_an_operator_cannot_delegate_to_their_own_identity():
    store, statements, _grants, svc = _service()
    await _grant_operator(store, statements, svc, Action.DELEGATE)
    await _person(store, PERSON)
    outcome = await svc.apply(
        _op(
            "op-1",
            "delegate",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity(OPERATOR), actions=frozenset({Action.MANAGE_GRANTS})
            ),
        )
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "operator-self-promotion"
    assert (
        await svc.check(scope=ROOM, person_id=OPERATOR, permit="manage_grants")
    ).verdict is Verdict.DENIED
    assert (
        await store.add_alias(former_id="person_op_former", person_id=OPERATOR)
    ).status is OutcomeStatus.COMPLETE
    outcome = await svc.apply(
        _op(
            "op-2",
            "delegate",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity("person_op_former"),
                actions=frozenset({Action.MANAGE_GRANTS}),
            ),
        )
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "operator-self-promotion"
    outcome = await svc.apply(
        _op(
            "op-3",
            "delegate",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity(PERSON), actions=frozenset({Action.MANAGE_MEMBERS})
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE


async def test_installation_bootstrap_authority_needs_no_in_band_standing():
    store, _statements, _grants, svc = _service()
    await _person(store, PERSON)
    outcome = await svc.apply(
        _op(
            "op-1",
            "delegate",
            actor_kind=ActorKind.INSTALLATION,
            actor_person="person_installer",
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=Delegation(
                subject=Identity(PERSON), actions=frozenset({Action.MANAGE_GRANTS})
            ),
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    assert (
        await svc.check(scope=ROOM, person_id=PERSON, permit="manage_grants")
    ).verdict is Verdict.ALLOWED


async def test_a_delegation_in_another_unit_cannot_reach_this_room():
    other_unit = Scope(ScopeKind.UNIT, "unit-b")
    other_room = Scope(ScopeKind.ROOM, "signal/conv-other")
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={ROOM.id: (UNIT.id, False), other_room.id: (other_unit.id, False)},
        units={UNIT.id: WS.id, other_unit.id: WS.id},
        workspaces={WS.id},
    )
    svc = AuthorityService(store, statements, grants, topology)
    await _person(store, OPERATOR)
    await _person(store, PERSON)
    await _seed(
        statements,
        svc,
        Statement(
            Identity(OPERATOR),
            Action.MANAGE_GRANTS,
            ResourceAddress(ResourceKind.UNIT, other_unit.id),
            Effect.ALLOW,
            authored(),
        ),
    )
    outcome = await svc.apply(
        Operation(
            operation_id="op-1",
            kind="grant_access",
            actor=Actor(kind=ActorKind.OPERATOR, person_id=OPERATOR, scope=other_unit),
            target=Target(kind=TargetKind.SCOPE, scope=ROOM),
            payload=AccessChange(
                effect=Effect.ALLOW,
                subject=Identity(PERSON),
                actions=frozenset({Action.SPEAK}),
            ),
            observed_revisions={"authority": "0"},
        )
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert "manage_grants" in outcome.detail
    assert (
        await svc.check(scope=other_room, person_id=OPERATOR, permit="manage_grants")
    ).verdict is Verdict.ALLOWED
    assert (
        await svc.check(scope=ROOM, person_id=OPERATOR, permit="manage_grants")
    ).verdict is Verdict.DENIED
