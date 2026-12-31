"""The MCP server's own rules: how it frames messages, which tools it makes of a contract, whom it
connects to with which credential, and that nothing but a done call is ever told as one."""

from __future__ import annotations

import io
import json
import re
import threading
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from nora.__main__ import build_parser
from nora.clients import Contract, Engine, McpServer, run_mcp
from nora.clients.mcp_server import (
    MAX_MESSAGE_BYTES,
    MAX_WAITING_CALLS,
    PROTOCOL_VERSIONS,
    _Calls,
)
from nora.clients.mcp_tools import Tool, tools_of
from nora.clients.transport import may_be_called
from tests.unit.test_client_sign_in import answering

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "synthetic-mcp-token"  # noqa: S105 — synthetic test fixture
MARKS = {"x-nora-contract": "files", "x-nora-callers": ["mcp", "person"]}
RECORD = "00000000-0000-4000-8000-000000000001"


@pytest.fixture(autouse=True)
def _no_kept_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NORA_MCP_SIGN_IN_DIR", str(tmp_path / "mcp-sign-ins"))


def _body(name: str) -> dict[str, Any]:
    return {"content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{name}"}}}}


def _document() -> dict[str, Any]:
    """A contract with one collection read in three ways and four operation kinds."""
    kinds = {
        "rename": {"name": {"$ref": "#/components/schemas/Name"}},
        "erase": {}, "paint": {},
        "connect": {"values": {"type": "object", "additionalProperties": {
            "type": "string", "format": "password", "writeOnly": True}}}}
    return {
        "openapi": "3.1.0", "paths": {
            "/v1/files/widgets": {"get": {
                **MARKS, "x-nora-kind": "list", "x-nora-name": "widgets",
                "x-nora-collection": "widgets", "summary": "List the widgets.",
                "parameters": [{"name": "room", "in": "query", "schema": {"type": "string"}}]}},
            "/v1/files/widgets/{id}": {"get": {
                **MARKS, "x-nora-kind": "item", "x-nora-name": "widgets"}},
            "/v1/files/queries": {"post": {
                **MARKS, "x-nora-kind": "query", "requestBody": _body("widgets.query")}},
            "/v1/files/operations": {"post": {
                **MARKS, "x-nora-kind": "operation", "x-nora-operation-kinds": list(kinds),
                "x-nora-fresh-proof": ["erase"], "x-nora-unsupported": ["paint"],
                "requestBody": {"content": {"application/json": {"schema": {"oneOf": [
                    {"$ref": f"#/components/schemas/ops.{kind}"} for kind in kinds]}}}}}},
            "/v1/files/operations/{id}": {"get": {**MARKS, "x-nora-kind": "operation_record"}},
            "/v1/files/silent": {"get": {"x-nora-kind": "list", "x-nora-name": "silent"}}},
        "components": {"schemas": {
            "Name": {"type": "string", "maxLength": 9},
            "widgets.query": {
                "type": "object", "additionalProperties": False,
                "properties": {"collection": {"const": "widgets"}, "words": {"type": "string"}},
                "required": ["collection", "words"]},
            **{f"ops.{kind}": {
                "type": "object", "additionalProperties": False, "description": f"To {kind}.",
                "properties": {"id": {"type": "string"}, "kind": {"const": kind}, **fields},
                "required": ["id", "kind", *fields]} for kind, fields in kinds.items()}}}}


def _tools(document: dict[str, Any]) -> dict[str, Tool]:
    return tools_of(Contract(document, caller="mcp"))


def _request(method: str, params: Any = None, identity: Any = 1) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": identity, "method": method,
                       **({} if params is None else {"params": params})}).encode() + b"\n"


def _talk(*lines: bytes, server: str = "http://127.0.0.1:1") -> list[dict[str, Any]]:
    """What the server says to these lines, each answer read as one line of JSON."""
    sink, engine = io.BytesIO(), Engine(base_url=server, token=TOKEN, caller="mcp",
                                        sleep=lambda _: None)
    McpServer(engine, notices=io.StringIO()).serve(io.BytesIO(b"".join(lines)), sink)
    assert TOKEN.encode() not in sink.getvalue()
    return [json.loads(line) for line in sink.getvalue().splitlines()]


def _called(name: str, arguments: dict[str, Any], answers: dict[str, Any]) -> tuple[
        dict[str, Any], list[str]]:
    with answering({"GET /v1/contract": (200, _document()), **answers}) as (server, asked):
        (said,) = _talk(_request("tools/call", {"name": name, "arguments": arguments}),
                        server=server)
    assert json.loads(said["result"]["content"][0]["text"]) == said["result"]["structuredContent"]
    return said["result"], asked


