"""The durable publication boundaries — an admitted person is held from
its first commit, a proven-complete journal releases all and only its
own holds, and an interrupted or older-sequencing import re-protects
before it publishes more — on the managed fakes."""

from types import MappingProxyType

import pytest

from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.people.app.managed_admission import (
    IMPORT_KIND,
    FileAdmission,
    _account_id,
    prepare,
)
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import FakeAdmissionKratos, FakeAdmissionProbe
from tests.unit.test_managed_admission import _NoWrites, _sources


@pytest.fixture
def graph():
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore(statements)
    registry = FakeIdentityRegistry()
    return store, statements, grants, registry, FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )


async def test_a_failed_protected_publication_leaves_no_part_of_the_person(
    tmp_path, graph,
):
    store, statements, _, registry, _ = graph
    probe = FakeAdmissionProbe(store, statements)
    probe.fail_hold = True
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=FakeGrantStore(statements),
        kratos=FakeAdmissionKratos(registry.identities),
        probe=probe,
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert not store.people and not store.accounts and not store.owners
    assert not store.identity_holds
    journal = next(iter(store.operations.values()))
    assert journal.state is not OperationJournalState.COMPLETE
    probe.fail_hold = False
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    assert len(store.accounts) == 4 and not store.identity_holds


async def test_a_resume_reprotects_its_owned_rows_before_publishing_more(
    tmp_path,
):
    store = FakeBindingStore()
    statements = _NoWrites()
    registry = FakeIdentityRegistry()
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=FakeGrantStore(statements),
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )
    identity_path, policy_path = _sources(tmp_path)
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    for person_id, plan_people in prepared.people.items():
        person = ManagedPerson(
            person_id=person_id, lifecycle=PersonLifecycle.ACTIVE,
            display_name=plan_people.display_name)
        store.social[person_id] = plan_people.social
        if not prepared.accounts[person_id]:
            store.people[person_id] = person
        for account in prepared.accounts[person_id]:
            await store.register(
                person=person,
                account=ManagedAccount(
                    account_id=_account_id(person_id, account),
                    person_id=person_id, platform=account.platform,
                    identifiers=account.identifiers,
                    state=AccountState.BOUND, label=account.label))
    store.operations[prepared.import_id] = OperationRecord(
        operation_id=prepared.import_id, kind=IMPORT_KIND,
        state=OperationJournalState.INCOMPLETE,
        steps=MappingProxyType({
            "people": "done", "holds": "pending", "identities": "pending",
            "aliases": "pending", "memberships": "pending",
            "authority": "pending", "readback": "pending",
        }),
        snapshot=prepared.snapshot,
    )
    assert not store.identity_holds
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert registry.identities
    assert all([
        await store.identity_held(pid) for pid in ("miles", "ada", "listed_only")
    ])
    statements.writes_ok = True
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    assert len(store.accounts) == 4 and not store.identity_holds


async def test_completion_commits_the_journal_and_own_release_together(
    tmp_path, graph,
):
    store, statements, _, registry, _ = graph
    probe = FakeAdmissionProbe(store, statements)
    probe.fail_finish = True
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=FakeGrantStore(statements),
        kratos=FakeAdmissionKratos(registry.identities),
        probe=probe,
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    journal = next(iter(store.operations.values()))
    assert journal.state is not OperationJournalState.COMPLETE
    assert all([
        await store.identity_held(pid) for pid in ("miles", "ada", "listed_only")
    ])
    probe.fail_finish = False
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    journal = next(iter(store.operations.values()))
    assert journal.state is OperationJournalState.COMPLETE
    assert journal.outcome == "complete"
    assert not store.identity_holds


class _DropJournal(FakeAdmissionProbe):
    async def complete_import(self, record, *, person_ids):
        self._store.operations.pop(record.operation_id, None)
        return await super().complete_import(record, person_ids=person_ids)


async def test_a_journal_the_completion_cannot_land_is_never_complete(
    tmp_path, graph,
):
    store, statements, _, registry, _ = graph
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=FakeGrantStore(statements),
        kratos=FakeAdmissionKratos(registry.identities),
        probe=_DropJournal(store, statements),
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "absent-operation"
    assert all([
        await store.identity_held(pid) for pid in ("miles", "ada", "listed_only")
    ])


class _ForeignHoldAtCompletion(FakeAdmissionProbe):
    async def complete_import(self, record, *, person_ids):
        self._store.identity_holds.add(("miles", "foreign-operation"))
        return await super().complete_import(record, person_ids=person_ids)


async def test_completion_releases_only_this_imports_holds(tmp_path, graph):
    store, statements, grants, registry, _ = graph
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=_ForeignHoldAtCompletion(store, statements),
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    journal = next(iter(store.operations.values()))
    assert journal.state is OperationJournalState.COMPLETE
    assert store.identity_holds == {("miles", "foreign-operation")}
    assert await store.identity_held("miles")
    assert not await store.identity_held("ada")


async def test_retry_reasserts_done_holds_after_a_partial_legacy_release(tmp_path):
    store, statements = FakeBindingStore(), _NoWrites()
    kratos = FakeAdmissionKratos()
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=FakeGrantStore(statements),
        kratos=kratos,
        probe=FakeAdmissionProbe(store, statements),
    )
    identity, policy = _sources(tmp_path)
    first = await admission.apply(identity, policy)
    assert first.status is OutcomeStatus.UNAVAILABLE
    record = next(iter(store.operations.values()))
    assert record.steps["holds"] == "done"
    await store.release_identity_hold(person_id="miles", operation_id=record.operation_id)
    assert not await store.identity_held("miles")
    second = await admission.apply(identity, policy)
    assert second.status is OutcomeStatus.UNAVAILABLE
    assert await store.identity_held("miles")
    statements.writes_ok = True
    assert (await admission.apply(identity, policy)).status is OutcomeStatus.COMPLETE
    assert not store.identity_holds
