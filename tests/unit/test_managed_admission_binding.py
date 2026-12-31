"""The admission's invocation binding — one immutable captured effect and
completed replay as a checked historical receipt, on the managed fakes."""

import copy
from dataclasses import replace
from types import MappingProxyType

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
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.people.app.managed_admission import (
    IMPORT_KIND,
    FileAdmission,
    prepare,
)
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import FakeAdmissionKratos, FakeAdmissionProbe
from tests.unit.test_managed_admission import _sources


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


async def test_a_completed_replay_is_a_historical_receipt_with_no_effects(
    tmp_path, graph,
):
    store, statements, _grants, registry, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    outcome = await admission.apply_prepared(prepared)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    recorded = store.operations[prepared.import_id]

    await store.set_lifecycle(person_id="ada", lifecycle=PersonLifecycle.SUSPENDED)
    await store.hold_identity(person_id="miles", operation_id="op-9")
    await store.record_operation(OperationRecord(
        "grant-9", "grant_access", OperationJournalState.COMPLETE,
        MappingProxyType({}), snapshot=MappingProxyType({"kind": "grant_access"})))
    await store.set_display_name(person_id="miles", display_name="Changed Later")
    room_a = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-a"))
    await statements.change(
        add=(Statement(Identity("late-joiner"), Action.SPEAK, room_a, Effect.ALLOW, authored()),),
        operation_id="late-op",
    )
    before = (
        dict(store.people), dict(store.accounts), set(store.owners),
        dict(store.aliases), dict(store.memberships), dict(store.supports),
        set(store.identity_holds), dict(store.operations),
        set(statements.statements), copy.deepcopy(registry.identities),
    )
    receipt = await admission.apply_prepared(prepared)
    assert receipt.status is OutcomeStatus.COMPLETE
    assert receipt.detail == recorded.detail
    assert (
        dict(store.people), dict(store.accounts), set(store.owners),
        dict(store.aliases), dict(store.memberships), dict(store.supports),
        set(store.identity_holds), dict(store.operations),
        set(statements.statements), registry.identities,
    ) == before
    assessed = await admission.assess_prepared(prepared)
    assert assessed.status is OutcomeStatus.COMPLETE
    assert assessed.detail == recorded.detail


@pytest.mark.parametrize("journal_state", [
    OperationJournalState.COMPLETE, OperationJournalState.INCOMPLETE,
])
async def test_the_same_import_id_with_a_different_snapshot_refuses(
    tmp_path, graph, journal_state,
):
    store, statements, _grants, registry, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    tampered = MappingProxyType(dict(prepared.snapshot, effect_sha256="0" * 64))
    store.operations[prepared.import_id] = OperationRecord(
        operation_id=prepared.import_id, kind=IMPORT_KIND, state=journal_state,
        steps=MappingProxyType({}), outcome="complete", detail="older-run",
        snapshot=tampered)
    for attempt in (admission.apply_prepared, admission.assess_prepared):
        outcome = await attempt(prepared)
        assert outcome.status is OutcomeStatus.DENIED
        assert outcome.detail == "effect-conflict"
    assert not store.people and not store.accounts and not store.identity_holds
    assert not registry.identities and not statements.statements
    assert store.operations[prepared.import_id].snapshot == tampered
    store.operations[prepared.import_id] = OperationRecord(
        operation_id=prepared.import_id, kind=IMPORT_KIND,
        state=OperationJournalState.COMPLETE, steps=MappingProxyType({}),
        outcome="complete", detail="recorded-result",
        snapshot=prepared.snapshot)
    receipt = await admission.apply_prepared(prepared)
    assert receipt.status is OutcomeStatus.COMPLETE
    assert receipt.detail == "recorded-result"
    assert not store.people and not store.identity_holds and not registry.identities


async def test_the_same_import_id_with_a_foreign_kind_refuses(tmp_path, graph):
    store, _, _, registry, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    store.operations[prepared.import_id] = OperationRecord(
        operation_id=prepared.import_id, kind="grant_access",
        state=OperationJournalState.COMPLETE, steps=MappingProxyType({}),
        snapshot=prepared.snapshot)
    outcome = await admission.apply_prepared(prepared)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "effect-conflict"
    assert not store.people and not store.identity_holds and not registry.identities


class _PhantomJournal(FakeAdmissionProbe):
    """The claim read sees a journal row the bindings read cannot return —
    an inconsistent journal is unavailable, never a guessed replay."""

    def __init__(self, store, operation_id):
        super().__init__(store)
        self._operation_id = operation_id

    async def facts(self):
        facts = await super().facts()
        return replace(facts, operations=facts.operations | {
            (self._operation_id, IMPORT_KIND,
             OperationJournalState.COMPLETE.value)})