@pytest.mark.parametrize(("asked", "given"), [
    *((version, version) for version in PROTOCOL_VERSIONS), ("1999-01-01", PROTOCOL_VERSIONS[0])])
def test_initialize_agrees_on_a_version_this_server_speaks(asked: str, given: str) -> None:
    (said,) = _talk(_request("initialize", {"protocolVersion": asked}, "a"))
    assert (said["id"], said["result"]["protocolVersion"]) == ("a", given)
    assert said["result"]["capabilities"] == {"tools": {}}
    assert said["result"]["serverInfo"]["name"] == "nora"


@pytest.mark.parametrize(("line", "identity", "code"), [
    (b"no json\n", None, -32700), (b"[" * 5000 + b"\n", None, -32700),
    (b'{"a": "\xff"}\n', None, -32700), (b"[]\n", None, -32600),
    (b'{"id": 3, "method": "ping"}\n', 3, -32600),
    (b'{"jsonrpc": "2.0", "id": null, "method": "ping"}\n', None, -32600),
    (b'{"jsonrpc": "2.0", "id": true, "method": "ping"}\n', None, -32600),
    (_request("server/discover"), 1, -32601), (_request("ping", [1]), 1, -32602),
    (_request("initialize", {}), 1, -32602), (_request("tools/call", {"name": 3}), 1, -32602),
    (b'"' + b"x" * (2 * MAX_MESSAGE_BYTES) + b'"\n', None, -32600),
])
def test_a_message_that_is_no_request_is_refused_and_the_next_one_answered(
    line: bytes, identity: Any, code: int,
) -> None:
    answers = _talk(line, _request("ping", identity="next"))
    said = {str(one["id"]): one for one in answers}
    assert len(answers) == 2
    assert said[str(identity)]["error"]["code"] == code
    assert said["next"]["result"] == {}


def test_a_notification_and_an_answer_nobody_asked_for_are_not_answered() -> None:
    assert _talk(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n', b"\n",
                 b'{"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "x"}}\n',
                 b'{"jsonrpc": "2.0", "id": 1, "result": {}}\n') == []


def test_a_call_that_waits_does_not_hold_up_a_ping() -> None:
    pinged = threading.Event()

    class Sink(io.BytesIO):
        def write(self, line: Any) -> int:
            if json.loads(line)["id"] == "ping":
                pinged.set()
            return super().write(line)

    class Waiting(Engine):
        def contract(self, *, again: bool = False) -> Contract:
            assert pinged.wait(60)
            return Contract(_document(), caller="mcp")

    sink = Sink()
    McpServer(Waiting(base_url="http://127.0.0.1:1", token=TOKEN, caller="mcp"),
              notices=io.StringIO()).serve(
        io.BytesIO(_request("tools/list", identity="list") + _request("ping", identity="ping")),
        sink)
    said = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert [one["id"] for one in said] == ["ping", "list"] and "tools" in said[1]["result"]


def test_calls_wait_in_a_bounded_line_and_one_that_waits_can_be_cancelled() -> None:
    begun, waiting = [f"b{n}" for n in range(4)], [f"w{n}" for n in range(MAX_WAITING_CALLS)]
    lines = [*(_request("tools/list", identity=one) for one in (*begun, *waiting, "over")),
             *(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled",
                           "params": params}).encode() + b"\n"
               for params in ({"requestId": "w1"}, {"requestId": "b1"}, {"requestId": []}, [])),
             _request("ping", identity="ping")]
    release, all_said, said = threading.Event(), threading.Event(), dict[str, Any]()

    class Sink(io.BytesIO):
        def write(self, line: Any) -> int:
            one = json.loads(line)
            said[one["id"]] = one
            if one["id"] == "ping":
                release.set()
            if len(said) == len(begun) + len(waiting) + 1:
                all_said.set()
            return len(line)

    class Source(io.BytesIO):
        def readline(self, size: int | None = -1) -> bytes:
            if not (line := super().readline(size)):
                assert all_said.wait(60)  # the client leaves once it has what it still wants
            return line

    class Waiting(Engine):
        def contract(self, *, again: bool = False) -> Contract:
            assert release.wait(60)
            return Contract(_document(), caller="mcp")

    McpServer(Waiting(base_url="http://127.0.0.1:1", token=TOKEN, caller="mcp"),
              notices=io.StringIO()).serve(Source(b"".join(lines)), Sink())
    assert set(said) == {*begun, *waiting, "over", "ping"} - {"w1"}
    assert "too many calls" in said["over"]["error"]["message"]
    assert all("result" in one for name, one in said.items() if name != "over")


