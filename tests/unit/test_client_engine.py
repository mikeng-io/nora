"""The client engine's pure rules: what it reads out of a contract document, which paths it will
send a credential to, how it types a value, and how an unsafe or broken server is answered."""

from __future__ import annotations

import io
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from nora import __version__
from nora.clients import CallError, Contract, Engine, run_do, run_get
from nora.clients.commands import _filters
from nora.clients.exits import operation_exit, read_exit
from nora.clients.mcp_tools import tools_of
from nora.clients.transport import MAX_ANSWER_BYTES, exchange, same_origin_url
from nora.domain.api import OPERATION_OUTCOMES, READ_OUTCOMES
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
    service = Contract(document, caller="service")
    assert "intake.event" in service.operations
    # Both are sent to one route, which is open to either caller.
    assert "intake.correction" in operator.operations
    assert "intake.correction" not in service.operations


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


def test_a_query_is_asked_where_a_list_takes_the_same_filters_and_means_another_thing() -> None:
    """`ids` are words to read for a list of holdings, and rows to walk from for a query."""
    document = json.loads((ROOT / "portal/contract/v1.json").read_text())
    tool = tools_of(Contract(document, caller="mcp"))["query_holdings"]
    asked = {"unit": "u", "ids": ["claim:a", "claim:b"]}
    tool.check(asked)
    found = {"outcome": "ok", "payload": {"items": []}}
    with answering({"GET /v1/contract": (200, document),
                    "POST /v1/graph/queries": (200, found)}) as (server, sent):
        engine = Engine(base_url=server, token=TOKEN, caller="person")
        assert tool.call(engine, asked).outcome == "ok"
        # The command line names a row as text for a list, and one of several for a query.
        given = ["unit=u", "ids=claim:a"]
        assert _filters(engine, "holdings", given) == {"unit": "u", "ids": "claim:a"}
        assert _filters(engine, "holdings", [*given, "words=dinner"]) == {
            "unit": "u", "ids": ["claim:a"], "words": "dinner"}
        # Parted by commas as the list takes them, so that one line means the same for both.
        assert _filters(engine, "holdings", [
            "unit=u", "ids=claim:a,claim:b", "ids=claim:c", "words=dinner"]) == {
                "unit": "u", "ids": ["claim:a", "claim:b", "claim:c"], "words": "dinner"}
    assert sent == ["GET /v1/contract", "POST /v1/graph/queries"]


@pytest.mark.parametrize("path", [
    "//evil.example/v1/x", "https://evil.example/v1/x", "@evil.example/v1/x", "/v1/../admin",
    "/v1/./x", "/v1//x", "/v1/x?next=1", "/v1/x#y", "/v1/a\\b", "/v1/a b", "/v1/a\nb", "/health",
])
def test_a_credential_is_sent_only_to_a_plain_path_of_the_api(path: str) -> None:
    assert same_origin_url(SERVER, path) is None
    assert same_origin_url(SERVER, "/v1/files/widgets/a%2Fb") == f"{SERVER}/v1/files/widgets/a%2Fb"


def test_an_unsafe_path_in_a_contract_is_never_called() -> None:
    contract = {"openapi": "3.1.0", "paths": {"//evil.example/v1/x": {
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
    (404, {"error": "not_found"}), (200, ["no", "contract"]), (502, None), (200, {}),
    (200, {"paths": {}}), (200, {"openapi": "3.1.0"}), (200, {"openapi": 3, "paths": {}}),
    (200, {"openapi": "3.1.0", "paths": []})])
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


def _of_one_run() -> dict[str, Any]:
    schema = {"properties": {"kind": {"const": "say"}, "id": {}, "run": {}},
              "required": ["id", "kind", "run"]}
    marks = {"x-nora-contract": "voice", "x-nora-callers": ["person"]}
    return {
        "openapi": "3.1.0", "paths": {
            "/v1/voice/operations": {"post": {
                **marks, "x-nora-kind": "operation", "x-nora-operation-kinds": ["say"],
                "requestBody": {"content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/say"}}}}}},
            "/v1/voice/operations/{id}": {"get": {**marks, "x-nora-kind": "operation_record"}}},
        "components": {"schemas": {"say": schema}}}


def test_an_operation_of_one_run_is_not_read_back_after_a_lost_answer() -> None:
    with answering({"GET /v1/contract": (200, _of_one_run()),
                    "POST /v1/voice/operations": (502, None)}) as (server, asked):
        said = Engine(base_url=server, token=TOKEN, caller="person").operate(
            "voice.say", {"run": "r1"})
    assert (said.outcome, said.body) == ("uncertain", None)
    assert asked == ["GET /v1/contract", "POST /v1/voice/operations"]


def test_every_outcome_of_the_contract_has_the_exit_code_of_its_group() -> None:
    assert {outcome: operation_exit(outcome) for outcome in OPERATION_OUTCOMES} == {
        "complete": 0, "pending": 3, "denied": 5, "rejected": 5, "unsupported": 5,
        "incomplete": 3, "uncertain": 3, "unavailable": 3}
    assert {outcome: read_exit(outcome) for outcome in READ_OUTCOMES} == {
        "ok": 0, "nothing_found": 1, "unavailable": 3}
    # Another kind of answer's word, or an unknown one, never says that it went well.
    assert (operation_exit("ok"), read_exit("complete"), read_exit("new")) == (3, 3, 3)


