"""A nickname in one scope on real PostgreSQL: it persists beside the person's own name, and one
that was cut off is finished by a service started afterwards on the same database."""

from dataclasses import replace
from uuid import uuid4

import pytest

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import (
    Actor,
    ActorKind,
    Operation,
    ProfileEdit,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.app.managed import ManagedServices
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)

PERSON = "generated-person-sql"
ACCT = Identifier("discord", "user_id", "generated-account-sql")
ACCOUNT_ID = str(uuid4())
NEW_NAME = "Generated Sql Name"
OLDER_NAME = "Generated Sql Original"


@pytest.fixture
def database(clean_pg_url):
    return clean_pg_url


@pytest.fixture
async def store(database):
    engine = create_sql_engine(database)
    try:
        yield SqlBindingStore(engine)
    finally:
        await engine.dispose()


async def _enroll(store, registry):
    outcome = await store.register(
        person=ManagedPerson(PERSON, PersonLifecycle.ACTIVE,
                             display_name=OLDER_NAME),
        account=ManagedAccount(ACCOUNT_ID, PERSON, "discord",
                               frozenset({ACCT}), AccountState.BOUND))
    assert outcome.status is OutcomeStatus.COMPLETE
    outcome, kratos_identity_id = await registry.ensure_identity(
        external_id=PERSON)
    assert outcome.status is OutcomeStatus.COMPLETE
    await store.correlate_kratos(person_id=PERSON, kratos_identity_id=kratos_identity_id)


ROOM = Scope(ScopeKind.ROOM, "generated-sql-room")
OPERATOR = "generated-sql-operator"
OP_ACCT = Identifier("discord", "user_id", "generated-operator-sql")
NICK = "Generated Sql Nickname"


def _scoped_services(store, registry, grants=None):
    return ManagedServices(
        store, SqlStatementRecord(store._engine), grants or FakeGrantStore(),
        FakeTopologySource(rooms={ROOM.id: ("generated-sql-unit", False)},
                           units={"generated-sql-unit"}),
        registry, FakeLinkRequests())


async def _enroll_operator(store, services):
    outcome = await store.register(
        person=ManagedPerson(OPERATOR, PersonLifecycle.ACTIVE),
        account=ManagedAccount(str(uuid4()), OPERATOR, "discord",
                               frozenset({OP_ACCT}), AccountState.BOUND))
    assert outcome.status is OutcomeStatus.COMPLETE
    addr = await services.topology.address_of(ROOM)
    assert addr is not None
    await services.statements.change(
        add=(Statement(Identity(OPERATOR), Action.MANAGE_MEMBERS, addr, Effect.ALLOW, authored()),),
        operation_id="seed-sql-op",
    )
    await services.authority.publish()


def _profile_op(revision, op_id="generated-sql-op-3", *, nickname=NICK,
                scope=ROOM):
    return Operation(
        operation_id=op_id, kind="update_profile",
        actor=Actor(ActorKind.OPERATOR, person_id=OPERATOR, scope=scope),
        target=Target(TargetKind.PERSON, person_id=PERSON),
        payload=ProfileEdit(nickname=nickname, scope=scope),
        observed_revisions={"identity": revision, "authority": "a"})


async def test_a_scoped_nickname_persists_without_touching_the_global_name(
    store,
):
    registry = FakeIdentityRegistry()
    grants = FakeGrantStore()
    services = _scoped_services(store, registry, grants)
    await _enroll(store, registry)
    await _enroll_operator(store, services)

    person = await store.person(PERSON)
    outcome = await services.scoped_profile.apply(
        _profile_op(str(person.revision)))
    assert outcome.status is OutcomeStatus.COMPLETE

    # The row is (canonical person, exact scope); the person's own name stays as it was.
    assert await store.scoped_name_for(person_id=PERSON, scope=ROOM) == NICK
    assert await store.scoped_name_for(
        person_id=PERSON,
        scope=Scope(ScopeKind.UNIT, "generated-sql-unit")) is None
    person = await store.person(PERSON)
    assert person is not None and person.display_name == OLDER_NAME
    ref = await services.access.person_ref(PERSON, scope=ROOM)
    assert ref is not None and ref.name == NICK
    record = await store.operation("generated-sql-op-3")
    assert record is not None
    assert record.state is OperationJournalState.COMPLETE


