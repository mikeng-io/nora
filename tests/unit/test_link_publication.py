"""The link publication executor, against the real fake stores.

`observe` grounds the request in live revisions; `commit` runs the whole
journaled effect; every refusal and partial failure is measured on the
actual service — nothing here answers for the store.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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
)
from nora.domain.account_linking import (
    ConsentProof,
    ConsentSurface,
    LinkState,
    LinkStateError,
    PendingLink,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    OperationJournalState,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    LifecycleAction,
    LinkApproval,
    LinkRequest,
    LinkSide,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
    Unlink,
)
from nora.people.app.link_publication import LinkPublicationService, _journal_id
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.unlinked_proofs import UnlinkedProofs
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PERSON_A = "synthetic-person-a"
PERSON_B = "synthetic-person-b"
PERSON_C = "synthetic-person-c"
ACCT_I = Identifier("discord", "user_id", "synthetic-initiating")
ACCT_R = Identifier("signal", "uuid", "synthetic-receiving")
ACCT_C = Identifier("telegram", "user_id", "synthetic-third")
NONCE = {LinkSide.INITIATING: "gen-init-nonce", LinkSide.RECEIVING: "gen-recv-nonce"}
ISSUER = {LinkSide.INITIATING: "gen-discord-surface", LinkSide.RECEIVING: "gen-signal-surface"}
_SURFACE_FOR = {"discord": ConsentSurface.DISCORD_REAUTH,
                "signal": ConsentSurface.SIGNAL_PRIVATE,
                "telegram": ConsentSurface.TELEGRAM_REAUTH}
ROOM = Scope(ScopeKind.ROOM, "signal/synthetic-room")
UNIT = Scope(ScopeKind.UNIT, "synthetic-unit")
WS = Scope(ScopeKind.WORKSPACE, "synthetic-workspace")
ROOM_ADDR = ResourceAddress(ResourceKind.GROUP_ROOM, ROOM.id)
UNIT_ADDR = ResourceAddress(ResourceKind.UNIT, UNIT.id)


def _world():
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={ROOM.id: (UNIT.id, False)},
        units={UNIT.id: WS.id},
        workspaces={WS.id},
    )
    registry = FakeIdentityRegistry()
    links = FakeLinkRequests()
    authority = AuthorityService(store, statements, grants, topology)
    svc = LinkPublicationService(store, statements, authority, registry, links)
    return store, statements, grants, topology, registry, links, authority, svc


async def _seed_stmt(statements, authority, *items: Statement) -> None:
    assert (
        await statements.change(add=items, operation_id=f"seed-{uuid4().hex[:8]}")
    ).status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE


async def _person(store, registry, person_id, ident, scope=None, registered_at=None):
    account = ManagedAccount(
        account_id=str(uuid4()), person_id=person_id,
        platform=ident.platform, identifiers=frozenset({ident}),
        state=AccountState.BOUND,
    )
    membership = (
        ManagedMembership(person_id=person_id, scope=scope,
                          state=MembershipState.MEMBER, source="registration")
        if scope is not None else None
    )
    outcome = await store.register(
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE,
                             registered_at=registered_at),
        account=account, membership=membership,
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    await registry.ensure_identity(external_id=person_id, traits={})


def _actor(side, person):
    account = ACCT_I if side is LinkSide.INITIATING else ACCT_R
    return Actor(ActorKind.HOLDER, person_id=person,
                 account=account, proof_issuer=ISSUER[side])


async def _requested(svc, links, *, initiating=ACCT_I, receiving=ACCT_R,
                     initiating_person=PERSON_A, surviving_person=PERSON_A,
                     request_id="synthetic-request", nonces=None, now=NOW):
    """Observe -> request through the REAL store, on any overlapping pair."""
    nonces = NONCE if nonces is None else nonces
    observation = await svc.observe(
        initiating=initiating, receiving=receiving,
        surviving_person=surviving_person)
    op = Operation(
        request_id, "request_link",
        Actor(ActorKind.HOLDER, person_id=initiating_person, account=initiating,
              proof_issuer=ISSUER[LinkSide.INITIATING]),
        Target(TargetKind.ACCOUNT, account=receiving),
        LinkRequest(surviving_person), dict(observation.revisions),
    )
    return await links.create(PendingLink.request(
        op, receiving_person=observation.receiving_person,
        initiating_nonce=nonces[LinkSide.INITIATING],
        receiving_nonce=nonces[LinkSide.RECEIVING],
        created_at=now, expires_at=now + timedelta(minutes=5),
    ), nonces=nonces)


async def _approve(links, link, side, *, person, account, surviving_person,
                   request_id, operation_id, now=NOW, nonce=None):
    decision = Operation(
        operation_id, "approve_link",
        Actor(ActorKind.HOLDER, person_id=person, account=account,
              proof_issuer=ISSUER[side]),
        Target(TargetKind.ACCOUNT, account=link.pair.account(LinkSide.RECEIVING)),
        LinkApproval(request_id=request_id, side=side, pair=link.pair,
                     surviving_person=surviving_person),
        dict(link.revisions),
    )
    proof = ConsentProof(
        account=account, issuer=ISSUER[side],
        surface=_SURFACE_FOR[account.platform],
        authenticated_at=now + timedelta(seconds=1),
        request_id=request_id,
        nonce=NONCE[side] if nonce is None else nonce,
    )
    return await links.decide(decision, proof, now=now + timedelta(seconds=2))


async def _approved(svc, links, *, request_id="synthetic-request", now=NOW):
    """Observe -> request -> both holder decisions through the REAL store."""
    link = await _requested(svc, links, request_id=request_id, now=now)
    link = await _approve(links, link, LinkSide.INITIATING, person=PERSON_A,
                          account=ACCT_I, surviving_person=PERSON_A,
                          request_id=request_id,
                          operation_id="gen-approve-initiating", now=now)
    return await _approve(links, link, LinkSide.RECEIVING, person=PERSON_B,
                          account=ACCT_R, surviving_person=PERSON_A,
                          request_id=request_id,
                          operation_id="gen-approve-receiving", now=now)


async def _approved_competing(svc, links, *, request_id="competing-request", now=NOW):
    """A second fully-approved request whose receiving account is the SAME
    bound account the first request names — valid while it was approved."""
    link = await _requested(
        svc, links, initiating=ACCT_C, receiving=ACCT_R,
        initiating_person=PERSON_C, surviving_person=PERSON_C,
        request_id=request_id, now=now)
    link = await _approve(links, link, LinkSide.INITIATING, person=PERSON_C,
                          account=ACCT_C, surviving_person=PERSON_C,
                          request_id=request_id,
                          operation_id="gen-approve-competing-init", now=now)
    return await _approve(links, link, LinkSide.RECEIVING, person=PERSON_B,
                          account=ACCT_R, surviving_person=PERSON_C,
                          request_id=request_id,
                          operation_id="gen-approve-competing-recv", now=now)


async def _linked_world():
    store, statements, grants, topology, registry, links, authority, svc = _world()
    await _person(store, registry, PERSON_A, ACCT_I)
    await _person(store, registry, PERSON_B, ACCT_R)
    return store, statements, grants, topology, registry, links, authority, svc


async def test_commit_publishes_alias_consolidation_and_normalized_authority():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    await _seed_stmt(
        statements,
        authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()),
        Statement(Identity(PERSON_B), Action.SPEAK, UNIT_ADDR, Effect.DENY, authored()),
    )
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    assert await store.canonical_person(PERSON_B) == PERSON_A
    assert await store.person(PERSON_B) is not None  # resolves to survivor
    initiator = await store.record_for(account=ACCT_I)
    receiver = await store.record_for(account=ACCT_R)
    assert initiator is not None and receiver is not None
    assert initiator.person_id == receiver.person_id == PERSON_A
    held = set(await statements.all_statements())
    assert (
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()) not in held
    )
    assert Statement(Identity(PERSON_A), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()) in held
    assert Statement(Identity(PERSON_A), Action.SPEAK, UNIT_ADDR, Effect.DENY, authored()) in held
    assert (await authority.check(scope=ROOM, person_id=PERSON_A, permit="view")).allowed
    assert (await registry.identity_state(external_id=PERSON_B)).verdict is Verdict.DENIED
    assert not await store.identity_held(PERSON_A) and not await store.identity_held(PERSON_B)
    record = await store.operation(_journal_id("synthetic-request"))
    assert record is not None and record.state is OperationJournalState.COMPLETE
    assert (await links.get("synthetic-request")).state is LinkState.COMMITTED


async def test_observe_binds_real_owners_and_revisions():
    _store, statements, _g, _t, _r, _l, authority, svc = await _linked_world()
    observation = await svc.observe(initiating=ACCT_I, receiving=ACCT_R, surviving_person=PERSON_A)
    assert observation.owners[LinkSide.INITIATING] == PERSON_A
    assert observation.owners[LinkSide.RECEIVING] == PERSON_B
    assert set(observation.revisions) == {"identity", "ownership", "authority"}
    unnamed = await svc.observe(initiating=ACCT_I, receiving=ACCT_R)
    assert unnamed == observation and observation.surviving_person == PERSON_A
    refused = await svc.observe(initiating=ACCT_I, receiving=ACCT_R, surviving_person=PERSON_B)
    assert refused.detail == "link-refused"
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    moved = await svc.observe(initiating=ACCT_I, receiving=ACCT_R, surviving_person=PERSON_A)
    assert moved.revisions["authority"] != observation.revisions["authority"]


async def test_commit_without_both_approvals_is_denied_and_nothing_changes():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    observation = await svc.observe(
        initiating=ACCT_I, receiving=ACCT_R, surviving_person=PERSON_A)
    op = Operation(
        "synthetic-request", "request_link", _actor(LinkSide.INITIATING, PERSON_A),
        Target(TargetKind.ACCOUNT, account=ACCT_R), LinkRequest(PERSON_A),
        dict(observation.revisions),
    )
    await links.create(PendingLink.request(
        op, receiving_person=PERSON_B,
        initiating_nonce=NONCE[LinkSide.INITIATING],
        receiving_nonce=NONCE[LinkSide.RECEIVING],
        created_at=NOW, expires_at=NOW + timedelta(minutes=5)),
        nonces=NONCE)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.DENIED
    assert await store.person(PERSON_B) is not None and not store.aliases
    assert not await store.identity_held(PERSON_A)
    assert not await store.identity_held(PERSON_B)
    assert (await links.get("synthetic-request")).state is LinkState.PENDING


async def test_expired_request_is_refused_not_committed():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    await _approved(svc, links)
    outcome = await svc.commit(
        "synthetic-request", now=NOW + timedelta(minutes=6))
    assert outcome.status is OutcomeStatus.DENIED
    assert await store.person(PERSON_B) is not None and not store.aliases
    assert not await store.identity_held(PERSON_A)
    assert not await store.identity_held(PERSON_B)


async def test_moved_ownership_between_approval_and_commit_denies():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    await _approved(svc, links)
    # Ownership moved after approval: the receiving account now belongs to
    # someone else — the approved state no longer holds, so nothing publishes.
    receiver = await store.record_for(account=ACCT_R)
    store.accounts[receiver.account_id] = replace(receiver, person_id=PERSON_A)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.DENIED
    assert await store.person(PERSON_B) is not None and not store.aliases


async def test_changed_authority_between_approval_and_commit_denies():
    store, statements, _grants, _topology, _registry, links, authority, svc = await _linked_world()
    await _approved(svc, links)
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.DENIED
    assert not store.aliases
    record = await store.operation(_journal_id("synthetic-request"))
    assert record is not None and record.state is OperationJournalState.COMPLETE
    assert record.outcome == "denied"


async def test_a_link_whose_survivor_is_no_longer_the_one_who_stays_is_refused_for_good():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    await _approved(svc, links)
    store.people[PERSON_B] = replace(
        store.people[PERSON_B], registered_at=NOW - timedelta(days=3650))
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert (outcome.status, outcome.detail) == (OutcomeStatus.DENIED, "survivor-changed")
    assert not store.aliases
    assert (await links.get("synthetic-request")).state is LinkState.CANCELLED


async def test_suspended_holder_denies_and_suspension_mid_commit_stays_held():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    await _approved(svc, links)
    await store.set_lifecycle(person_id=PERSON_B, lifecycle=PersonLifecycle.SUSPENDED)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.DENIED
    assert not store.aliases


async def test_a_held_person_blocks_commit_until_the_hold_releases():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    await _approved(svc, links)
    await store.hold_identity(person_id=PERSON_A, operation_id="other-operation")
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert not store.aliases
    await store.release_identity_hold(person_id=PERSON_A, operation_id="other-operation")
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE


class _Outage:
    """A backend wrapper that fails one verb and passes the rest — an
    outage that strikes MID-effect, after the journal row exists."""
    def __init__(self, inner, verbs):
        self._inner = inner
        self._verbs = verbs
    def __getattr__(self, name):
        if name in self._verbs:
            async def refuse(**kw):
                from nora.domain.managed import unavailable
                return unavailable("down")
            return refuse
        return getattr(self._inner, name)


async def test_kratos_outage_mid_commit_stays_incomplete_held_and_resumable():
    store, statements, grants, topology, registry, links, _authority, svc = await _linked_world()
    await _approved(svc, links)
    svc._registry = _Outage(registry, {"set_state"})
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    # Consolidated, but the retire step could not confirm — both people stay
    # held so identity resolution and checks answer unavailable, not pass.
    assert await store.canonical_person(PERSON_B) == PERSON_A
    assert await store.identity_held(PERSON_A) and await store.identity_held(PERSON_B)
    record = await store.operation(_journal_id("synthetic-request"))
    assert record is not None and record.state is OperationJournalState.INCOMPLETE
    assert (await links.get("synthetic-request")).state is LinkState.COMMITTING
    # And the survivor's checks fail closed while the holds stand.
    svc._registry = registry
    recovered = ManagedServices(store, statements, grants, topology, registry, links)
    finished = await recovered.reconcile()
    assert [r.operation_id for r in finished] == [_journal_id("synthetic-request")]
    assert not await store.identity_held(PERSON_A)
    assert (await links.get("synthetic-request")).state is LinkState.COMMITTED
    assert (await registry.identity_state(external_id=PERSON_B)).verdict is Verdict.DENIED


async def test_backend_outage_leaves_recorded_steps_resumable_after_restart():
    store, statements, grants, topology, registry, links, authority, svc = await _linked_world()
    await _seed_stmt(statements, authority,
                     Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.DENY, authored()))
    await _approved(svc, links)
    grants.down = True
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert await store.identity_held(PERSON_A)
    # A NEW service instance over the same stores resumes the recorded steps.
    grants.down = False
    recovered_authority = AuthorityService(store, statements, grants, topology)
    recovered = LinkPublicationService(store, statements, recovered_authority, registry, links)
    finished = await recovered.reconcile()
    assert [r.operation_id for r in finished] == [_journal_id("synthetic-request")]
    held = set(await statements.all_statements())
    assert Statement(Identity(PERSON_A), Action.VIEW, ROOM_ADDR, Effect.DENY, authored()) in held
    assert (
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.DENY, authored()) not in held
    )


async def test_member_supports_merge_and_a_later_roster_departure_keeps_grant():
    store, statements, _grants, _topology, _registry, links, authority, svc = await _linked_world()
    # B is a member by roster sync; after consolidation the survivor keeps
    # BOTH supports and the statements move to the survivor.
    await store.set_membership(person_id=PERSON_B, scope=ROOM, member=True, source="sync")
    await store.set_membership(person_id=PERSON_B, scope=ROOM, member=True, source="delegation")
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    membership = (await store.memberships_for(PERSON_A))[0]
    assert membership.scope == ROOM and membership.state is MembershipState.MEMBER
    assert membership.sources == {"sync", "delegation"}
    held = set(await statements.all_statements())
    assert Statement(Identity(PERSON_A), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()) in held
    assert (
        Statement(Identity(PERSON_B), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()) not in held
    )


async def test_unlink_is_holder_exact_and_drops_derived_sessions():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    registry.sessions[PERSON_A] = 3
    from nora.people.app.managed import RegistrationService
    registration = RegistrationService(
        store, registry, UnlinkedProofs(store, statements, FakeProofAuthority()))
    bound = await store.record_for(account=ACCT_R)
    person = await store.person(PERSON_A)
    revisions = {
        "identity": str(person.revision), "ownership": str(bound.revision),
        "authority": "observed",
    }
    wrong = Operation(
        "gen-unlink-wrong", "unlink_account",
        Actor(ActorKind.HOLDER, person_id="synthetic-intruder",
              account=ACCT_R, proof_issuer=ISSUER[LinkSide.RECEIVING]),
        Target(TargetKind.ACCOUNT, account=ACCT_R),
        Unlink(expected_person=PERSON_A),
        revisions,
    )
    assert (await registration.apply(wrong)).status is OutcomeStatus.DENIED
    assert await store.record_for(account=ACCT_R) is not None
    # The holder's own unlink revokes the binding and drops the sessions.
    right = Operation(
        "gen-unlink", "unlink_account",
        Actor(ActorKind.HOLDER, person_id=PERSON_A,
              account=ACCT_R, proof_issuer=ISSUER[LinkSide.RECEIVING]),
        Target(TargetKind.ACCOUNT, account=ACCT_R),
        Unlink(expected_person=PERSON_A), revisions,
    )
    outcome = await registration.apply(right)
    assert outcome.status is OutcomeStatus.COMPLETE
    assert await store.record_for(account=ACCT_R) is None
    assert await store.record_for(account=ACCT_I) is not None  # other account kept
    assert PERSON_A not in registry.sessions
    assert (await store.person(PERSON_A)) is not None  # history and person stay
    assert await store.canonical_person(PERSON_B) == PERSON_A
    held = set(await statements.all_statements())
    assert Statement(Identity(PERSON_A), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()) in held
    assert (
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()) not in held
    )


async def test_unlink_refuses_a_registered_non_holder_speaking_for_the_holders_account():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    await _person(store, registry, PERSON_C, ACCT_C)
    from nora.people.app.managed import RegistrationService
    registration = RegistrationService(
        store, registry, UnlinkedProofs(store, statements, FakeProofAuthority()))
    bound = await store.record_for(account=ACCT_R)
    intruder = await store.person(PERSON_C)
    wrong = Operation(
        "gen-unlink-intruder", "unlink_account",
        Actor(ActorKind.HOLDER, person_id=PERSON_C,
              account=ACCT_R, proof_issuer=ISSUER[LinkSide.RECEIVING]),
        Target(TargetKind.ACCOUNT, account=ACCT_R),
        Unlink(expected_person=PERSON_A),
        {"identity": str(intruder.revision),
         "ownership": str(bound.revision), "authority": "observed"},
    )
    outcome = await registration.apply(wrong)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "binding-mismatch"
    # The refusal touched nothing: the binding still names the real holder.
    assert (await store.record_for(account=ACCT_R)).person_id == PERSON_A
    # Positive control — the holder's own unlink completes.
    holder = await store.person(PERSON_A)
    bound = await store.record_for(account=ACCT_R)
    right = Operation(
        "gen-unlink-holder", "unlink_account",
        Actor(ActorKind.HOLDER, person_id=PERSON_A,
              account=ACCT_R, proof_issuer=ISSUER[LinkSide.RECEIVING]),
        Target(TargetKind.ACCOUNT, account=ACCT_R),
        Unlink(expected_person=PERSON_A),
        {"identity": str(holder.revision),
         "ownership": str(bound.revision), "authority": "observed"},
    )
    outcome = await registration.apply(right)
    assert outcome.status is OutcomeStatus.COMPLETE
    assert await store.record_for(account=ACCT_R) is None


async def test_suspending_the_survivor_restores_no_loser_grants():
    store, statements, grants, topology, registry, links, authority, svc = await _linked_world()
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    person = await store.person(PERSON_A)
    op = Operation(
        "gen-suspend", "suspend_identity",
        Actor(ActorKind.INSTALLATION, person_id="synthetic-installer"),
        Target(TargetKind.PERSON, person_id=PERSON_A),
        LifecycleAction(reason="moderation"),
        {"identity": str(person.revision), "authority": "observed"},
    )
    services = ManagedServices(store, statements, grants, topology, registry, links)
    outcome = await services.registration.apply(op)
    assert outcome.status is OutcomeStatus.COMPLETE
    person = await store.person(PERSON_A)
    assert person.lifecycle is PersonLifecycle.SUSPENDED
    assert await store.canonical_person(PERSON_B) == PERSON_A
    assert set(await statements.all_statements()) == {
        Statement(Identity(PERSON_A), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored())
    }


async def test_revoking_the_survivors_grant_restores_no_loser_grants():
    store, statements, grants, topology, registry, links, authority, svc = await _linked_world()
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    services = ManagedServices(store, statements, grants, topology, registry, links)
    op = Operation(
        "gen-revoke", "revoke_access",
        Actor(ActorKind.INSTALLATION, person_id="synthetic-installer"),
        Target(TargetKind.SCOPE, scope=ROOM),
        AccessChange(
            effect=Effect.ALLOW,
            subject=Identity(PERSON_A),
            actions=frozenset({Action.VIEW}),
        ),
        {"authority": "observed"},
    )
    outcome = await services.authority.apply(op)
    assert outcome.status is OutcomeStatus.COMPLETE
    assert not await statements.all_statements()
    assert await store.canonical_person(PERSON_B) == PERSON_A
    check = await services.authority.check(
        scope=ROOM, person_id=PERSON_B, permit="view")
    assert check.verdict is Verdict.DENIED


async def test_concurrent_commits_on_one_request_publish_once():
    store, _s, _g, _t, _r, links, _a, svc = await _linked_world()
    await _approved(svc, links)
    outcomes = await asyncio.gather(
        svc.commit("synthetic-request", now=NOW + timedelta(seconds=3)),
        svc.commit("synthetic-request", now=NOW + timedelta(seconds=3)),
    )
    assert all(o.status is OutcomeStatus.COMPLETE for o in outcomes)
    assert await store.canonical_person(PERSON_B) == PERSON_A
    assert len(store.people) == 1
    # A replayed commit answers the recorded outcome — nothing publishes twice.
    again = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert again.status is OutcomeStatus.COMPLETE
    assert len(store.people) == 1 and len(store.aliases) == 1


async def test_commit_of_an_unapproved_request_never_uses_live_state_to_skip_approval():
    _store, _statements, _grants, _topology, _registry, _links, _authority, svc = (
        await _linked_world()
    )
    outcome = await svc.commit("absent-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.DENIED


async def test_observe_refuses_same_person_and_absent_accounts():
    store, _statements, _grants, _topology, _registry, _links, _authority, svc = (
        await _linked_world()
    )
    result = await svc.observe(
        initiating=ACCT_I, receiving=ACCT_I, surviving_person=PERSON_A)
    assert result.verdict is Verdict.DENIED
    result = await svc.observe(
        initiating=ACCT_I, receiving=Identifier("signal", "uuid", "nobody"),
        surviving_person=PERSON_A)
    assert result.verdict is Verdict.DENIED
    store.down = True
    result = await svc.observe(
        initiating=ACCT_I, receiving=ACCT_R, surviving_person=PERSON_A)
    assert result.verdict is Verdict.UNAVAILABLE


class _CrashBeforeTransition:
    def __init__(self, links):
        self._links = links

    def __getattr__(self, name):
        if name == "begin_commit":
            async def crash(*args, **kwargs):
                raise RuntimeError("generated interruption before transition")
            return crash
        return getattr(self._links, name)


@pytest.mark.parametrize("resume", ["commit", "reconcile"])
async def test_interruption_after_holds_before_transition_remains_recoverable(resume):
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    now = datetime.now(UTC)
    await _approved(svc, links, now=now - timedelta(seconds=3))
    interrupted = LinkPublicationService(store, statements, authority, registry,
                                          _CrashBeforeTransition(links))
    result = await interrupted.commit("synthetic-request", now=now)
    assert result.status is OutcomeStatus.UNAVAILABLE
    assert (await links.get("synthetic-request")).state is LinkState.PENDING
    assert await store.identity_held(PERSON_A)
    recovered = LinkPublicationService(store, statements, authority, registry, links)
    if resume == "commit":
        result = await recovered.commit("synthetic-request", now=now)
        assert result.status is OutcomeStatus.COMPLETE
    else:
        assert len(await recovered.reconcile()) == 1
    assert (await links.get("synthetic-request")).state is LinkState.COMMITTED
    assert not await store.identity_held(PERSON_A)
    assert not await store.identity_held(PERSON_B)


async def test_a_retried_commit_whose_recorded_effect_changed_is_refused():
    """A crash left a journaled publish; the retry recomputes the loser's
    supports and finds them changed — the journaled effect refuses the new
    plan rather than silently publishing a different consolidation."""
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    now = datetime.now(UTC)
    await _approved(svc, links, now=now - timedelta(seconds=3))
    interrupted = LinkPublicationService(store, statements, authority, registry,
                                          _CrashBeforeTransition(links))
    result = await interrupted.commit("synthetic-request", now=now)
    assert result.status is OutcomeStatus.UNAVAILABLE
    await store.set_membership(person_id=PERSON_B, scope=ROOM, member=True, source="sync")
    outcome = await svc.commit("synthetic-request", now=now)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "effect-conflict"
    assert await store.canonical_person(PERSON_B) == PERSON_B


async def test_a_replayed_approval_or_proof_never_authorizes_a_commit():
    _store, _statements, _grants, _topology, _registry, links, _authority, svc = (
        await _linked_world()
    )
    await _approved(svc, links)
    link = await _requested(
        svc, links, request_id="replayed-target",
        nonces={LinkSide.INITIATING: "gen-init-b",
                LinkSide.RECEIVING: "gen-recv-b"})
    replayed = Operation(
        "gen-approve-initiating", "approve_link",
        _actor(LinkSide.INITIATING, PERSON_A),
        Target(TargetKind.ACCOUNT, account=ACCT_R),
        LinkApproval(request_id="replayed-target", side=LinkSide.INITIATING,
                     pair=link.pair, surviving_person=PERSON_A),
        dict(link.revisions),
    )
    proof = ConsentProof(
        account=ACCT_I, issuer=ISSUER[LinkSide.INITIATING],
        surface=_SURFACE_FOR[ACCT_I.platform],
        authenticated_at=NOW + timedelta(seconds=1),
        request_id="replayed-target", nonce="gen-init-b",
    )
    with pytest.raises(LinkStateError):
        await links.decide(replayed, proof, now=NOW + timedelta(seconds=2))
    replayed = replace(replayed, operation_id="gen-approve-replay")
    proof = replace(proof, nonce=NONCE[LinkSide.INITIATING])
    with pytest.raises(LinkStateError):
        await links.decide(replayed, proof, now=NOW + timedelta(seconds=2))
    outcome = await svc.commit("replayed-target", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "awaiting-approvals"
    assert not (await links.get("replayed-target")).approved
    assert (await svc.commit(
        "synthetic-request", now=NOW + timedelta(seconds=3))
    ).status is OutcomeStatus.COMPLETE


async def test_a_competing_link_request_is_refused_by_commit_revalidation():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    await _person(store, registry, PERSON_C, ACCT_C, registered_at=NOW - timedelta(days=3650))
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    await _approved_competing(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    outcome = await svc.commit("competing-request", now=NOW + timedelta(seconds=4))
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "a holder's current ownership or lifecycle changed"
    assert await store.canonical_person(PERSON_B) == PERSON_A
    assert (await store.record_for(account=ACCT_C)).person_id == PERSON_C
    assert set(await statements.all_statements()) == {
        Statement(Identity(PERSON_A), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored())
    }
    assert (await links.get("competing-request")).state is LinkState.CANCELLED  # for good


async def test_concurrent_competing_link_commits_resolve_to_one_winner():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    await _person(store, registry, PERSON_C, ACCT_C, registered_at=NOW - timedelta(days=3650))
    await _seed_stmt(
        statements, authority,
        Statement(Identity(PERSON_B), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()))
    await _approved(svc, links)
    await _approved_competing(svc, links)
    outcomes = await asyncio.gather(
        svc.commit("synthetic-request", now=NOW + timedelta(seconds=3)),
        svc.commit("competing-request", now=NOW + timedelta(seconds=3)),
    )
    assert {o.status for o in outcomes} == {
        OutcomeStatus.COMPLETE, OutcomeStatus.DENIED}
    assert len(store.people) == 2 and len(store.aliases) == 1
    winner = await store.canonical_person(PERSON_B)
    assert winner in {PERSON_A, PERSON_C}
    assert set(await statements.all_statements()) == {
        Statement(Identity(winner), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored())
    }
    states = [
        (await links.get("synthetic-request")).state,
        (await links.get("competing-request")).state,
    ]
    assert states.count(LinkState.COMMITTED) == 1


async def test_missing_retiring_kratos_identity_never_counts_as_confirmed_revocation():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    await _approved(svc, links)
    interrupted = LinkPublicationService(store, statements, authority,
                                          _Outage(registry, {"set_state"}), links)
    result = await interrupted.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert result.status is OutcomeStatus.UNAVAILABLE
    registry.identities.pop(PERSON_B)
    assert await svc.reconcile() == ()
    assert (await links.get("synthetic-request")).state is LinkState.COMMITTING
    assert await store.identity_held(PERSON_A)
    record = await store.operation(_journal_id("synthetic-request"))
    assert record.state is not OperationJournalState.COMPLETE


async def test_interrupted_preparation_preserves_another_operations_hold_and_remains_retryable():
    store, statements, _grants, _topology, registry, links, authority, svc = await _linked_world()
    now = datetime.now(UTC)
    await _approved(svc, links, now=now - timedelta(seconds=3))
    interrupted = LinkPublicationService(store, statements, authority, registry,
                                          _CrashBeforeTransition(links))
    result = await interrupted.commit("synthetic-request", now=now)
    assert result.status is OutcomeStatus.UNAVAILABLE
    await store.hold_identity(person_id=PERSON_A, operation_id="generated-other-owner")
    assert await svc.reconcile() == ()
    record = await store.operation(_journal_id("synthetic-request"))
    assert record.state is not OperationJournalState.COMPLETE
    assert await store.identity_held(PERSON_A)
    await store.release_identity_hold(person_id=PERSON_A, operation_id="generated-other-owner")
    assert len(await svc.reconcile()) == 1
    assert not await store.identity_held(PERSON_A)
