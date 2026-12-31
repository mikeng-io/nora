"""The initial file-to-managed admission — planning, the claim probe,
journaled resume and the fail-closed read-back, on the managed fakes."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from types import MappingProxyType

import pytest

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    Question,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
    evaluate,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import (
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    allowed,
    room_scope_id,
    unavailable,
)
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.domain.resource_registry import unit_address
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_admission import (
    IMPORT_KIND,
    FileAdmission,
    PreparedImport,
    plan,
    prepare,
)
from nora.persons import load_persons
from nora.policy import load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import FakeAdmissionKratos, FakeAdmissionProbe

IDENTITY = """\
[persons.miles]
name = "Miles"
aliases = ["generated-nick"]
former_person_ids = ["miles_old"]
social = false

[[persons.miles.signal]]
phone = "+85200000001"
uuid = "{signal_uuid}"
label = "personal"

[[persons.miles.signal]]
phone = "+85200000002"
label = "business"

[[persons.miles.telegram]]
user_id = "800001"
username = "miles_tg"

[persons.ada]
name = "Ada"

[[persons.ada.signal]]
phone = "+85200000003"
""".format(signal_uuid=str(uuid.uuid5(uuid.NAMESPACE_DNS, "nora-test-signal")))

POLICY = """\
default = "deny"

[[conversations]]
platform = "signal"
id = "generated-room-a"
unit = "family"
label = "Room A"
persons = ["miles"]

[[conversations]]
platform = "signal"
id = "generated-room-b"
unit = "work"
label = "Room B"
persons = ["miles", "ada", "listed_only"]

[[conversations]]
platform = "discord"
id = "generated-g1/c1"
unit = "family"
label = "Room C"
persons = ["ada", "listed_only"]

[units.family]
primary = true