def test_every_request_names_nora_and_her_version_as_its_sender() -> None:
    heard: list[list[str]] = []

    class Listening(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            heard.append(self.headers.get_all("User-Agent", []))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(204)
            self.end_headers()

        do_GET = do_POST = _answer  # noqa: N815 — the names http.server calls

        def log_message(self, *_: Any) -> None:
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Listening) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/v1/contract"
        replies = [exchange("GET", url), exchange("POST", url, form={"a": "b"}),
                   exchange("POST", url, json_body={}, token=TOKEN)]
        server.shutdown()
    assert [reply.status for reply in replies] == [204, 204, 204]
    assert heard == [[f"nora/{__version__}"]] * 3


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
    assert (reply.status, reply.sent, reply.why) == (200, True, "non-JSON response")


def test_a_pending_operation_of_one_run_is_waited_for_like_any_other() -> None:
    identity = "00000000-0000-4000-8000-000000000001"
    with answering({
        "GET /v1/contract": (200, _of_one_run()),
        "POST /v1/voice/operations": (200, {"outcome": "pending"}),
        f"GET /v1/voice/operations/{identity}": (
            200, {"outcome": "ok", "payload": {"kind": "say", "outcome": "complete"}}),
    }) as (server, _):
        said = Engine(base_url=server, token=TOKEN, caller="person", sleep=lambda _: None).operate(
            "voice.say", {"run": "r1"}, operation_id=identity)
    assert said.outcome == "complete"


@pytest.mark.parametrize("outcome", ["ok", "nothing_found", "\x1b[2Jcomplete"])
def test_a_word_that_is_no_operations_outcome_never_exits_as_done(outcome: str) -> None:
    out, err = io.StringIO(), io.StringIO()
    with answering({"GET /v1/contract": (200, _of_one_run()),
                    "POST /v1/voice/operations": (200, {"outcome": outcome})}) as (server, _):
        code = run_do(base_url=server, token=TOKEN, signed_in=True, operation="voice.say",
                      fields=("run=r1",), stdin=io.StringIO(), stdout=out, stderr=err)
    assert code == 3 and "\x1b" not in out.getvalue() + err.getvalue()


def test_a_word_of_the_servers_never_steers_the_terminal() -> None:
    out, err = io.StringIO(), io.StringIO()
    contract = {"openapi": "3.1.0", "paths": {
        "/v1/a/b": {"get": {"x-nora-kind": "list", "x-nora-name": "b"}}}}
    with answering({"GET /v1/contract": (200, contract),
                    "GET /v1/a/b": (200, {"outcome": "\x1b[2Jok"})}) as (server, _):
        code = run_get(base_url=server, token=TOKEN, signed_in=True, collection="b",
                       stdout=out, stderr=err)
    assert code == 3 and "\\x1b[2Jok" in err.getvalue() and "\x1b" not in err.getvalue()


@pytest.mark.parametrize("raw", [
    b"[" * 200_000, b'{"a":' * 500 + b"1" + b"}" * 500, b'{"n": ' + b"9" * 5000 + b"}",
    b'{"n": NaN}', b'{"n": -1e400}', b'{"a": "\xff"}', b"{}" + b" " * MAX_ANSWER_BYTES,
], ids=["unclosed", "deep", "long number", "no number", "infinite", "no text", "too large"])
def test_an_answer_that_cannot_be_read_is_unavailable_and_stops_nothing(raw: bytes) -> None:
    with answering({"GET /v1/contract": (200, raw)}) as (server, _), \
            pytest.raises(CallError) as refused:
        Engine(base_url=server, token=TOKEN, caller="person").contract()
    assert refused.value.outcome == "unavailable"
    assert "no contract document" not in refused.value.why  # it was not read at all


def test_a_contract_that_leads_back_to_itself_is_read() -> None:
    contract = Contract({"components": {"schemas": {
        "a": {"$ref": "#/components/schemas/b"},
        "b": {"anyOf": [{"$ref": "#/components/schemas/a"}, {"type": "integer"}]}}}},
        caller="person")
    around = {"$ref": "#/components/schemas/a"}
    assert contract.typed(around, "3") == 3
    assert contract.field(around, ["x"]) is None and not contract.holds_secret(around, {"x": 1})
    assert set(contract.self_contained(around)["$defs"]) == {"a", "b"}


@pytest.mark.parametrize("route", [
    {"x-nora-callers": 3}, {"parameters": 3}, {"parameters": [{"in": "query"}]},
    {"x-nora-contract": []}, {"requestBody": []},
    {"x-nora-kind": "operation", "requestBody": {"content": {"application/json": {
        "schema": {"oneOf": 3}}}}},
])
def test_a_malformed_part_of_a_contract_is_passed_over(route: dict[str, Any]) -> None:
    good = {"x-nora-kind": "list", "x-nora-name": "good"}
    contract = Contract({"paths": {"/v1/a/b": {"get": {"x-nora-kind": "list", **route}},
                                   "/v1/a/good": {"get": good}}}, caller="person")
    assert set(contract.collections) == {"good"}


def test_a_request_can_be_given_to_a_tool_that_does_not_know_the_contract(
    public: Contract,
) -> None:
    for kind in public.operations.values():
        schema = public.self_contained(kind.request)
        # Its patterns are of the web's own kind, which Python's reader of them does not know.
        jsonschema.Draft202012Validator.check_schema(
            schema, format_checker=jsonschema.FormatChecker(formats=()))
        assert "#/components/" not in json.dumps(schema)
    place = public.self_contained(public.operations["intake.save_place"].request)
    checker = jsonschema.Draft202012Validator(place["properties"]["coordinate"] | {
        "$defs": place["$defs"]})
    assert not checker.is_valid({"latitude": "north"})  # what it refers to is really there