async def test_a_journal_row_the_store_cannot_read_back_is_unavailable(tmp_path):
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore(statements)
    registry = FakeIdentityRegistry()
    identity_path, policy_path = _sources(tmp_path)
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=_PhantomJournal(store, prepared.import_id),
    )
    outcome = await admission.apply_prepared(prepared)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert outcome.detail == "journal-missing"
    assessed = await admission.assess_prepared(prepared)
    assert assessed.status is OutcomeStatus.UNAVAILABLE
    assert not store.people and not store.identity_holds and not registry.identities


async def test_a_journal_read_failure_is_unavailable(tmp_path, graph):
    store, _, _, _, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    store.down = True
    outcome = await admission.apply_prepared(prepared)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert outcome.detail == "store-failure"


@pytest.mark.parametrize("outcome", [None, "", "not-an-outcome"])
async def test_a_completed_record_without_an_explicit_valid_outcome_is_unavailable(
    tmp_path, graph, outcome,
):
    store, _, _, _, admission = graph
    prepared = prepare(*_sources(tmp_path))
    assert not isinstance(prepared, Outcome)
    store.operations[prepared.import_id] = OperationRecord(
        prepared.import_id, IMPORT_KIND, OperationJournalState.COMPLETE,
        MappingProxyType({}), outcome=outcome, snapshot=prepared.snapshot)
    for attempt in (admission.apply_prepared, admission.assess_prepared):
        result = await attempt(prepared)
        assert result.status is OutcomeStatus.UNAVAILABLE
        assert result.detail == "receipt-unconfirmed"
    store.operations[prepared.import_id] = replace(
        store.operations[prepared.import_id], outcome="complete")
    assert (await admission.apply_prepared(prepared)).status is OutcomeStatus.COMPLETE


async def test_capture_cannot_be_rewritten_through_nested_views_or_loader_indexes(tmp_path, graph):
    store, _, _, _, admission = graph
    prepared = prepare(*_sources(tmp_path))
    assert not isinstance(prepared, Outcome)
    expected = copy.deepcopy(dict(prepared.snapshot))
    view = prepared.snapshot
    view["counts"]["people"] = 999
    view["sources"]["identity_toml"] = "changed-after-capture"
    view["people"].append("injected-person")
    assert prepared.snapshot == expected
    for index, key, value in (
        (prepared.persons.by_person, "injected-person", prepared.persons.by_person["miles"]),
        (prepared.policy._by_id, ("signal", "generated-room-a"), None),
        (prepared.persons._subject_aliases, "miles_old", "ada"),
    ):
        refused = False
        try:
            index[key] = value
        except TypeError:
            refused = True
        assert refused, "captured loader index accepted a mutation"
    result = await admission.apply_prepared(prepared)
    assert result.status is OutcomeStatus.COMPLETE, result.detail
    assert store.operations[prepared.import_id].snapshot == expected
    assert len(store.people) == expected["counts"]["people"]


async def test_assess_reports_an_unreadable_store_as_unavailable(tmp_path, graph):
    store, _, _, _, admission = graph
    prepared = prepare(*_sources(tmp_path))
    assert not isinstance(prepared, Outcome)
    store.down = True
    result = await admission.assess_prepared(prepared)
    assert result.status is OutcomeStatus.UNAVAILABLE
    assert result.detail == "store-failure"
    store.down = False
    assert (await admission.assess_prepared(prepared)).status is OutcomeStatus.COMPLETE


class _UnreadableTarget(FakeAdmissionProbe):
    async def facts(self):
        raise RuntimeError("current target inventory is unavailable")


async def test_an_exact_receipt_does_not_require_the_current_target_inventory(tmp_path, graph):
    store, _statements, grants, registry, admission = graph
    prepared = prepare(*_sources(tmp_path))
    assert not isinstance(prepared, Outcome)
    assert (await admission.apply_prepared(prepared)).status is OutcomeStatus.COMPLETE
    record = store.operations[prepared.import_id]
    replay = replace(admission, probe=_UnreadableTarget(store))
    grants.down = True
    registry.down = True
    for attempt in (replay.apply_prepared, replay.assess_prepared):
        result = await attempt(prepared)
        assert result.status is OutcomeStatus.COMPLETE
        assert result.detail == record.detail
    assert store.operations[prepared.import_id] is record
