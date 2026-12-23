"""Several owners share one operations path (`docs/design/api/conventions.md#operations`,
«One identity, one owner»): each kind reaches its owner, an identity another owner holds is
refused, an owner that cannot answer leaves the submission unavailable, and the door takes
one identity at a time."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    FreshProofStep,
    MissingProof,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    ProofWay,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    ServiceRegistration,
)
from nora.web.v1 import OperationKindSpec, OperationRoute, build_contract_document, build_door
from nora.web.v1.operations import IDENTITY_LOCKS, IdentityLocks

PATH = "/v1/intake/operations"
_SELF = Scope(kind=ScopeKind.SELF)
NEEDS = MissingProof(FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))
_KINDS = frozenset({"intake.note", "intake.seal"})
_CALLERS = {
    "Bearer ada": Caller(CallerKind.PERSON, person_id="ada", session_id="s-ada"),
    "Bearer bob": Caller(CallerKind.PERSON, person_id="bob", session_id="s-bob"),
    "Bearer operator": Caller(CallerKind.OPERATOR),
    **{f"Bearer service-{name}": Caller(CallerKind.SERVICE, service=ServiceRegistration(
        name=name, contracts=frozenset({ContractName.INTAKE}), kinds=_KINDS))
       for name in ("ada", "bridge")},
    "Bearer service-bridge-noted": Caller(CallerKind.SERVICE, service=ServiceRegistration(
        name="bridge", contracts=frozenset({ContractName.INTAKE}),
        kinds=frozenset({"intake.note"}))),
}
ADA, BOB = {"Authorization": "Bearer ada"}, {"Authorization": "Bearer bob"}
OPERATOR = {"Authorization": "Bearer operator"}
BRIDGE, SERVICE_ADA, BRIDGE_NOTED = ({"Authorization": f"Bearer service-{n}"}
                                     for n in ("bridge", "ada", "bridge-noted"))


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    kind: Literal["note"]
    text: str = "a private note"


class Seal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    kind: Literal["seal"]


class Nameless(BaseModel):
    kind: Literal["nameless"]


class NoteRecord(BaseModel):
    id: str
    noted: bool = True


class SealRecord(BaseModel):
    id: str
    sealed: bool = True


@dataclass
class Owner:
    """A small owner keeping its own records per (actor, id); `fault` breaks its read, and with
    `only` set it raises for any other caller kind, as a person-only owner does."""

    name: str
    record: type[BaseModel]
    fault: str | None = None
    held: dict[tuple[tuple[str, str], str], str] = field(default_factory=dict)
    applied: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    proof_asked: list[Caller] = field(default_factory=list)
    gate: asyncio.Event | None = None
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    raises: bool = False
    only: CallerKind | None = None

    def _serves(self, caller: Caller) -> None:
        if self.only is not None and caller.kind is not self.only:
            raise ValueError(f"{self.name} serves only {self.only.value} callers")

    async def submit(self, request: OperationRequest) -> OperationAnswer[Any]:
        self._serves(request.caller)
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.raises:
            raise RuntimeError("owner store down")
        key = (request.caller.actor, request.payload.id)
        self.held.setdefault(key, request.payload.kind)
        self.applied.append(request.payload.id)
        return OperationAnswer(
            outcome=OperationOutcome.COMPLETE, payload=self.record(id=request.payload.id),
            observed_at=datetime.now(UTC), source=self.name, scope=_SELF,
        )

    async def get(self, request: ReadRequest) -> Read[Any]:
        assert request.item_id is not None
        self._serves(request.caller)
        self.asked.append(request.item_id)
        now = datetime.now(UTC)
        if self.fault == "raises":
            raise RuntimeError("owner read down")
        if self.fault == "unavailable":
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=now,
                        source=self.name, scope=_SELF, failed_sources=(self.name,), complete=False)
        if (request.caller.actor, request.item_id) in self.held:
            return Read(outcome=ReadOutcome.OK, payload=self.record(id=request.item_id),
                        observed_at=now, source=self.name, scope=_SELF)
        return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=now,
                    source=self.name, scope=_SELF)

    async def proof(self, caller: Caller) -> MissingProof | None:
        self.proof_asked.append(caller)
        return NEEDS if self.fault == "no_proof" else None


def route(owner: Owner, kind: OperationKindSpec, **overrides: Any) -> OperationRoute:
    fields: dict[str, Any] = {
        "contract": ContractName.INTAKE, "stable_name": f"{owner.name}_operations",
        "callers": frozenset({CallerKind.PERSON}), "kinds": (kind,),
        "result_type": owner.record, "submit_handler": owner.submit,
        "get_handler": owner.get,
        "fresh_proof": owner.proof if kind.fresh_proof else None,
    }
    return OperationRoute(**(fields | overrides))


def owners(**faults: str) -> tuple[Owner, Owner, tuple[OperationRoute, ...]]:
    """`notes` owns `note`; `seals` owns `seal`, which needs fresh proof."""
    notes = Owner("notes", NoteRecord, faults.get("notes"))
    seals = Owner("seals", SealRecord, faults.get("seals"))
    return notes, seals, (route(notes, OperationKindSpec("note", Note)),
                          route(seals, OperationKindSpec("seal", Seal, fresh_proof=True)))


async def door(
    aiohttp_client: Any, routes: tuple[OperationRoute, ...],
    metrics: list[tuple[str, ...]] | None = None,
) -> Any:
    sink = metrics if metrics is not None else []
    app = build_door(
        routes=(), identify=lambda auth: _CALLERS.get(auth or ""),
        record=lambda *row: sink.append(row), trace_id=lambda: None, operations=routes,
        record_operation=lambda *row: sink.append(row),
    )
    return await aiohttp_client(app)


async def submit(client: Any, kind: str, op_id: str, headers: dict[str, str] = ADA) -> Any:
    resp = await client.post(PATH, json={"id": op_id, "kind": kind}, headers=headers)
    return resp.status, await resp.json()


async def read_back(client: Any, op_id: str) -> tuple[int, dict[str, Any]]:
    resp = await client.get(f"{PATH}/{op_id}", headers=ADA)
    return resp.status, await resp.json()


async def test_two_owners_share_one_path_and_each_kind_reaches_its_own_owner(
    aiohttp_client: Any,
) -> None:
    notes, seals, routes = owners()
    client = await door(aiohttp_client, routes)
    note_id, seal_id = str(uuid4()), str(uuid4())
    status, body = await submit(client, "note", note_id)
    assert status == 200 and body["payload"] == {"id": note_id, "noted": True}
    assert notes.applied == [note_id] and seals.applied == []
    status, body = await submit(client, "seal", seal_id)
    assert status == 200 and body["payload"] == {"id": seal_id, "sealed": True}
    assert seals.applied == [seal_id] and notes.applied == [note_id]
    assert (await read_back(client, note_id))[1]["payload"] == {"id": note_id, "noted": True}
    assert (await read_back(client, seal_id))[1]["payload"] == {"id": seal_id, "sealed": True}


def test_a_shared_path_lists_both_kinds_and_both_results_once() -> None:
    document = build_contract_document((), operations=owners()[2])
    post = document["paths"][PATH]["post"]
    assert post["operationId"] == "submit_intake_operations"
    assert post["x-nora-operation-kinds"] == ["note", "seal"]
    assert post["x-nora-fresh-proof"] == ["seal"]
    assert "rejected" in post["description"]
    body = post["requestBody"]["content"]["application/json"]["schema"]
    assert sorted(body["discriminator"]["mapping"]) == ["note", "seal"]
    schemas = document["components"]["schemas"]
    payload = schemas["intake_operations.result"]["properties"]["payload"]
    results = [ref["$ref"] for ref in payload["anyOf"] if "$ref" in ref]
    assert results == ["#/components/schemas/NoteRecord", "#/components/schemas/SealRecord"]
    record = schemas["intake_operations.record"]["properties"]["payload"]
    assert [ref["$ref"] for ref in record["anyOf"] if "$ref" in ref] == results
    assert document["paths"][f"{PATH}/{{id}}"]["get"]["operationId"] == "get_intake_operations"


@pytest.mark.parametrize(("first", "second"), [("note", "seal"), ("seal", "note")])
async def test_an_identity_one_owner_holds_is_rejected_as_another_owners_kind(
    aiohttp_client: Any, first: str, second: str,
) -> None:
    notes, seals, routes = owners()
    client = await door(aiohttp_client, routes)
    op_id = str(uuid4())
    assert (await submit(client, first, op_id))[0] == 200
    status, body = await submit(client, second, op_id)
    assert status == 200 and body["outcome"] == "rejected" and body["payload"] is None
    assert notes.applied + seals.applied == [op_id]
    held_by = notes if first == "note" else seals
    assert (await read_back(client, op_id))[1]["from"]["source"] == held_by.name


@pytest.mark.parametrize("fault", ["raises", "unavailable"])
async def test_an_owner_that_cannot_answer_leaves_a_submission_unavailable(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture, fault: str,
) -> None:
    notes, _, routes = owners(seals=fault)
    client = await door(aiohttp_client, routes)
    status, body = await submit(client, "note", str(uuid4()))
    assert status == 503 and body["outcome"] == "unavailable" and notes.applied == []
    assert "owner did not answer: owner=seals_operations" in caplog.text


@pytest.mark.parametrize("fault", ["raises", "unavailable"])
async def test_a_read_back_nobody_that_answered_holds_is_unavailable_and_a_held_one_is_returned(
    aiohttp_client: Any, fault: str,
) -> None:
    notes, _, routes = owners(seals=fault)
    held = str(uuid4())
    notes.held[(("person", "ada"), held)] = "note"
    client = await door(aiohttp_client, routes)
    status, body = await read_back(client, str(uuid4()))
    assert status == 503 and body["outcome"] == "unavailable"
    status, body = await read_back(client, held)
    assert status == 200 and body["payload"] == {"id": held, "noted": True}


async def test_a_read_back_every_owner_answered_without_it_is_nothing_found(
    aiohttp_client: Any,
) -> None:
    client = await door(aiohttp_client, owners()[2])
    status, body = await read_back(client, str(uuid4()))
    assert status == 200 and body["outcome"] == "nothing_found"


async def test_two_concurrent_submissions_of_one_identity_to_two_owners_apply_once(
    aiohttp_client: Any,
) -> None:
    notes, seals, routes = owners()
    notes.gate = asyncio.Event()
    client = await door(aiohttp_client, routes)
    locks = client.app[IDENTITY_LOCKS]
    op_id = str(uuid4())
    first = asyncio.create_task(submit(client, "note", op_id))
    await notes.entered.wait()
    second = asyncio.create_task(submit(client, "seal", op_id))
    async with asyncio.timeout(5):  # until the second waits on the identity, or got through
        while not second.done() and [users for _, users in locks.held.values()] != [2]:  # noqa: ASYNC110 — a waiter on the door's own lock
            await asyncio.sleep(0)
    notes.gate.set()
    answers = sorted([(await first)[1]["outcome"], (await second)[1]["outcome"]])
    assert answers == ["complete", "rejected"]
    assert notes.applied + seals.applied == [op_id]


async def test_another_callers_identical_id_is_independent(aiohttp_client: Any) -> None:
    notes, seals, routes = owners()
    client = await door(aiohttp_client, routes)
    op_id = str(uuid4())
    assert (await submit(client, "note", op_id, ADA))[1]["outcome"] == "complete"
    assert (await submit(client, "seal", op_id, BOB))[1]["outcome"] == "complete"
    assert notes.applied == [op_id] and seals.applied == [op_id]


@pytest.mark.parametrize(
    ("first", "second"),
    [(BRIDGE, SERVICE_ADA), (SERVICE_ADA, OPERATOR), (SERVICE_ADA, ADA), (OPERATOR, ADA)],
)
async def test_one_identity_from_two_actors_of_any_kind_never_meets(
    aiohttp_client: Any, first: dict[str, str], second: dict[str, str],
) -> None:
    notes, _, routes = owners()
    routes = tuple(replace(r, callers=frozenset(CallerKind)) for r in routes)
    notes.gate = asyncio.Event()
    client = await door(aiohttp_client, routes)
    op_id = str(uuid4())
    held = asyncio.create_task(submit(client, "note", op_id, first))
    await notes.entered.wait()
    async with asyncio.timeout(5):  # bounds only a failure: the other actor would wait forever
        status, body = await submit(client, "seal", op_id, second)
    notes.gate.set()
    assert (status, body["outcome"]) == (200, "complete")
    assert (await held)[1]["outcome"] == "complete"


async def test_one_path_holds_an_operators_kind_and_a_services_kind_and_neither_uses_the_others(
    aiohttp_client: Any,
) -> None:
    notes, seals, routes = owners()
    notes_route, seals_route = routes
    client = await door(aiohttp_client, (
        replace(notes_route, kinds=(OperationKindSpec(
            "note", Note, callers=frozenset({CallerKind.OPERATOR})),)),
        replace(seals_route, fresh_proof=None, kinds=(OperationKindSpec(
            "seal", Seal, callers=frozenset({CallerKind.SERVICE})),)),
    ))
    assert (await submit(client, "note", str(uuid4()), BRIDGE))[0] == 404
    assert (await submit(client, "seal", str(uuid4()), OPERATOR))[0] == 404
    assert (await submit(client, "note", str(uuid4()), ADA))[0] == 404
    assert notes.applied == [] and seals.applied == [] and notes.asked == [] and seals.asked == []
    assert (await submit(client, "note", str(uuid4()), OPERATOR))[1]["outcome"] == "complete"
    assert (await submit(client, "seal", str(uuid4()), BRIDGE))[1]["outcome"] == "complete"


async def test_a_shared_path_asks_only_the_owners_that_can_serve_the_caller(
    aiohttp_client: Any,
) -> None:
    notes, seals, (notes_route, seals_route) = owners()
    notes.only, seals.only = CallerKind.PERSON, CallerKind.SERVICE
    client = await door(aiohttp_client, (notes_route, replace(
        seals_route, callers=frozenset({CallerKind.SERVICE}), fresh_proof=None,
        kinds=(OperationKindSpec("seal", Seal),))))
    shared, persons, services = str(uuid4()), str(uuid4()), str(uuid4())
    for kind, op_id, headers in (("note", shared, ADA), ("seal", shared, BRIDGE),
                                 ("note", persons, ADA), ("seal", services, BRIDGE)):
        status, body = await submit(client, kind, op_id, headers)
        assert (status, body["outcome"]) == (200, "complete")
    for headers, op_id, found in ((ADA, shared, {"id": shared, "noted": True}),
                                  (BRIDGE, shared, {"id": shared, "sealed": True}),
                                  (ADA, services, None), (BRIDGE, persons, None)):
        resp = await client.get(f"{PATH}/{op_id}", headers=headers)
        body = await resp.json()
        assert (resp.status, body["payload"]) == (200, found)
    assert notes.applied == [shared, persons] and seals.applied == [shared, services]


async def test_a_kind_dropped_from_a_services_registration_still_holds_its_identities(
    aiohttp_client: Any,
) -> None:
    _, seals, routes = owners()
    services_only = frozenset({CallerKind.SERVICE})
    client = await door(aiohttp_client, (replace(routes[0], callers=services_only), replace(
        routes[1], callers=services_only, fresh_proof=None,
        kinds=(OperationKindSpec("seal", Seal),))))
    op_id = str(uuid4())
    assert (await submit(client, "seal", op_id, BRIDGE))[1]["outcome"] == "complete"
    assert (await submit(client, "note", op_id, BRIDGE_NOTED))[1]["outcome"] == "rejected"
    resp = await client.get(f"{PATH}/{op_id}", headers=BRIDGE_NOTED)
    assert (await resp.json())["payload"] == {"id": op_id, "sealed": True}
    assert (await submit(client, "seal", str(uuid4()), BRIDGE_NOTED))[0] == 404
    assert seals.applied == [op_id]


async def test_fresh_proof_is_asked_for_its_own_kind_and_a_refusal_asks_no_owner_anything(
    aiohttp_client: Any,
) -> None:
    notes, seals, routes = owners(seals="no_proof")
    client = await door(aiohttp_client, routes)
    status, body = await submit(client, "seal", str(uuid4()))
    assert status == 403 and body == NEEDS.refusal()
    assert len(seals.proof_asked) == 1 and notes.asked == [] and seals.applied == []
    assert (await submit(client, "note", str(uuid4())))[0] == 200
    assert len(seals.proof_asked) == 1


async def test_no_log_or_metric_on_a_shared_path_holds_an_id_a_person_or_a_body(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    _, seals, routes = owners()
    metrics: list[tuple[str, ...]] = []
    client = await door(aiohttp_client, routes, metrics)
    op_id = str(uuid4())
    caplog.set_level(logging.DEBUG)
    await submit(client, "note", op_id)
    await submit(client, "seal", op_id)
    await read_back(client, op_id)
    seals.fault = "raises"
    await submit(client, "note", op_id)
    await read_back(client, str(uuid4()))
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("nora")]
    written = " ".join(lines + [repr(m) for m in metrics])
    assert metrics and "api operation failed" in written
    for secret in (op_id, "ada", "s-ada", "a private note"):
        assert secret not in written


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"kinds": (OperationKindSpec("note", Note),)}, "declared twice"),
        ({"kinds": (OperationKindSpec("nameless", Nameless),)}, "has no id"),
    ],
)
def test_owners_that_cannot_share_a_path_stop_the_start(
    overrides: dict[str, Any], match: str,
) -> None:
    notes, seals, _ = owners()
    second = route(seals, OperationKindSpec("seal", Seal), **overrides)
    with pytest.raises(ValueError, match=match):
        build_door(routes=(), identify=lambda _auth: None, record=lambda *_: None,
                   trace_id=lambda: None,
                   operations=(route(notes, OperationKindSpec("note", Note)), second))


async def test_the_identity_table_is_empty_after_submissions_end_also_when_one_raises(
    aiohttp_client: Any,
) -> None:
    notes, _, routes = owners()
    client = await door(aiohttp_client, routes)
    await submit(client, "note", str(uuid4()))
    notes.raises = True
    assert (await submit(client, "note", str(uuid4())))[0] == 503
    assert client.app[IDENTITY_LOCKS].held == {}


async def test_the_identity_table_is_empty_after_a_holder_and_a_waiter_are_cancelled() -> None:
    locks, holding = IdentityLocks(), asyncio.Event()

    async def _hold() -> None:
        async with locks.hold(("intake", "ada", "id")):
            holding.set()
            await asyncio.Event().wait()

    holder = asyncio.create_task(_hold())
    await holding.wait()
    waiter = asyncio.create_task(_hold())
    async with asyncio.timeout(5):
        while [users for _, users in locks.held.values()] != [2]:  # noqa: ASYNC110 — a waiter on the lock itself
            await asyncio.sleep(0)
    for task in (waiter, holder):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert locks.held == {}


def test_a_contract_with_one_owner_keeps_its_own_name_and_document() -> None:
    notes = Owner("notes", NoteRecord)
    alone = route(notes, OperationKindSpec("note", Note), stable_name="private_notes")
    document = build_contract_document((), operations=(alone,))
    post = document["paths"][PATH]["post"]
    assert post["operationId"] == "submit_private_notes" and "description" not in post
    assert document["paths"][f"{PATH}/{{id}}"]["get"]["x-nora-name"] == "private_notes"
    payload = document["components"]["schemas"]["private_notes.result"]["properties"]["payload"]
    assert [ref for ref in payload["anyOf"] if "$ref" in ref] == [
        {"$ref": "#/components/schemas/NoteRecord"}]