def test_a_client_that_leaves_ends_what_waits_and_not_what_was_begun() -> None:
    calls, done, added = _Calls(), list[int](), threading.Event()

    def call(number: int) -> None:
        assert added.wait(60)
        for _ in range(500):  # what was begun ends only after the line was emptied
            if not calls._waiting:
                break
            threading.Event().wait(0.01)
        done.append(number)

    assert all(calls.add(number, lambda number=number: call(number)) for number in range(7))
    added.set()
    calls.finish()
    assert sorted(done) == [0, 1, 2, 3]


def test_tools_are_what_the_contract_opens_and_an_outside_model_may_do() -> None:
    # Fresh proof, a credential, a kind not offered and a route that says nothing are left out.
    assert set(_tools(_document())) == {
        "list_widgets", "get_widgets", "query_widgets", "do_files_rename"}


def test_a_tool_tells_what_it_takes_and_whether_it_changes_anything() -> None:
    tools = {name: tool.described() for name, tool in _tools(_document()).items()}
    assert {name: tool["annotations"]["readOnlyHint"] for name, tool in tools.items()} == {
        "list_widgets": True, "get_widgets": True, "query_widgets": True,
        "do_files_rename": False}
    rename = tools["do_files_rename"]
    assert rename["annotations"]["destructiveHint"] is True
    assert rename["description"] == "To rename."
    schema = rename["inputSchema"]
    assert (set(schema["properties"]), schema["required"]) == ({"id", "name"}, ["name"])
    assert schema["properties"]["name"] == {"$ref": "#/$defs/Name"}
    assert tools["query_widgets"]["inputSchema"]["required"] == ["words"]
    assert set(tools["query_widgets"]["inputSchema"]["properties"]) == {"words"}


def test_every_tool_of_noras_own_contract_has_a_valid_name_and_a_schema_of_its_own() -> None:
    text = (ROOT / "portal/contract/v1.json").read_text()
    document = json.loads(text.replace('"person"', '"mcp"'))  # as if all of it were opened
    contract = Contract(document, caller="mcp")
    tools = tools_of(contract)
    assert "do_files_archive" in tools and "query_music_songs" in tools
    assert "do_intake_forget" not in tools and "do_management_give_credential" not in tools
    assert contract.asks_secret(contract.operations["management.give_credential"].request)
    for name, tool in tools.items():
        assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name)
        assert tool.input_schema["type"] == "object" and tool.description
        assert "#/components/" not in json.dumps(tool.input_schema)
        jsonschema.Draft202012Validator.check_schema(
            tool.input_schema, format_checker=jsonschema.FormatChecker(formats=()))


@pytest.mark.parametrize("callers", [["person"], ["operator"]])
def test_a_credential_that_is_no_mcp_grant_is_offered_and_does_nothing(callers: list[str]) -> None:
    document = _document()
    document["paths"]["/v1/management/people"] = {"get": {
        "x-nora-kind": "list", "x-nora-name": "people", "x-nora-callers": callers}}
    with answering({"GET /v1/contract": (200, document)}) as (server, asked):
        said = {one["id"]: one for one in _talk(
            _request("tools/list"), _request("tools/call", {"name": "list_widgets"}, 2),
            server=server)}
    assert "no MCP grant" in said[1]["error"]["message"]
    assert said[2]["result"]["isError"] and set(asked) == {"GET /v1/contract"}


def test_each_list_of_tools_asks_nora_anew() -> None:
    with answering({"GET /v1/contract": (200, _document())}) as (server, asked):
        served = McpServer(Engine(base_url=server, token=TOKEN, caller="mcp"),
                           notices=io.StringIO())
        for _ in range(2):  # one after the other, so the second could use what the first read
            served.serve(io.BytesIO(_request("tools/list")), io.BytesIO())
    assert asked == ["GET /v1/contract"] * 2


@pytest.mark.parametrize(("status", "word"), [(401, "not_signed_in"), (502, "unavailable")])
def test_a_contract_that_cannot_be_read_is_an_error_and_never_an_empty_list(
    status: int, word: str,
) -> None:
    with answering({"GET /v1/contract": (status, {"error": "x"})}) as (server, _):
        listed, called = sorted(_talk(
            _request("tools/list"), _request("tools/call", {"name": "list_widgets"}, 2),
            server=server), key=lambda one: one["id"])
    assert word in listed["error"]["message"] and "result" not in listed
    assert called["result"]["isError"]
    assert called["result"]["structuredContent"]["outcome"] == word


