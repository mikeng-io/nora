"""`nora mcp` as an outside model meets it: the MCP SDK's own client starts the real command and
speaks to it over standard input and output, and it calls Nora's public door over real HTTP."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from mcp import ClientSession, MCPError
from mcp.client.stdio import StdioServerParameters, stdio_client

from nora.app.api import build_public_door
from nora.domain.api import CallerKind, OperationOutcome
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.infra.ory import HydraClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import CollectionRoute, OperationRoute
from nora.web.v1.contract import build_contract_document
from tests.hang_guard import ends
from tests.web.test_client_sign_ins_v1 import HydraAnswers
from tests.web.test_command_line_v1 import NORA, Desk

ROOT = Path(__file__).resolve().parents[2]
GRANTED = "files.rename"
#: In the process's environment too, where it must be left alone.
OPERATOR = "synthetic-operator-token-001"


class OpenedDesk(Desk):
    """The desk with its collection and all of its kinds opened to MCP."""

    def routes(self) -> tuple[CollectionRoute[Any], ...]:
        return tuple(replace(route, callers=route.callers | {CallerKind.MCP})
                     for route in super().routes())

    def operations(self) -> tuple[OperationRoute, ...]:
        return tuple(replace(route, callers=route.callers | {CallerKind.MCP})
                     for route in super().operations())

    def contract_of_the_grant(self) -> dict[str, Any]:
        """What the door tells an MCP client: the opened reads and the kinds it was granted."""
        granted = tuple(
            replace(route, kinds=tuple(
                spec for spec in route.kinds if f"{route.contract.value}.{spec.kind}" == GRANTED),
                unsupported=frozenset())
            for route in self.operations())
        return build_contract_document(self.routes(), operations=granted)


@pytest.fixture
def desk() -> OpenedDesk:
    return OpenedDesk()


@pytest.fixture
async def door(desk: OpenedDesk, aiohttp_server: Any) -> AsyncIterator[SimpleNamespace]:
    """The public door, which knows the token as alice's MCP grant for one operation kind."""
    hydra, bindings = HydraAnswers(), FakeBindingStore()
    bindings.people["alice"] = ManagedPerson("alice", PersonLifecycle.ACTIVE)
    issuer = web.Application()
    issuer.router.add_route("*", "/{tail:.*}", hydra.answer)
    server = await aiohttp_server(issuer)

    @web.middleware
    async def contract(request: web.Request, handler: Any) -> Any:
        answer = await handler(request)
        if request.path == "/v1/contract" and answer.status != 401:
            return web.json_response(desk.contract_of_the_grant())
        return answer

    async with aiohttp.ClientSession() as http:
        app = build_public_door(
            routes=desk.routes(), operations=desk.operations(), metrics=Metrics(),
            bindings=bindings, sessions=FakeSessionAuthority(),
            portal_origin="https://portal.example",
            issuer=HydraClient(http, str(server.make_url("")).rstrip("/")), issuer_url=NORA,
            resource_url=NORA, fresh_proof_seconds=300, statements=FakeStatementRecord())
        app.middlewares.insert(0, contract)
        app.middlewares.insert(0, desk.network)
        runner = await serve(app, 0, host="127.0.0.1")
        yield SimpleNamespace(
            url=f"http://127.0.0.1:{runner.addresses[0][1]}",
            token=hydra.approve("model", "alice", kinds=[GRANTED], client_class="mcp"))
        await runner.cleanup()


@asynccontextmanager
async def connected(url: str, token: str, errors: Path) -> AsyncIterator[ClientSession]:
    """A session of the SDK's client with `nora mcp`, already begun."""
    command = StdioServerParameters(
        command=sys.executable, args=["-m", "nora", "mcp", "--url", url], cwd=ROOT,
        env={"NORA_MCP_TOKEN": token, "NORA_OPERATOR_TOKEN": OPERATOR})
    with errors.open("w") as errlog:
        async with stdio_client(command, errlog=errlog) as (reads, writes), \
                ClientSession(reads, writes) as session:
            await session.initialize()
            yield session


