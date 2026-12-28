"""Nora's own services on her doors (`docs/design/api/callers.md`, «Her services» and «Two doors,
one API»): the private door knows each by its credential and lets it reach only what it is
registered for; the public door refuses its credential without passing it on."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

import aiohttp
import pytest
from pydantic import BaseModel, ConfigDict

from nora.app.api import (
    build_private_door,
    build_public_door,
    open_private_door,
    private_routes,
    public_routes,
)
from nora.domain.api import (
    SESSION_COOKIE_NAME,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    ServiceRegistration,
)
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.obs.metrics import Metrics
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute
from nora.web.v1.services import Services, issue_service_credential

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
OP_TOKEN = "synthetic-operator-token-svc-001"  # noqa: S105 — synthetic test fixture
OPERATOR = {"Authorization": f"Bearer {OP_TOKEN}"}
_INSTALLATION = Scope(kind=ScopeKind.INSTALLATION)
BRIDGE_CREDENTIAL, BRIDGE_RECOGNISER = issue_service_credential()
OTHER_CREDENTIAL, OTHER_RECOGNISER = issue_service_credential()
BRIDGE = ServiceRegistration(
    name="example-bridge", contracts=frozenset({ContractName.INTAKE}),
    kinds=frozenset({"intake.note"}), sources=frozenset({"discord"}),
    platform_account="discord:example-account",
)
OTHER = ServiceRegistration(name="example-collector", contracts=frozenset({ContractName.GRAPH}))
AS_BRIDGE = {"Authorization": f"Bearer {BRIDGE_CREDENTIAL}"}


class Item(BaseModel):
    id: str
    read_by: str


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    kind: Literal["note"]


class Seal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    kind: Literal["seal"]


class Done(BaseModel):
    id: str


class Owner:
    """Answers every read and operation, keeping the requests it was given."""

    def __init__(self) -> None:
        self.reads: list[ReadRequest] = []
        self.submitted: list[OperationRequest] = []

    async def list(self, request: ReadRequest) -> Read[Page[Item]]:
        self.reads.append(request)
        who = "-".join(request.caller.actor)
        return Read(outcome=ReadOutcome.OK, payload=Page(items=(Item(id="1", read_by=who),),
                                                         order="id"),
                    observed_at=NOW, source="owner", scope=_INSTALLATION)

    async def submit(self, request: OperationRequest) -> OperationAnswer[Any]:
        self.submitted.append(request)
        return OperationAnswer(outcome=OperationOutcome.COMPLETE,
                               payload=Done(id=request.payload.id), observed_at=NOW,
                               source="owner", scope=_INSTALLATION)

    async def get(self, _request: ReadRequest) -> Read[Any]:
        return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=NOW,
                    source="owner", scope=_INSTALLATION)


def _routes(owner: Owner) -> tuple[tuple[CollectionRoute[Any], ...], tuple[OperationRoute, ...]]:
    everyone = frozenset(CallerKind)
    reads = tuple(
        CollectionRoute(contract=contract, collection="items", stable_name=f"{contract}_items",
                        item_type=Item, callers=everyone, list_handler=owner.list,
                        summary="List the items.")
        for contract in (ContractName.INTAKE, ContractName.MANAGEMENT)
    )
    operations = (OperationRoute(
        contract=ContractName.INTAKE, stable_name="intake_operations", callers=everyone,
        kinds=(OperationKindSpec("note", Note), OperationKindSpec("seal", Seal)),
        result_type=Done, submit_handler=owner.submit, get_handler=owner.get,
    ),)
    return reads, operations


async def _private(aiohttp_client: Any, owner: Owner, services: Services | None,
                   metrics: Metrics | None = None) -> Any:
    reads, operations = _routes(owner)
    return await aiohttp_client(build_private_door(
        routes=reads, operations=operations, metrics=metrics or Metrics(), token=OP_TOKEN,
        services=services,
    ))


def _services() -> Services:
    return Services([(BRIDGE, BRIDGE_RECOGNISER), (OTHER, OTHER_RECOGNISER)])


async def test_a_registered_service_is_itself_by_name_and_the_operator_is_still_the_operator(
    aiohttp_client: Any,
) -> None:
    owner = Owner()
    client = await _private(aiohttp_client, owner, _services())
    for headers, who in ((AS_BRIDGE, "service-example-bridge"), (OPERATOR, "operator-")):
        resp = await client.get("/v1/intake/items", headers=headers)
        assert resp.status == 200
        assert (await resp.json())["payload"]["items"][0]["read_by"] == who


@pytest.mark.parametrize(
    "template",
    [None, "", "Bearer ", "Bearer {known}x", "Bearer {cut}", "{known}", "Basic {known}",
     "Bearer {unknown}", "Bearer {operator}x"],
)
async def test_an_unknown_empty_or_malformed_credential_is_not_signed_in(
    aiohttp_client: Any, template: str | None,
) -> None:
    owner = Owner()
    client = await _private(aiohttp_client, owner, _services())
    headers = {} if template is None else {"Authorization": template.format(
        known=BRIDGE_CREDENTIAL, cut=BRIDGE_CREDENTIAL[:-1],
        unknown=issue_service_credential()[0], operator=OP_TOKEN)}
    resp = await client.get("/v1/intake/items", headers=headers)
    assert (resp.status, await resp.json()) == (401, {"error": "unauthorized"})
    assert owner.reads == []


async def test_a_replaced_credential_is_not_signed_in_once_nora_restarts(
    aiohttp_client: Any,
) -> None:
    new_credential, new_recogniser = issue_service_credential()
    client = await _private(aiohttp_client, Owner(), Services([(BRIDGE, new_recogniser)]))
    assert (await client.get("/v1/intake/items", headers=AS_BRIDGE)).status == 401
    replaced = {"Authorization": f"Bearer {new_credential}"}
    assert (await client.get("/v1/intake/items", headers=replaced)).status == 200


async def test_a_service_credential_is_refused_on_the_public_door_in_the_header_and_the_cookie(
    aiohttp_client: Any,
) -> None:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    await bindings.register(
        person=ManagedPerson(person_id="person-a", lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(account_id="acct-a", person_id="person-a", platform="discord",
                               identifiers=frozenset({Identifier("discord", "user_id", "a")}),
                               state=AccountState.BOUND))
    for token in (BRIDGE_CREDENTIAL, "synthetic-person-a-token"):
        sessions.mint(token, PersonSession(  # as if the session store would take either
            session_id=f"sess-{token[-4:]}", external_id="person-a", authenticated_at=NOW,
            expires_at=NOW + timedelta(days=1), methods=("code",)))
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions), metrics=Metrics(),
        bindings=bindings, sessions=sessions))
    path = "/v1/management/sessions"
    person = await client.get(path, headers={"Authorization": "Bearer synthetic-person-a-token"})
    assert person.status == 200
    assert (await client.get(path, headers=AS_BRIDGE)).status == 401
    client.session.cookie_jar.update_cookies({SESSION_COOKIE_NAME: BRIDGE_CREDENTIAL})
    assert (await client.get(path)).status == 401


async def test_a_service_reaches_only_the_contracts_and_kinds_it_is_registered_for(
    aiohttp_client: Any,
) -> None:
    owner = Owner()
    client = await _private(aiohttp_client, owner, _services())
    assert (await client.get("/v1/management/items", headers=AS_BRIDGE)).status == 404
    assert (await client.get("/v1/management/items", headers=OPERATOR)).status == 200
    seal = await client.post("/v1/intake/operations", headers=AS_BRIDGE,
                             json={"id": str(uuid4()), "kind": "seal"})
    assert (seal.status, await seal.json()) == (404, {"error": "not_found"})
    assert owner.submitted == []
    note = await client.post("/v1/intake/operations", headers=AS_BRIDGE,
                             json={"id": str(uuid4()), "kind": "note"})
    assert (note.status, (await note.json())["outcome"]) == (200, "complete")
    as_other = {"Authorization": f"Bearer {OTHER_CREDENTIAL}"}
    assert (await client.get("/v1/intake/items", headers=as_other)).status == 404
    assert (await client.get(f"/v1/intake/operations/{uuid4()}", headers=as_other)).status == 404


async def test_an_owner_receives_the_services_registration(aiohttp_client: Any) -> None:
    owner = Owner()
    client = await _private(aiohttp_client, owner, _services())
    await client.post("/v1/intake/operations", headers=AS_BRIDGE,
                      json={"id": str(uuid4()), "kind": "note"})
    [request] = owner.submitted
    assert request.caller.service == BRIDGE
    assert request.caller.service.sources == frozenset({"discord"})
    assert request.caller.service.platform_account == "discord:example-account"


def test_a_registered_kind_the_private_door_does_not_serve_stops_the_start() -> None:
    unserved = ServiceRegistration(name="example-bridge",
                                   contracts=frozenset({ContractName.INTAKE}),
                                   kinds=frozenset({"intake.message"}))
    reads, operations = _routes(Owner())
    with pytest.raises(ValueError, match=r"'intake\.message', which this server does not"):
        build_private_door(routes=reads, operations=operations, metrics=Metrics(),
                           token=OP_TOKEN, services=Services([(unserved, BRIDGE_RECOGNISER)]))


async def test_with_no_service_registered_the_private_door_is_as_it_was(
    aiohttp_client: Any,
) -> None:
    deps = SimpleNamespace(registry=AdapterRegistry(adapters={}, identities={}),
                           record_store=FakeRecordStore(), doctrine_store=None)
    before = await aiohttp_client(build_private_door(
        routes=private_routes(deps), metrics=Metrics(), token=OP_TOKEN))
    after = await aiohttp_client(build_private_door(
        routes=private_routes(deps), metrics=Metrics(), token=OP_TOKEN, services=Services()))
    for client in (before, after):
        assert (await client.get("/v1/system/health", headers=AS_BRIDGE)).status == 401
    documents = [await (await c.get("/v1/contract", headers=OPERATOR)).json()
                 for c in (before, after)]
    assert documents[0] == documents[1]


async def test_the_private_door_opens_for_a_registered_service_without_an_operator_token() -> None:
    deps = SimpleNamespace(registry=AdapterRegistry(adapters={}, identities={}),
                           record_store=FakeRecordStore(), doctrine_store=None, metrics=Metrics(),
                           bridge_runtime=None, live_passes=None)
    assert await open_private_door(deps, port=0, token="", services=Services()) is None
    runner = await open_private_door(deps, port=0, token="",
                                     services=Services([(OTHER, OTHER_RECOGNISER)]))
    assert runner is not None
    try:
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/v1/system/health"
        as_other = {"Authorization": f"Bearer {OTHER_CREDENTIAL}"}
        async with aiohttp.ClientSession() as session:
            for headers, status in ((as_other, 404), ({"Authorization": "Bearer "}, 401)):
                async with session.get(url, headers=headers) as resp:
                    assert resp.status == status
    finally:
        await runner.cleanup()


async def test_no_credential_or_recogniser_reaches_a_log_a_metric_or_the_contract_document(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    metrics = Metrics()
    caplog.set_level(logging.DEBUG)
    client = await _private(aiohttp_client, Owner(), _services(), metrics)
    for headers in (AS_BRIDGE, {"Authorization": f"Bearer {BRIDGE_CREDENTIAL}x"}, OPERATOR):
        await client.get("/v1/intake/items", headers=headers)
        await client.post("/v1/intake/operations", headers=headers,
                          json={"id": str(uuid4()), "kind": "note"})
    document = await (await client.get("/v1/contract", headers=AS_BRIDGE)).text()
    written = " ".join(r.getMessage() for r in caplog.records) + metrics.render() + document
    written += repr(_services()) + repr(BRIDGE)
    assert "intake_operations" in written and "example-bridge" in written
    for credential, recogniser in ((BRIDGE_CREDENTIAL, BRIDGE_RECOGNISER),
                                   (OTHER_CREDENTIAL, OTHER_RECOGNISER)):
        digest = recogniser.removeprefix("sha256:")
        for secret in (credential, digest, repr(bytes.fromhex(digest))[2:-1]):
            assert secret not in written
