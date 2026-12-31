"""The client engine's pure rules: what it reads out of a contract document, which paths it will
send a credential to, how it types a value, and how an unsafe or broken server is answered."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from nora.clients import CallError, Contract, Engine
from nora.clients.exits import exit_code
from nora.clients.transport import exchange, same_origin_url
from nora.domain.api import OPERATION_OUTCOMES
from tests.unit.test_client_sign_in import answering

ROOT = Path(__file__).resolve().parents[2]
SERVER = "https://nora.example"
TOKEN = "synthetic-token"  # noqa: S105 — synthetic test fixture


@pytest.fixture(scope="module")
def public() -> Contract:
    document = json.loads((ROOT / "portal/contract/v1.json").read_text())
    return Contract(document, caller="person")


def _submissions(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [route for methods in document["paths"].values() for route in methods.values()
            if route.get("x-nora-kind") == "operation"]


def test_every_kind_and_collection_of_the_public_contract_is_found(public: Contract) -> None:
    document = json.loads((ROOT / "portal/contract/v1.json").read_text())
    kinds = {f"{r['x-nora-contract']}.{k}" for r in _submissions(document)
             for k in r["x-nora-operation-kinds"]}
    assert kinds and set(public.operations) == kinds
    assert {k.name for k in public.operations.values() if k.needs_fresh_proof} == {
        f"{r['x-nora-contract']}.{k}" for r in _submissions(document)
        for k in r["x-nora-fresh-proof"]}
    assert all(kind.record_path for kind in public.operations.values())
    reads = {r["x-nora-name"] for methods in document["paths"].values() for r in methods.values()
             if r.get("x-nora-kind") in ("list", "item")}
    assert reads and set(public.collections) == reads
    # A query names the collection; the songs' stable name is another word.
    songs = public.collections["music_songs"]
    assert (songs.query_path, songs.collection) == ("/v1/music/queries", "songs")
    assert "words" in songs.query_fields and "words" not in songs.parameters


def test_only_what_the_document_opens_to_the_caller_is_offered() -> None:
    document = json.loads((ROOT / "nora/web/contract/private.json").read_text())
    operator = Contract(document, caller="operator")
    assert "health" in operator.collections and "own_credentials" not in operator.collections
    assert "intake.event" not in operator.operations  # a service's own
    assert "intake.event" in Contract(document, caller="service").operations


def test_a_collection_that_is_only_asked_by_a_query_is_found() -> None:
    contract = Contract({
        "paths": {"/v1/graph/queries": {"post": {
            "x-nora-kind": "query", "x-nora-contract": "graph", "requestBody": {"content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/own.query"}}}}}}},
        "components": {"schemas": {"own.query": {
            "properties": {"collection": {"const": "owned"}, "words": {"type": "string"}},
            "required": ["collection", "words"]}}}}, caller="person")
    found = contract.collections["own"]
    assert (found.collection, found.list_path, found.needed_query_fields) == (
        "owned", None, {"words"})


@pytest.mark.parametrize("path", [
    "//evil.example/v1/x", "https://evil.example/v1/x", "@evil.example/v1/x", "/v1/../admin",
    "/v1/./x", "/v1//x", "/v1/x?next=1", "/v1/x#y", "/v1/a\\b", "/v1/a b", "/v1/a\nb", "/health",
])
def test_a_credential_is_sent_only_to_a_plain_path_of_the_api(path: str) -> None:
    assert same_origin_url(SERVER, path) is None
    assert same_origin_url(SERVER, "/v1/files/widgets/a%2Fb") == f"{SERVER}/v1/files/widgets/a%2Fb"


def test_an_unsafe_path_in_a_contract_is_never_called() -> None:
    contract = {"paths": {"//evil.example/v1/x": {
        "get": {"x-nora-kind": "list", "x-nora-name": "bait"}}}}
    with answering({"GET /v1/contract": (200, contract)}) as (server, asked), \
            pytest.raises(CallError) as refused:
        Engine(base_url=server, token=TOKEN, caller="person").read("bait")
    assert refused.value.outcome == "unavailable" and asked == ["GET /v1/contract"]


def test_a_credential_no_header_can_hold_is_not_repeated_in_the_refusal() -> None:
    reply = exchange("GET", "http://127.0.0.1:1/v1/contract", token="secret\nvalue")  # noqa: S106
    assert (reply.status, reply.sent) == (None, False)
    assert reply.why is not None and "secret" not in reply.why


@pytest.mark.parametrize("answer", [
    (404, {"error": "not_found"}), (200, ["no", "contract"]), (502, None)])
def test_a_server_that_gives_no_contract_is_unavailable(answer: tuple[int, Any]) -> None:
    with answering({"GET /v1/contract": answer}) as (server, _), \
            pytest.raises(CallError) as refused:
        Engine(base_url=server, token=TOKEN, caller="person").read("anything")
    assert refused.value.outcome == "unavailable"


@pytest.mark.parametrize(("field", "text", "value"), [
    ("files.archive observed_revision", "3", 3),
    ("intake.message text", "123", "123"),
    ("intake.save_place note", "null", "null"),  # text where text or nothing is taken
    ("intake.save_place coordinate", '{"latitude": 1}', {"latitude": 1}),
    ("management.set_setting value", "true", True),
    ("management.set_setting value", "warm", "warm"),
])
def test_a_value_is_typed_as_the_contract_says(
    public: Contract, field: str, text: str, value: Any,
) -> None:
    kind, name = field.split()
    schema = public.field(public.operations[kind].request, [name])
    assert schema is not None and public.typed(schema, text) == value


def test_the_contract_marks_a_connections_values_as_secret(public: Contract) -> None:
    request = public.operations["management.give_credential"].request
    token = public.field(request, ["values", "token"])
    assert token is not None and public.is_secret(token)
    assert public.holds_secret(request, {"values": {"token": "x"}})
    assert not public.holds_secret(request, {"subject": "telegram"})


def test_an_operation_of_one_run_is_never_read_back() -> None:
    schema = {"properties": {"kind": {"const": "say"}, "id": {}, "run": {}},
              "required": ["id", "kind", "run"]}
    marks = {"x-nora-contract": "voice", "x-nora-callers": ["person"]}
    contract = {
        "paths": {
            "/v1/voice/operations": {"post": {
                **marks, "x-nora-kind": "operation", "x-nora-operation-kinds": ["say"],
                "requestBody": {"content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/say"}}}}}},
            "/v1/voice/operations/{id}": {"get": {**marks, "x-nora-kind": "operation_record"}}},
        "components": {"schemas": {"say": schema}}}
    with answering({"GET /v1/contract": (200, contract),
                    "POST /v1/voice/operations": (502, None)}) as (server, asked):
        said = Engine(base_url=server, token=TOKEN, caller="person").operate(
            "voice.say", {"run": "r1"})
    assert (said.outcome, said.body) == ("uncertain", None)
    assert asked == ["GET /v1/contract", "POST /v1/voice/operations"]


def test_every_outcome_of_the_contract_has_the_exit_code_of_its_group() -> None:
    assert {outcome: exit_code(outcome) for outcome in OPERATION_OUTCOMES} == {
        "complete": 0, "pending": 3, "denied": 5, "rejected": 5, "unsupported": 5,
        "incomplete": 3, "uncertain": 3, "unavailable": 3}


def test_an_answer_cut_short_is_told_in_the_reply_and_may_have_been_taken() -> None:
    with socket.create_server(("127.0.0.1", 0)) as listening:
        def cut() -> None:
            taken, _ = listening.accept()
            with taken:
                taken.recv(65536)
                taken.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n{")

        thread = threading.Thread(target=cut)
        thread.start()
        reply = exchange("GET", f"http://127.0.0.1:{listening.getsockname()[1]}/v1/contract")
        thread.join()
    assert (reply.status, reply.sent, reply.why) == (None, True, "IncompleteRead")