[units.work]
"""


ONLY_PRIVATE = '[units.alone]\nprimary = true\n[dm]\npersons = ["ada"]\n'


def _sources(tmp_path, identity=IDENTITY, policy=POLICY):
    identity_path = tmp_path / "identity.toml"
    policy_path = tmp_path / "policy.toml"
    identity_path.write_text(identity)
    policy_path.write_text(policy)
    return identity_path, policy_path


@pytest.fixture
def graph():
    store = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    registry = FakeIdentityRegistry()
    return store, statements, grants, registry, FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )


def test_plan_counts_the_exact_effect(tmp_path):
    identity_path, policy_path = _sources(tmp_path)
    result = plan(identity_path, policy_path)
    assert not result.refused
    assert result.import_id.startswith("file-admission:")
    assert dict(result.counts) == {
        "people": 3, "accounts": 4, "identifiers": 5, "aliases": 1,
        "memberships": 6, "statements": 12, "room_scopes": 3, "containment": 5,
    }
    again = plan(identity_path, policy_path)
    assert again.import_id == result.import_id


def test_a_policy_with_only_private_chats_is_prepared_for_import(tmp_path):
    prepared = prepare(*_sources(tmp_path, policy=ONLY_PRIVATE))
    assert isinstance(prepared, PreparedImport), prepared
    assert prepared.policy.named_units() == {"alone"} and prepared.policy.rooms() == ()
    assert [(row.subject, row.action, row.resource) for row in prepared.statements] == [
        (Identity("ada"), Action.DIRECT, unit_address("alone"))]


async def test_admission_imports_guild_open_room_dm_and_admin_with_matching_answers(
    tmp_path, graph
):
    _store, statements, grants, _registry, admission = graph
    rich = (
        POLICY.replace('persons = ["miles", "ada", "listed_only"]', 'persons = "*"')
        + '\n[[conversations]]\nplatform = "discord"\n'
        'guild = "100000000000000203"\nunit = "family"\n'
        'label = "Guild"\npersons = ["ada"]\n'
        '\n[dm]\npersons = ["miles"]\n'
        '\n[admin]\npersons = ["ada"]\n'
    )
    identity_path, policy_path = _sources(tmp_path, policy=rich)
    planned = plan(identity_path, policy_path)
    assert not planned.refused
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    policy = load_policy(policy_path)
    assert set(await statements.all_statements()) == set(policy.statements)
    senders: list[Identity | None] = [
        None, Identity("miles"), Identity("ada"), Identity("miles_old"), Identity("stranger")
    ]
    questions = [
        Question(sender=s, suspended=False, action=a, resource=r.address)
        for s in senders
        for r in policy.registry.registered()
        for a in Action
    ]
    answers = await grants.ask(questions, policy.registry)
    for q, actual in zip(questions, answers, strict=True):
        expected = evaluate(q, policy.statements, policy.registry)
        assert (actual.verdict is Verdict.ALLOWED) == (expected is ContractVerdict.ALLOWED), q


async def test_a_suspended_person_stays_suspended_through_the_import(tmp_path, graph):
    store, statements, _grants, registry, admission = graph
    identity_path, policy_path = _sources(
        tmp_path, identity=IDENTITY.replace('name = "Ada"', 'name = "Ada"\nsuspended = true'))
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    assert await store.person_lifecycle("ada") is PersonLifecycle.SUSPENDED
    assert await store.person_lifecycle("miles") is PersonLifecycle.ACTIVE
    assert registry.identities["ada"]["state"] == "inactive"
    assert registry.identities["miles"]["state"] == "active"
    assert Identity("ada") in {s.subject for s in await statements.all_statements()}


def test_admission_hashes_the_same_source_bytes_the_loaders_parse(tmp_path):
    identity_path, policy_path = _sources(tmp_path)
    changed = IDENTITY.replace('name = "Miles"', 'name = "Generated Changed"')

    class ChangingPath(type(tmp_path)):
        def read_bytes(self):
            self.write_text(changed)
            return super().read_bytes()

    prepared = prepare(ChangingPath(identity_path), policy_path)
    assert not isinstance(prepared, Outcome)
    source = Path(identity_path).read_bytes()
    assert prepared.snapshot["identity_sha256"] == hashlib.sha256(source).hexdigest()
    expected = "Generated Changed" if source.decode() == changed else "Miles"
    assert prepared.people["miles"].display_name == expected


async def test_admission_retains_authored_sources_for_faithful_export(tmp_path, graph):
    store, _, _, _, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    import_id = plan(identity_path, policy_path).import_id
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE
    identity_path.write_text("changed after import")
    policy_path.write_text("changed after import")
    record = await store.operation(import_id)
    assert record is not None
    assert "sources" in record.snapshot
    assert record.snapshot["sources"] == {"identity_toml": IDENTITY, "policy_toml": POLICY}


def test_plan_refuses_an_invalid_identity_file(tmp_path):
    identity_path, policy_path = _sources(
        tmp_path,
        identity=IDENTITY + '\n[persons.eve]\nname = "Eve"\n'
        '[[persons.eve.signal]]\nphone = "+85200000001"\n',
    )
    result = plan(identity_path, policy_path)
    assert any(r.startswith("invalid-identity-file") for r in result.refused)


async def test_apply_imports_people_accounts_aliases_and_grants(tmp_path, graph):
    store, statements, grants, registry, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail

    bound = await store.account_for("signal", "phone", "+85200000001")
    assert bound is not None and bound.person_id == "miles" and bound.label == "personal"
    second = await store.account_for("signal", "phone", "+85200000002")
    assert second is not None and second.person_id == "miles" and second.label == "business"
    assert len(await store.accounts_for("miles")) == 3
    assert {i.kind for i in bound.identifiers} == {"phone", "uuid"}
    assert await store.canonical_person("miles_old") == "miles"
    only = await store.person("listed_only")
    assert only is not None and not await store.accounts_for("listed_only")
    _, traits = await registry.identity_traits(external_id="miles")
    assert traits == {"display_name": "Miles"}
    assert await store.social_choices(("ada", "miles")) == {"ada": True, "miles": False}

    policy = load_policy(policy_path)
    assert set(await statements.all_statements()) == set(policy.statements)
    room_a = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-a"))
    room_b = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-b"))
    room_c = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("discord", "generated-g1/c1"))
    expected = {
        ("miles", room_a): True, ("miles", room_b): True, ("miles", room_c): False,
        ("ada", room_a): False, ("ada", room_b): True, ("ada", room_c): True,
        ("listed_only", room_a): False, ("listed_only", room_b): True,
        ("listed_only", room_c): True,
    }
    for (person_id, addr), want in expected.items():
        for action in (Action.SPEAK, Action.VIEW):
            verdict = (
                await grants.ask(
                    (Question(Identity(person_id), False, action, addr),),
                    policy.registry,
                )
            )[0]
            assert (verdict.verdict is Verdict.ALLOWED) == want, (person_id, addr, action)
    members = {m.scope: m for m in await store.memberships_for("miles")}
    assert members[Scope(ScopeKind.ROOM, room_a.key)].sources == {"authored"}
    assert not store.identity_holds
    journal = next(iter(store.operations.values()))
    assert journal.state is OperationJournalState.COMPLETE
    assert journal.outcome == "complete"


async def test_apply_refuses_a_target_that_is_not_empty(tmp_path, graph):
    store, _, _, _, admission = graph
    store.people["foreign"] = ManagedPerson(
        person_id="foreign", lifecycle=PersonLifecycle.SUSPENDED
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "foreign-target-state"


async def test_apply_refuses_foreign_access_statements(tmp_path, graph):
    store, statements, _, _, admission = graph
    foreign_stmt = Statement(
        Identity("foreign"),
        Action.SPEAK,
        ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-a")),
        Effect.ALLOW,
        authored(),
    )
    assert (
        await statements.change(add=(foreign_stmt,), operation_id="foreign-op")
    ).status is OutcomeStatus.COMPLETE
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "foreign-target-state"
    assert not store.operations


async def test_apply_refuses_foreign_scoped_names(tmp_path, graph):
    store, _, _, _, admission = graph
    store.scoped_names[("generated-person", Scope(ScopeKind.ROOM, "generated-room"))] = (
        "generated",
        "op-1",
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "foreign-target-state"


async def test_apply_refuses_a_foreign_journal(tmp_path, graph):
    store, _, _, _, admission = graph
    store.operations["other-op"] = OperationRecord(
        "other-op", "grant_access", OperationJournalState.COMPLETE,
        MappingProxyType({}), snapshot=MappingProxyType({}),
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "foreign-journal"


async def test_apply_refuses_a_changed_source_on_retry(tmp_path, graph):
    _, _, _, _, admission = graph
    identity_path, policy_path = _sources(tmp_path)
    first = await admission.apply(identity_path, policy_path)
    assert first.status is OutcomeStatus.COMPLETE
    identity_path.write_text(
        IDENTITY + '\n[persons.eve]\nname = "Eve"\n'
        '[[persons.eve.signal]]\nphone = "+85200000009"\n'
    )
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "different-import"


async def test_apply_refuses_a_kratos_correlation_on_a_fresh_claim(tmp_path, graph):
    store, _, _, registry, admission = graph
    registry.identities["miles"] = {"id": "kratos-foreign", "state": "active", "traits": {}}
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "kratos-correlation-present"
    assert not registry.identities.get("ada")
    assert not store.operations


async def test_removing_an_imported_person_takes_them_off_the_list_under_every_room_id(
    tmp_path, graph,
):
    store, statements, grants, registry, admission = graph
    identity_path, policy_path = _sources(tmp_path, policy=POLICY.replace(
        'id = "generated-room-a"\n', 'id = "generated-room-a"\nalso_ids = ["generated-room-a2"]\n'))
    assert (await admission.apply(identity_path, policy_path)).status is OutcomeStatus.COMPLETE
    policy = load_policy(policy_path)
    services = ManagedServices(
        store, statements, grants, FileTopologySource(policy), registry, FakeLinkRequests())
    room = next(c for c in policy.rooms() if "generated-room-a" in c.ids)
    before = {i: await services.access.room_refs("signal", i) for i in room.ids}
    assert len(before) == 2
    assert all("miles" in {r.person_id for r in refs} for refs in before.values())
    revoked = await services.authority.apply(Operation(
        "generated-revoke", "revoke_access", Actor(ActorKind.INSTALLATION, person_id="local"),
        Target(TargetKind.SCOPE, scope=Scope(
            ScopeKind.ROOM, room_scope_id("signal", "generated-room-a"))),
        AccessChange(Effect.ALLOW, Identity("miles"), frozenset({Action.SPEAK, Action.VIEW})),
        {"authority": "current"}))
    assert revoked.status is OutcomeStatus.COMPLETE, revoked
    for room_id in room.ids:
        refs = await services.access.room_refs("signal", room_id)
        assert "miles" not in {r.person_id for r in refs}


class _NoWrites(FakeGrantStore):
    """Reads answer; `rebuild` reports an outage — the authority step fails mid-journal."""

    def __init__(self) -> None:
        super().__init__()
        self.writes_ok = False

    async def rebuild(self, registry, statements):
        if not self.writes_ok:
            return unavailable("outage")
        return await super().rebuild(registry, statements)


async def test_interrupted_import_resumes_without_duplicate_effects(tmp_path, graph):
    store, statements, _, registry, _ = graph
    grants = _NoWrites()
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )
    identity_path, policy_path = _sources(tmp_path)
    first = await admission.apply(identity_path, policy_path)
    assert first.status is OutcomeStatus.UNAVAILABLE
    journal = next(iter(store.operations.values()))
    assert journal.kind == IMPORT_KIND and journal.state is OperationJournalState.INCOMPLETE
    assert all([await store.identity_held(pid) for pid in ("miles", "ada", "listed_only")])
    people_before = len(store.people)
    grants.writes_ok = True
    restarted = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )
    outcome = await restarted.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    assert len(store.people) == people_before
    assert len(store.accounts) == 4
    assert not store.identity_holds
    replay = await restarted.apply(identity_path, policy_path)
    assert replay.status is OutcomeStatus.COMPLETE
    assert len(store.accounts) == 4


async def test_dependent_access_is_unavailable_until_publication_completes(tmp_path, graph):
    store, statements, _, registry, _ = graph
    grants = _NoWrites()
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )
    identity_path, policy_path = _sources(tmp_path)
    await admission.apply(identity_path, policy_path)
    policy = load_policy(policy_path)
    services = ManagedServices(
        store, statements, grants, FileTopologySource(policy), registry, FakeLinkRequests(),
    )
    held = await services.access.check(
        scope=Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room-a")),
        person_id="miles",
        permit="speak",
    )
    assert held.verdict is Verdict.UNAVAILABLE


class _DropOne(FakeGrantStore):
    """A grant store whose rebuild silently drops one statement — read-back must catch it."""

    async def rebuild(self, registry, statements):
        filtered = [
            s
            for s in statements
            if not (isinstance(s.subject, Identity) and s.subject.id == "ada")
        ]
        return await super().rebuild(registry, filtered)


async def test_readback_fails_closed_on_a_mismatched_verdict(tmp_path, graph):
    store, statements, _, registry, _ = graph
    grants = _DropOne()
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )
    identity_path, policy_path = _sources(tmp_path)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert outcome.detail == "read-back-mismatch"
    journal = next(iter(store.operations.values()))
    assert journal.state is OperationJournalState.INCOMPLETE


async def test_apply_preserves_the_file_predicates_retired_id_semantics(tmp_path, graph):
    """A room listing ONLY a retired id denies the canonical person in file
    mode — `policy.statements` is written as authored, so miles is still denied."""
    _, _, grants, _, admission = graph
    retired_only = POLICY.replace('persons = ["miles"]', 'persons = ["miles_old"]')
    identity_path, policy_path = _sources(tmp_path, policy=retired_only)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    policy = load_policy(policy_path)
    room_a = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-a"))
    room_b = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-b"))
    for action in (Action.SPEAK, Action.VIEW):
        verdict = (
            await grants.ask((Question(Identity("miles"), False, action, room_a),), policy.registry)
        )[0]
        assert verdict.verdict is Verdict.DENIED
    allowed_verdict = (
        await grants.ask(
            (Question(Identity("miles"), False, Action.SPEAK, room_b),), policy.registry
        )
    )[0]
    assert allowed_verdict.verdict is Verdict.ALLOWED


async def test_resulting_verdicts_equal_the_file_predicate_id_by_id(tmp_path, graph):
    store, _statements, grants, _, admission = graph
    retired_mixed = POLICY.replace('persons = ["miles"]', 'persons = ["miles_old", "miles"]')
    identity_path, policy_path = _sources(tmp_path, policy=retired_mixed)
    outcome = await admission.apply(identity_path, policy_path)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome.detail
    persons = load_persons(identity_path)
    policy = load_policy(policy_path)
    for convo in policy.rooms():
        for cid in convo.ids:
            addr = ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id(convo.platform, cid))
            for checked in ("miles", "miles_old", "ada", "listed_only", "unmapped"):
                expected = policy.is_allowed(
                    platform=convo.platform,
                    conversation_id=cid,
                    person_id=persons.subject_id_for(checked),
                )
                canonical = await store.canonical_person(checked) or checked
                for action in (Action.SPEAK, Action.VIEW):
                    verdict = (
                        await grants.ask(
                            (Question(Identity(canonical), False, action, addr),), policy.registry
                        )
                    )[0]
                    assert (verdict.verdict is Verdict.ALLOWED) == expected, (checked, addr, action)


class _OvergrantOutsideFile(FakeGrantStore):
    def __init__(self, leak: str | None) -> None:
        super().__init__()
        self.leak = leak

    async def ask(self, questions, registry):
        answers = list(await super().ask(questions, registry))
        for idx, q in enumerate(questions):
            if q.action is Action.VIEW and (
                (
                    self.leak == "unknown"
                    and isinstance(q.sender, Identity)
                    and q.sender.id.endswith(":unknown")
                )
                or (self.leak == "ancestor" and q.resource.kind is ResourceKind.UNIT)
                or (self.leak == "unresolved" and q.sender is None)
            ):
                answers[idx] = allowed()
        return tuple(answers)


@pytest.mark.parametrize("leak", ["unknown", "ancestor", "unresolved"])
async def test_readback_refuses_access_outside_the_file_predicate(tmp_path, graph, leak):
    store, statements, _, registry, _ = graph
    grants = _OvergrantOutsideFile(leak)
    admission = FileAdmission(
        bindings=store,
        statements=statements,
        grants=grants,
        kratos=FakeAdmissionKratos(registry.identities),
        probe=FakeAdmissionProbe(store, statements),
    )
    identity, policy = _sources(tmp_path)
    outcome = await admission.apply(identity, policy)
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert outcome.detail == "read-back-mismatch"
    assert next(iter(store.operations.values())).state is OperationJournalState.INCOMPLETE
    grants.leak = None
    restored = await admission.apply(identity, policy)
    assert restored.status is OutcomeStatus.COMPLETE, restored.detail
    assert not store.identity_holds


async def test_resume_refuses_foreign_statement_rows(tmp_path, graph):
    store, statements, _grants, registry, admission = graph
    identity, policy = _sources(tmp_path)
    prepared = prepare(identity, policy)
    assert not isinstance(prepared, Outcome)
    await store.record_operation(
        OperationRecord(
            operation_id=prepared.import_id,
            kind=IMPORT_KIND,
            state=OperationJournalState.INCOMPLETE,
            steps=MappingProxyType({}),
            snapshot=prepared.snapshot,
        )
    )
    foreign = Statement(
        Identity("intruder"),
        Action.SPEAK,
        ResourceAddress(ResourceKind.GROUP_ROOM, room_scope_id("signal", "generated-room-a")),
        Effect.ALLOW,
        authored(),
    )
    assert (
        await statements.change(add=(foreign,), operation_id="foreign-op")
    ).status is OutcomeStatus.COMPLETE
    outcome = await admission.apply(identity, policy)
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "foreign-target-state:statement"
    assert not store.people and not registry.identities
