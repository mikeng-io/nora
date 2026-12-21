"""Which rooms name a person, for the document tools, comes from the selected identity
authority: policy.toml under file identity, the managed grants under managed identity."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from nora.app.composition_documents import service
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.documents import RevisionIn
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.obs.metrics import Metrics
from nora.people.app.managed import ManagedServices
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeDocumentStore, FakeMediaObjectStore, FakeRecordStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

ROOM = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room"))
# policy.toml names `generated-file-member`; the managed grants let `generated-granted` view.
POLICY = Policy(conversations=(Conversation(
    platform="signal", ids=frozenset({"generated-room"}),
    persons=frozenset({"generated-file-member"}), unit="generated-unit"),))


async def _managed() -> tuple[ManagedServices, FakeTopologySource, FakeGrantStore]:
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), FakeGrantStore()
    topology = FakeTopologySource(rooms={ROOM.id: ("generated-unit", False)},
                                  units={"generated-unit": "generated-ws"},
                                  workspaces={"generated-ws"})
    services = ManagedServices(bindings, statements, grants, topology,
                               FakeIdentityRegistry(), FakeLinkRequests())
    for person in ("generated-file-member", "generated-granted"):
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
            account=ManagedAccount(f"acct-{person}", person, "signal",
                frozenset({Identifier("signal", "uuid", f"sig-{person}")}), AccountState.BOUND))
    room = await topology.address_of(ROOM)
    assert room is not None
    await statements.change(add=(Statement(
        Identity("generated-granted"), Action.VIEW, room, Effect.ALLOW, authored()),),
        operation_id="generated-view")
    await services.authority.publish()
    return services, topology, grants


async def _reads(services: ManagedServices, access) -> dict[str, str]:
    store = FakeDocumentStore()
    document_id = uuid4()
    await store.create(
        document_id=document_id, platform="signal", conversation_id="generated-room",
        created_by="generated-author", revision=RevisionIn(
            title="t", spec={"version": 1}, text="t", sha256="a" * 64, media=(),
            written_by="tag:1"))
    wired = service(
        POLICY, FakeRecordStore(),
        SimpleNamespace(store=SimpleNamespace(context_window=10),
                        documents=SimpleNamespace(public_url="", enabled=True)),
        lambda: None, None, None, True, store, FakeMediaObjectStore(), Metrics(),
        Persons(by_person={}, index={}), None,
        SimpleNamespace(get_execution_options=lambda: {"item_registration": SimpleNamespace(
            scope=SimpleNamespace(room_unit=lambda _platform, _room: None))}),
        access=access, managed=services,
    )
    return {
        person: (await wired.document_service.read(
            platform="signal", conversation_id="generated-room",
            document_id=document_id, person_id=person)).status
        for person in ("generated-file-member", "generated-granted")
    }


async def test_managed_identity_names_rooms_from_the_grants_not_policy_toml():
    services, _, _ = await _managed()

    assert await _reads(services, services.access) == {
        "generated-file-member": "refused", "generated-granted": "ok"}


async def test_file_identity_names_rooms_from_policy_toml():
    services, _, _ = await _managed()
    file_access = SimpleNamespace(is_file_backend=True)

    assert await _reads(services, file_access) == {
        "generated-file-member": "ok", "generated-granted": "refused"}


@pytest.mark.parametrize("down", ["topology", "grants"])
async def test_managed_room_naming_that_cannot_be_asked_is_unavailable(down):
    services, topology, grants = await _managed()
    if down == "topology":
        topology.down = True
    else:
        grants.down = True

    assert set((await _reads(services, services.access)).values()) == {"unavailable"}