async def test_a_reconstructed_service_resumes_the_journaled_scoped_edit(
    store, database
):
    registry = FakeIdentityRegistry()
    grants = FakeGrantStore()
    flaky = _scoped_services(_FailOnceScopedStore(store._engine), registry, grants)
    await _enroll(store, registry)
    await _enroll_operator(store, flaky)

    person = await store.person(PERSON)
    outcome = await flaky.scoped_profile.apply(_profile_op(str(person.revision)))
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    record = await store.operation("generated-sql-op-3")
    assert record is not None
    assert record.state is not OperationJournalState.COMPLETE
    assert await store.scoped_name_for(person_id=PERSON, scope=ROOM) is None

    # A "restarted" service — new engine, same database — finishes the
    # journaled nickname, nothing else.
    engine2 = create_sql_engine(database)
    try:
        recovered = _scoped_services(
            SqlBindingStore(engine2), registry, grants)
        finished = await recovered.scoped_profile.reconcile()
    finally:
        await engine2.dispose()
    assert [row.operation_id for row in finished] == ["generated-sql-op-3"]
    assert await store.scoped_name_for(person_id=PERSON, scope=ROOM) == NICK
    person = await store.person(PERSON)
    assert person is not None and person.display_name == OLDER_NAME
    record = await store.operation("generated-sql-op-3")
    assert record.state is OperationJournalState.COMPLETE


class _FailOnceScopedStore(SqlBindingStore):
    def __init__(self, engine):
        super().__init__(engine)
        self.fail_write = True

    async def set_scoped_name(self, **kwargs):
        if self.fail_write:
            self.fail_write = False
            raise RuntimeError("generated scoped write outage")
        return await super().set_scoped_name(**kwargs)


async def test_sql_restart_does_not_retarget_a_pending_former_person_edit(store, database):
    registry = FakeIdentityRegistry()
    grants = FakeGrantStore()
    services = _scoped_services(_FailOnceScopedStore(store._engine), registry, grants)
    await _enroll(store, registry)
    await _enroll_operator(store, services)
    person = await store.person(PERSON)
    pending = await services.scoped_profile.apply(_profile_op(str(person.revision)))
    assert pending.status is OutcomeStatus.UNAVAILABLE
    survivor = "generated-sql-survivor"
    await store.register(person=ManagedPerson(survivor, PersonLifecycle.ACTIVE),
        account=ManagedAccount(str(uuid4()), survivor, "discord", frozenset({
            Identifier("discord", "user_id", "generated-survivor-account")}), AccountState.BOUND))
    merged = await store.consolidate(survivor=survivor, former=PERSON)
    assert merged.status is OutcomeStatus.COMPLETE
    current = await store.person(survivor)
    newer = replace(_profile_op(
        str(current.revision), "generated-sql-newer", nickname="Generated Newer"),
        target=Target(TargetKind.PERSON, person_id=survivor))
    active = _scoped_services(store, registry, grants)
    assert (await active.scoped_profile.apply(newer)).status is OutcomeStatus.COMPLETE
    engine2 = create_sql_engine(database)
    try:
        recovered = _scoped_services(SqlBindingStore(engine2), registry, grants)
        finished = await recovered.scoped_profile.reconcile()
    finally:
        await engine2.dispose()
    assert await store.scoped_name_for(person_id=survivor, scope=ROOM) == "Generated Newer"
    assert finished == ()
    record = await store.operation("generated-sql-op-3")
    assert record.outcome == "denied" and record.detail == "profile-target-changed"
