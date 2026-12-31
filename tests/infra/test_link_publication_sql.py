"""Real PostgreSQL proves the consolidation is atomic, durable and
restart-resumable — the same executor the unit suite drives on fakes runs
here against `SqlBindingStore`/`SqlLinkRequests`, with a fake only for the
sign-in service, which does not exist in this checkout.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.account_linking import ConsentProof, ConsentSurface, LinkState, PendingLink
from nora.domain.authentication import AccountAuthentication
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
    Actor,
    ActorKind,
    LinkApproval,
    LinkRequest,
    LinkSide,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.domain.resource_registry import room_address
from nora.infra.sql.account_links import SqlLinkRequests
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import AccountSessions
from nora.people.app.link_publication import LinkPublicationService, _journal_id
from nora.people.app.managed_authority import AuthorityService
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeIdentityRegistry,
    FakeTopologySource,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PERSON_A = "synthetic-person-a"
PERSON_B = "synthetic-person-b"
ACCT_I = Identifier("discord", "user_id", "synthetic-initiating")
ACCT_R = Identifier("signal", "uuid", "synthetic-receiving")
NONCE = {LinkSide.INITIATING: "gen-init-nonce", LinkSide.RECEIVING: "gen-recv-nonce"}
ISSUER = {LinkSide.INITIATING: "gen-discord-surface", LinkSide.RECEIVING: "gen-signal-surface"}
SURFACE = {LinkSide.INITIATING: ConsentSurface.DISCORD_REAUTH,
           LinkSide.RECEIVING: ConsentSurface.SIGNAL_PRIVATE}
ROOM = Scope(ScopeKind.ROOM, "signal/synthetic-room")
UNIT = Scope(ScopeKind.UNIT, "synthetic-unit")


@pytest.fixture
def database(clean_pg_url):
    return clean_pg_url


@pytest.fixture
async def store(database):
    engine = create_sql_engine(database)
    try:
        yield SqlBindingStore(engine), SqlLinkRequests(engine), engine
    finally:
        await engine.dispose()


async def _person(store, registry, person_id, ident, scope=None):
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
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE),
        account=account, membership=membership,
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    await registry.ensure_identity(external_id=person_id)


def _actor(side, person):
    return Actor(ActorKind.HOLDER, person_id=person,
                 account=ACCT_I if side is LinkSide.INITIATING else ACCT_R,
                 proof_issuer=ISSUER[side])


async def _approved(svc, links):
    observation = await svc.observe(
        initiating=ACCT_I, receiving=ACCT_R, surviving_person=PERSON_A)
    op = Operation(
        "synthetic-request", "request_link", _actor(LinkSide.INITIATING, PERSON_A),
        Target(TargetKind.ACCOUNT, account=ACCT_R), LinkRequest(PERSON_A),
        dict(observation.revisions),
    )
    link = await links.create(PendingLink.request(
        op, receiving_person=observation.receiving_person,
        initiating_nonce=NONCE[LinkSide.INITIATING],
        receiving_nonce=NONCE[LinkSide.RECEIVING],
        created_at=NOW, expires_at=NOW + timedelta(minutes=5)), nonces=NONCE)
    for side, person in ((LinkSide.INITIATING, PERSON_A), (LinkSide.RECEIVING, PERSON_B)):
        decision = Operation(
            f"gen-approve-{side.value}", "approve_link", _actor(side, person),
            Target(TargetKind.ACCOUNT, account=ACCT_R),
            LinkApproval(request_id="synthetic-request", side=side,
                         pair=link.pair, surviving_person=PERSON_A),
            dict(link.revisions),
        )
        proof = ConsentProof(
            account=ACCT_I if side is LinkSide.INITIATING else ACCT_R,
            issuer=ISSUER[side], surface=SURFACE[side],
            authenticated_at=NOW + timedelta(seconds=1),
            request_id="synthetic-request", nonce=NONCE[side],
        )
        link = await links.decide(decision, proof, now=NOW + timedelta(seconds=2))
    return link


async def _world(store_tuple):
    store, links, engine = store_tuple
    statements = SqlStatementRecord(engine)
    grants = FakeGrantStore(statements)
    topology = FakeTopologySource(
        rooms={ROOM.id: (UNIT.id, False)}, units={UNIT.id},
    )
    authority = AuthorityService(store, statements, grants, topology)
    registry = FakeIdentityRegistry()
    svc = LinkPublicationService(store, statements, registry, links)
    await _person(store, registry, PERSON_A, ACCT_I)
    await _person(store, registry, PERSON_B, ACCT_R)
    return store, statements, grants, authority, topology, registry, links, svc, engine


async def test_sql_consolidation_is_atomic_alias_and_support_merging(store):
    store, statements, _grants, authority, topology, _registry, links, svc, engine = (
        await _world(store)
    )
    await store.set_membership(person_id=PERSON_B, scope=ROOM, member=True, source="sync")
    room_addr = await topology.address_of(ROOM)
    assert room_addr is not None
    await statements.change(
        add=(
            Statement(Identity(PERSON_B), Action.SPEAK, room_addr, Effect.ALLOW, authored()),
            Statement(Identity(PERSON_B), Action.VIEW, room_addr, Effect.ALLOW, authored()),
        ),
        operation_id="seed-person-b",
    )
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    # A fresh engine reads back exactly what committed.
    other = create_sql_engine(engine.url.render_as_string(hide_password=False))
    try:
        readback = SqlBindingStore(other)
        assert await readback.canonical_person(PERSON_B) == PERSON_A
        survivor = await readback.person(PERSON_A)
        assert survivor is not None
        receiver = await readback.record_for(account=ACCT_R)
        assert receiver is not None and receiver.person_id == PERSON_A
        memberships = await readback.memberships_for(PERSON_A)
        room = {m for m in memberships if m.scope == ROOM}
        assert {frozenset(m.sources) for m in room} == {frozenset({"sync"})}
        assert await readback.memberships_for(PERSON_B) == memberships
        recorded = await SqlStatementRecord(other).all_statements()
        assert (
            Statement(Identity(PERSON_A), Action.SPEAK, room_addr, Effect.ALLOW, authored())
            in recorded
        )
        assert (
            Statement(Identity(PERSON_A), Action.VIEW, room_addr, Effect.ALLOW, authored())
            in recorded
        )
        assert not any(st.subject == Identity(PERSON_B) for st in recorded)
    finally:
        await other.dispose()
    assert (await authority.check(scope=ROOM, person_id=PERSON_A, permit=Action.SPEAK)).allowed
    assert (await authority.check(scope=ROOM, person_id=PERSON_A, permit=Action.VIEW)).allowed


async def test_a_place_that_waits_for_the_former_person_waits_for_the_survivor(store):
    *_, links, svc, engine = await _world(store)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "WITH asked AS (INSERT INTO managed_operation (operation_id, kind, state) "
            "VALUES ('added', 'add_resource', 'complete') RETURNING id) "
            "INSERT INTO resource (kind, state, waiting_since, waiting_for_id, operation_id) "
            "SELECT 'room', 'waiting', now(), p.id, asked.id FROM asked, managed_person p "
            "WHERE p.person_id = :person"), {"person": PERSON_B})
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    async with engine.connect() as conn:
        assert (await conn.scalars(sa.text(
            "SELECT person_id FROM resource JOIN managed_person p ON p.id = waiting_for_id"
        ))).all() == [PERSON_A]


async def test_sql_restart_resumes_the_incomplete_commit_under_new_engines(store):
    store, _statements, _grants, _authority, _topology, registry, links, svc, engine = (
        await _world(store)
    )
    await _approved(svc, links)
    # Kill the effect mid-flight: consolidate done, Kratos unreachable.
    class _DeadRegistry:
        def __init__(self, inner):
            self._inner = inner
        def __getattr__(self, name):
            return getattr(self._inner, name)
        async def drop_sessions(self, **kw):
            from nora.domain.managed import unavailable
            return unavailable("kratos-down")
    svc._registry = _DeadRegistry(registry)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert await store.identity_held(PERSON_A) and await store.identity_held(PERSON_B)
    # A wholly new stack — the restart case — resumes and finishes.
    new_engine = create_sql_engine(engine.url.render_as_string(hide_password=False))
    try:
        new_store = SqlBindingStore(new_engine)
        new_statements = SqlStatementRecord(new_engine)
        new_links = SqlLinkRequests(new_engine)
        recovered = LinkPublicationService(
            new_store, new_statements, registry, new_links
        )
        finished = await recovered.reconcile()
        assert [r.operation_id for r in finished] == [_journal_id("synthetic-request")]
        assert not await new_store.identity_held(PERSON_A)
        assert (await new_links.get("synthetic-request")).state is LinkState.COMMITTED
        assert await new_store.canonical_person(PERSON_B) == PERSON_A
    finally:
        await new_engine.dispose()


async def test_sql_concurrent_link_attempts_serialize_on_one_winner(store):
    store, _st, _g, _a, _topology, _registry, links, svc, engine = await _world(store)
    await _approved(svc, links)
    import asyncio
    outcomes = await asyncio.gather(
        svc.commit("synthetic-request", now=NOW + timedelta(seconds=3)),
        svc.commit("synthetic-request", now=NOW + timedelta(seconds=3)),
        svc.commit("synthetic-request", now=NOW + timedelta(seconds=3)),
    )
    assert all(o.status is OutcomeStatus.COMPLETE for o in outcomes)
    async with engine.connect() as connection:
        persons = await connection.scalar(sa.text(
            "SELECT count(*) FROM managed_person"))
        aliases = await connection.scalar(sa.text(
            "SELECT count(*) FROM managed_alias"))
    assert persons == 1 and aliases == 1


async def test_sql_supports_survive_consolidation_for_both_people(store):
    store, _st, _g, _a, _topology, _registry, links, svc, _engine = await _world(store)
    # BOTH people independently support the same room membership.
    await store.set_membership(person_id=PERSON_A, scope=ROOM, member=True, source="delegation")
    await store.set_membership(person_id=PERSON_B, scope=ROOM, member=True, source="sync")
    await _approved(svc, links)
    outcome = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    merged = {m for m in await store.memberships_for(PERSON_A) if m.scope == ROOM}
    assert len(merged) == 1
    assert merged.pop().sources == {"delegation", "sync"}
    # A roster sync that forgets the room retracts ONLY its own support.
    outcome = await store.drop_membership_support(
        person_id=PERSON_A, scope=ROOM, source="sync")
    assert outcome.status is OutcomeStatus.COMPLETE
    remaining = {m for m in await store.memberships_for(PERSON_A) if m.scope == ROOM}
    assert remaining.pop().state is MembershipState.MEMBER
    # And retracting the last support takes the standing down.
    await store.drop_membership_support(person_id=PERSON_A, scope=ROOM, source="delegation")
    assert {m for m in await store.memberships_for(PERSON_A)
            if m.scope == ROOM}.pop().state is MembershipState.LEFT


async def test_publication_invalidates_sessions_without_refreshing_login_replays(store):
    bindings, _, _, _, _, _, links, publication, engine = await _world(store)
    await _approved(publication, links)
    sessions = AccountSessions(bindings)
    signed_in = []
    retained = []
    for account, method in ((ACCT_I, "discord_oauth"), (ACCT_R, "signal_code")):
        proof = AccountAuthentication("generated-gateway", str(uuid4()), account, method,
                                      "generated-provider", NOW, "sign_in", None)
        result = await sessions.check(proof)
        assert result.verdict is Verdict.ALLOWED
        signed_in.append(proof)
        retained.append(replace(proof, purpose="session", binding=result.principal.binding))
    outcome = await publication.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert outcome.status is OutcomeStatus.COMPLETE
    # Independent SQL reader and session service see the committed revisions.
    other = create_sql_engine(engine.url.render_as_string(hide_password=False))
    try:
        recovered = AccountSessions(SqlBindingStore(other))
        for old_session, replay in zip(retained, signed_in, strict=True):
            assert (await recovered.check(old_session)).verdict is Verdict.DENIED
            assert (await recovered.check(replay)).verdict is Verdict.DENIED
        fresh = replace(signed_in[1], session_id=str(uuid4()))
        result = await recovered.check(fresh)
        assert result.verdict is Verdict.ALLOWED
        assert result.principal.binding.person_id == PERSON_A
    finally:
        await other.dispose()


@pytest.mark.parametrize("half", ["first", "last"])
async def test_each_half_of_a_link_is_on_record_as_a_whole_or_not_at_all(store, monkeypatch, half):
    """Its last write fails: the statements of the first half, the journal's end of the second."""
    store, statements, _g, _a, _topology, _registry, links, svc, _engine = await _world(store)
    await statements.change(add=(Statement(
        Identity(PERSON_B), Action.VIEW, room_address("signal", "generated"), Effect.ALLOW,
        authored()),), operation_id="held-by-the-other")
    await _approved(svc, links)
    before = await statements.all_statements()

    async def lost(*_args, **_kw):
        raise ConnectionError("the last write of the change")

    with monkeypatch.context() as broken:
        if half == "first":
            broken.setattr(statements, "change", lost)
        else:
            whole = store.update_operation

            async def ends(record):
                if record.state is OperationJournalState.COMPLETE:
                    raise ConnectionError("the last write of the change")
                return await whole(record)

            broken.setattr(store, "update_operation", ends)
        failed = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=3))
    assert failed.status is not OutcomeStatus.COMPLETE
    held = [await store.identity_held(who) for who in (PERSON_A, PERSON_B)]
    state = (await links.get("synthetic-request")).state
    owner = await store.canonical_person(PERSON_B)
    if half == "first":
        assert (held, state, owner) == ([False, False], LinkState.PENDING, PERSON_B)
        assert await statements.all_statements() == before
        assert await store.operation(_journal_id("synthetic-request")) is None
    else:
        assert (held, state, owner) == ([True, True], LinkState.COMMITTING, PERSON_A)

    done = await svc.commit("synthetic-request", now=NOW + timedelta(seconds=4))
    assert done.status is OutcomeStatus.COMPLETE
    assert {one.subject for one in await statements.all_statements()} == {Identity(PERSON_A)}
    assert not await store.identity_held(PERSON_A)