async def test_an_outside_model_reads_and_changes_nora_within_its_grant(
    desk: OpenedDesk, door: SimpleNamespace, tmp_path: Path,
) -> None:
    desk.outcome = OperationOutcome.PENDING
    with ends(120):
        async with connected(door.url, door.token, tmp_path / "errors") as session:
            assert session.initialize_result is not None
            assert session.initialize_result.server_info.name == "nora"
            await session.send_ping()
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert set(tools) == {
                "list_gadgets", "get_gadgets", "query_gadgets", "do_files_rename"}
            hints = {name: tool.annotations for name, tool in tools.items()}
            assert all(hint is not None and hint.read_only_hint is (name != "do_files_rename")
                       for name, hint in hints.items())

            listed = await session.call_tool("list_gadgets", {"room": "r 1", "tag": ["a", "b"]})
            got = await session.call_tool("get_gadgets", {"id": "w-1"})
            missing = await session.call_tool("get_gadgets", {"id": "w-2"})
            found = await session.call_tool("query_gadgets", {"words": "a private name"})
            renamed = await session.call_tool(
                "do_files_rename", {"subject": "w-1", "name": "new", "revision": 3})
            with pytest.raises(MCPError, match="no such tool") as refused:
                await session.call_tool("do_files_erase", {"subject": "w-1"})

    assert not (listed.is_error or got.is_error or missing.is_error or found.is_error)
    assert listed.structured_content["payload"]["items"][0]["id"] == "w-1"
    assert (desk.asked[0].params.room, desk.asked[0].params.tag) == ("r 1", ["a", "b"])
    assert got.structured_content["payload"]["label"] == "alpha"
    assert missing.structured_content["outcome"] == "nothing_found"
    assert desk.asked[1].params.words == "a private name"
    assert not any("private" in url for url in desk.urls)

    assert not renamed.is_error and renamed.structured_content["outcome"] == "complete"
    assert desk.reads == 2 and desk.callers == [("mcp", "alice")]
    assert [(done.kind, done.name) for done in desk.applied] == [("rename", "new")]

    assert refused.value.code == -32602 and len(desk.applied) == 1
    said = (tmp_path / "errors").read_text()
    assert door.url in said and door.token not in said and OPERATOR not in said


async def test_what_nora_cannot_or_will_not_do_reaches_the_model_as_an_error(
    desk: OpenedDesk, door: SimpleNamespace, tmp_path: Path,
) -> None:
    rename = {"subject": "w-1", "name": "new", "revision": 3}
    desk.reason = "stale_revision"
    outcomes = (OperationOutcome.UNAVAILABLE, OperationOutcome.REJECTED, OperationOutcome.DENIED,
                OperationOutcome.INCOMPLETE)
    with ends(120):
        async with connected(door.url, door.token, tmp_path / "errors") as session:
            for outcome in outcomes:
                desk.outcome = outcome
                said = await session.call_tool("do_files_rename", rename)
                assert said.is_error and said.structured_content["outcome"] == outcome.value
            malformed = await session.call_tool("do_files_rename", {**rename, "revision": "x"})
            assert malformed.is_error and malformed.structured_content["outcome"] == "wrong_use"
    assert len(desk.applied) == len(outcomes)


async def test_a_token_nora_does_not_know_opens_no_tool(
    desk: OpenedDesk, door: SimpleNamespace, tmp_path: Path,
) -> None:
    with ends(120):
        async with connected(door.url, "unknown-token", tmp_path / "errors") as session:
            said = await session.call_tool("list_gadgets", {})
            assert said.is_error and said.structured_content["outcome"] == "not_signed_in"
    assert "unknown-token" not in (tmp_path / "errors").read_text() and desk.asked == []


def test_an_interrupt_ends_a_server_that_waits_for_its_client() -> None:
    with ends(120), subprocess.Popen(
            [sys.executable, "-m", "nora", "mcp", "--url", "https://nora.example"], cwd=ROOT,
            env={**os.environ, "NORA_MCP_TOKEN": "synthetic"}, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
            process.stdin.flush()
            assert process.stdout.readline() == b'{"jsonrpc":"2.0","id":1,"result":{}}\n'
            process.send_signal(signal.SIGINT)
            assert process.wait() == -signal.SIGINT
        finally:
            process.kill()  # one that goes on would hold up the end of this test