@pytest.mark.parametrize(("name", "arguments", "asked"), [
    ("list_widgets", {"room": "r 1"}, "GET /v1/files/widgets?room=r+1"),
    ("list_widgets", {"room": None}, "GET /v1/files/widgets"),
    ("get_widgets", {"id": "a/b"}, "GET /v1/files/widgets/a%2Fb"),
    ("query_widgets", {"words": "x"}, "POST /v1/files/queries"),
])
@pytest.mark.parametrize(("outcome", "failed"), [
    ("ok", False), ("nothing_found", False), ("unavailable", True), ("complete", True)])
def test_a_read_is_an_error_unless_nora_could_tell(
    name: str, arguments: dict[str, Any], asked: str, outcome: str, failed: bool,
) -> None:
    said, requests = _called(name, arguments, {asked: (200, {"outcome": outcome})})
    assert (said["isError"], said["structuredContent"]["outcome"]) == (failed, outcome)
    assert requests == ["GET /v1/contract", asked]


@pytest.mark.parametrize(("name", "arguments", "why"), [
    ("list_widgets", {"colour": "red"}, "no argument colour"),
    ("list_widgets", {"room": {"a": 1}}, "does not take such a value"),
    ("list_widgets", {"room": ["a", "b"]}, "does not take such a value"),
    ("get_widgets", {}, "needs id"), ("get_widgets", {"id": 3}, "id must be text"),
    ("get_widgets", {"id": ".."}, "dot segment"), ("query_widgets", {}, "needs words"),
    ("do_files_rename", {}, "needs name"),
    ("do_files_rename", {"name": "x", "kind": "erase"}, "no argument kind"),
    ("do_files_rename", {"name": "x", "id": 3}, "id must be text"),
    ("do_files_rename", {"name": "x", "id": " "}, "must not be blank"),
])
def test_wrong_use_is_told_before_anything_but_the_contract_is_asked(
    name: str, arguments: dict[str, Any], why: str,
) -> None:
    said, asked = _called(name, arguments, {})
    assert said["isError"] and said["structuredContent"]["outcome"] == "wrong_use"
    assert why in said["structuredContent"]["why"] and asked == ["GET /v1/contract"]


@pytest.mark.parametrize("name", ["do_files_erase", "do_files_connect", "list_silent", "x"])
def test_a_tool_that_is_not_there_is_an_error_of_the_protocol(name: str) -> None:
    with answering({"GET /v1/contract": (200, _document())}) as (server, asked):
        (said,) = _talk(_request("tools/call", {"name": name}), server=server)
    assert said["error"]["code"] == -32602 and "no such tool" in said["error"]["message"]
    assert asked == ["GET /v1/contract"]


def test_a_read_route_closed_to_the_grant_is_denied_and_never_told_as_nothing_there() -> None:
    said, _ = _called("get_widgets", {"id": "w-1"}, {
        "GET /v1/files/widgets/w-1": (404, {"error": "not_found"})})
    assert said["isError"] and said["structuredContent"]["outcome"] == "denied"


@pytest.mark.parametrize("outcome", [
    "complete", "denied", "rejected", "unsupported", "incomplete", "unavailable", "ok", "new"])
def test_an_operation_is_an_error_unless_it_is_complete(outcome: str) -> None:
    said, _ = _called("do_files_rename", {"name": "x", "id": RECORD}, {
        "POST /v1/files/operations": (200, {"outcome": outcome, "payload": {"reason": "r"}})})
    told = said["structuredContent"]
    assert (said["isError"], told["outcome"]) == (outcome != "complete", outcome)
    # What Nora said about it is there either way, in her own shape or beside what failed.
    assert (told if outcome == "complete" else told["answer"])["payload"] == {"reason": "r"}


@pytest.mark.parametrize(("answer", "word"), [
    ((403, {"error": "fresh_proof_required"}), "fresh_proof_required"),
    ((403, {"error": "forbidden"}), "denied"), ((404, {"error": "not_found"}), "denied"),
    ((401, {"error": "unauthorized"}), "not_signed_in"), ((400, {"error": "bad"}), "wrong_use"),
])
def test_a_refusal_of_the_door_is_told_by_its_word(answer: tuple[int, Any], word: str) -> None:
    said, _ = _called("do_files_rename", {"name": "x"}, {"POST /v1/files/operations": answer})
    assert said["isError"] and said["structuredContent"]["outcome"] == word


def test_an_operation_whose_end_is_unknown_gives_the_id_that_asks_again() -> None:
    record = f"GET /v1/files/operations/{RECORD}"
    answers = {"POST /v1/files/operations": (502, None), record: (502, None)}

    class Ticking(Engine):
        def __init__(self) -> None:
            super().__init__(base_url=server, token=TOKEN, caller="mcp", sleep=self.wait,
                             clock=lambda: self.now)
            self.now = 0.0

        def wait(self, seconds: float) -> None:
            self.now += seconds

    with answering({"GET /v1/contract": (200, _document()), **answers}) as (server, asked):
        sink = io.BytesIO()
        McpServer(Ticking(), notices=io.StringIO()).serve(io.BytesIO(_request("tools/call", {
            "name": "do_files_rename", "arguments": {"name": "x", "id": RECORD}})), sink)
    said = json.loads(sink.getvalue())["result"]
    assert said["isError"] and said["structuredContent"]["outcome"] == "uncertain"
    assert said["structuredContent"]["operation_id"] == RECORD
    assert "asks again" in said["structuredContent"]["why"]
    assert asked.count("POST /v1/files/operations") == 1 and record in asked


@pytest.mark.parametrize(("name", "arguments", "word"), [
    ("list_widgets", {}, "unavailable"), ("do_files_rename", {"name": "x"}, "uncertain")])
def test_a_fault_of_the_server_itself_is_unknown_and_shows_no_trace(
    name: str, arguments: dict[str, Any], word: str,
) -> None:
    class Broken(Engine):
        def contract(self, *, again: bool = False) -> Contract:
            return Contract(_document(), caller="mcp")

        def _call(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError(TOKEN)

    sink, notices = io.BytesIO(), io.StringIO()
    McpServer(Broken(base_url="http://127.0.0.1:1", token=TOKEN, caller="mcp"),
              notices=notices).serve(
        io.BytesIO(_request("tools/call", {"name": name, "arguments": arguments})), sink)
    said = json.loads(sink.getvalue())["result"]
    assert said["isError"] and said["structuredContent"]["outcome"] == word
    assert "RuntimeError" in notices.getvalue()
    assert TOKEN not in sink.getvalue().decode() + notices.getvalue()


@pytest.mark.parametrize(("url", "may"), [
    ("https://nora.example", True), ("http://127.0.0.1:9", True), ("http://localhost:9", True),
    ("http://[::1]:9", True), ("http://nora.example", False), ("http://10.0.0.1", False),
    ("http://127.0.0.1.nora.example", False), ("https://me:hidden@nora.example", False),
    ("http://localhost@nora.example", False), ("https://nora.example/v1", False),
    ("ftp://nora.example", False), ("", False),
])
def test_a_grant_is_sent_over_tls_or_to_this_device_alone(url: str, may: bool) -> None:
    out, err = io.BytesIO(), io.StringIO()
    code = run_mcp(url=url, environ={"NORA_MCP_TOKEN": TOKEN}, stdin=io.BytesIO(), stdout=out,
                   stderr=err)
    assert (may_be_called(url), code) == (may, 0 if may else 2)
    assert out.getvalue() == b"" and "hidden" not in err.getvalue()


@pytest.mark.parametrize(("name", "environ", "code"), [
    ("NORA_MCP_TOKEN", {}, 4), ("NORA_MCP_TOKEN", {"NORA_MCP_TOKEN": " "}, 4),
    (TOKEN, {}, 4),  # the token given where its variable's name belongs
    ("NORA_OPERATOR_TOKEN", {"NORA_OPERATOR_TOKEN": TOKEN}, 2),
    ("NORA_MCP_TOKEN", {"NORA_MCP_TOKEN": TOKEN, "NORA_OPERATOR_TOKEN": TOKEN}, 2),
    ("OTHER", {"OTHER": TOKEN, "NORA_OPERATOR_TOKEN": "another"}, 0),
])
def test_only_a_grant_from_the_environment_is_used_and_no_credential_is_repeated(
    name: str, environ: dict[str, str], code: int,
) -> None:
    out, err = io.BytesIO(), io.StringIO()
    assert run_mcp(url="https://nora.example", token_env=name, environ=environ,
                   stdin=io.BytesIO(_request("ping")), stdout=out, stderr=err) == code
    assert bool(out.getvalue()) == (code == 0) and TOKEN not in err.getvalue()


def test_a_token_given_as_an_argument_is_not_taken_for_its_variables_name() -> None:
    command = ["mcp", "--url", "https://nora.example"]
    named = build_parser().parse_args([*command, "--token-env", "X"])
    assert "X" in vars(named).values()
    with pytest.raises(SystemExit) as refused:
        build_parser().parse_args([*command, "--token", TOKEN])
    assert refused.value.code == 2
