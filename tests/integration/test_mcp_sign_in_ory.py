"""Integration: `nora mcp login`, `nora mcp` and `nora mcp logout`, the real commands, against the
real pinned Hydra and Kratos and the real public door. The test plays the person's browser, and the
MCP SDK's own client the outside model."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from asyncio.subprocess import PIPE, Process
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from yarl import URL

from nora.clients.login import COMMAND_LINE_SIGN_INS
from nora.clients.mcp_login import MCP_SIGN_INS
from nora.infra.ory.hydra import APPROVAL_MARK
from tests.hang_guard import ends
from tests.integration.test_client_sign_in_ory import (
    _nora_login,
    _own_sign_ins,
    _World,
    _world,
)
from tests.web.test_mcp_server_v1 import OpenedDesk

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
#: In each command's environment, where it must be left alone.
OPERATOR = "synthetic-operator-token-001"
RENAME = {"subject": "w-1", "name": "new", "revision": 3}


@pytest.fixture(autouse=True)
def _own_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    monkeypatch.setenv("NORA_MCP_SIGN_IN_DIR", str(tmp_path / "mcp-sign-ins"))
    monkeypatch.setenv("NORA_OPERATOR_TOKEN", OPERATOR)
    monkeypatch.delenv("NORA_MCP_TOKEN", raising=False)


async def _nora(*arguments: str) -> Process:
    return await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora", "mcp", *arguments, cwd=ROOT, stdin=PIPE, stdout=PIPE,
        stderr=PIPE)


async def _ended(process: Process) -> tuple[int, str]:
    out, err = await process.communicate()
    return process.returncode or 0, (out + err).decode()


async def _begun(world: _World, *arguments: str) -> tuple[Process, str]:
    """A login that waits, and the address it asks the person to open."""
    login = await _nora("login", world.server, "--no-browser", *arguments)
    assert login.stderr is not None
    while line := (await login.stderr.readline()).decode():
        if line.startswith("http"):
            return login, line.strip()
    raise AssertionError(await _ended(login))


async def _decide(world: _World, address: str, **decision: Any) -> dict[str, Any]:
    """Alpha's browser: signed in, shown the client, deciding, and sent back to the command."""
    consent = await world.alpha.login_to_consent(address)
    status, shown = await world.alpha.post("consent", {"challenge": consent})
    assert status == 200, shown
    status, decided = await world.alpha.post("decision", {
        "challenge": consent, "client_id": shown["client"]["id"], "approve": True, **decision})
    assert status == 200, decided
    async with world.http.get(URL(decided["redirect_to"], encoded=True),
                              allow_redirects=False) as onward:
        back = onward.headers["Location"]
    assert back.startswith(parse_qs(urlsplit(address).query)["redirect_uri"][0] + "?")
    async with world.http.get(URL(back, encoded=True)) as page:
        assert page.status == 200 and "close this page" in await page.text()
    return shown


async def _registered(world: _World, client_id: str) -> tuple[int, dict[str, Any]]:
    async with world.http.get(f"{world.hydra.admin_url}/admin/clients/{client_id}") as resp:
        return resp.status, await resp.json()


@asynccontextmanager
async def _connected(world: _World, errors: Path) -> AsyncIterator[ClientSession]:
    """The SDK's client with `nora mcp`, which is given no token and has only what is kept."""
    command = StdioServerParameters(
        command=sys.executable, args=["-m", "nora", "mcp", "--url", world.server], cwd=ROOT,
        env=dict(os.environ))
    with errors.open("w") as errlog:
        async with stdio_client(command, errlog=errlog) as (reads, writes), \
                ClientSession(reads, writes) as session:
            await session.initialize()
            yield session


def _kept(world: _World) -> dict[str, Any]:
    record: dict[str, Any] = json.loads(MCP_SIGN_INS.file_for(world.server).read_text())
    return record


async def test_a_person_lets_a_model_in_by_the_browser_it_renews_and_is_signed_out_again(
    tmp_path: Path,
) -> None:
    desk, errors = OpenedDesk(), tmp_path / "errors"
    with ends(300):
        async with _world(tmp_path, routes=desk.routes(), operations=desk.operations()) as world:
            login, address = await _begun(world, "--kind", "files.rename", "--name", "My model")
            shown = await _decide(world, address)
            code, said = await _ended(login)
            assert code == 0 and "files.rename" in said, said
            assert (shown["client_class"], shown["kinds"], shown["client"]["name"]) == (
                "mcp", ["files.rename"], "My model")

            path, first = MCP_SIGN_INS.file_for(world.server), _kept(world)
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert COMMAND_LINE_SIGN_INS.by_name() == {}
            status, client = await _registered(world, first["client_id"])
            assert (status, client["audience"], set(client["grant_types"])) == (
                200, [world.server], {"authorization_code", "refresh_token"})
            [back] = client["redirect_uris"]
            assert urlsplit(back).hostname == "127.0.0.1" and urlsplit(back).path == "/callback"

            async with _connected(world, errors) as session:
                tools = {tool.name for tool in (await session.list_tools()).tools}
                assert tools == {"list_gadgets", "get_gadgets", "query_gadgets", "do_files_rename"}
                assert not (await session.call_tool("list_gadgets", {})).is_error
                assert not (await session.call_tool("do_files_rename", RENAME)).is_error
                assert desk.callers == [("mcp", "person_alpha")]

                # It ran out: several calls at once renew it one time, and all go through.
                MCP_SIGN_INS.save(world.server, {**first, "expires_at": 0})
                answers = await asyncio.gather(*(
                    session.call_tool("list_gadgets", {}) for _ in range(4)))
                assert not any(answer.is_error for answer in answers)
                second = _kept(world)
                assert second["access_token"] != first["access_token"]
                assert second["refresh_token"] != first["refresh_token"]
                seen = await world.introspect(second["access_token"])
                assert (seen["aud"], seen["ext"][APPROVAL_MARK]["client_class"],
                        seen["ext"][APPROVAL_MARK]["kinds"]) == (
                    [world.server], "mcp", ["files.rename"])

                # The door refuses what it is given before that has run out: renewed the same way.
                MCP_SIGN_INS.save(world.server, {**second, "access_token": "ory_at_invented"})
            async with _connected(world, errors) as session:
                assert not (await session.call_tool("do_files_rename", RENAME)).is_error
                third = _kept(world)
                assert third["refresh_token"] != second["refresh_token"]
                assert len(await _own_sign_ins(world)) == 1

                code, said = await _ended(await _nora("logout", world.server))
                assert code == 0 and "signed out" in said and not path.exists()
                assert (await _registered(world, first["client_id"]))[0] == 404
                assert not (await world.introspect(third["access_token"]))["active"]
                applied = len(desk.applied)
                after = await session.call_tool("do_files_rename", RENAME)
                assert after.is_error
                assert after.structured_content["outcome"] == "not_signed_in"
                assert len(desk.applied) == applied
            code, said = await _ended(await _nora("--url", world.server))
            assert code == 4 and "nora mcp login" in said
    told = errors.read_text()
    for secret in (OPERATOR, *(kept[name] for kept in (first, second, third) for name in (
            "access_token", "refresh_token", "registration_access_token"))):
        assert secret not in told


async def test_a_refused_login_leaves_nothing_and_one_ended_in_nora_cannot_renew(
    tmp_path: Path,
) -> None:
    desk = OpenedDesk()
    with ends(300):
        async with _world(tmp_path, routes=desk.routes(), operations=desk.operations()) as world:
            # The command line's sign-in at the same Nora, which reads more, is no way in.
            await _nora_login(world)
            code, said = await _ended(await _nora("--url", world.server))
            assert code == 4 and "no MCP sign-in" in said, said

            login, address = await _begun(world)
            shown = await _decide(world, address, approve=False)
            code, said = await _ended(login)
            assert code == 5 and "refused in the browser" in said
            assert not MCP_SIGN_INS.file_for(world.server).exists()
            assert (await _registered(world, shown["client"]["id"]))[0] == 404

            login, address = await _begun(world)  # it names no kind, so it reads alone
            assert (await _decide(world, address))["kinds"] == []
            assert (await _ended(login))[0] == 0
            async with _connected(world, tmp_path / "errors") as session:
                tools = {tool.name for tool in (await session.list_tools()).tools}
                assert tools == {"list_gadgets", "get_gadgets", "query_gadgets"}

                [ours] = [item for item in await _own_sign_ins(world)
                          if item["claimed_name"] == "nora mcp"]
                async with world.http.delete(
                        f"{world.hydra.admin_url}/admin/oauth2/auth/sessions/consent",
                        params={"consent_request_id": ours["id"]}) as resp:
                    assert resp.status == 204
                asked = len(desk.asked)
                ended = await session.call_tool("list_gadgets", {})
                assert ended.is_error and len(desk.asked) == asked
                assert ended.structured_content["outcome"] == "not_signed_in"
                assert "nora mcp login" in ended.structured_content["why"]
            code, said = await _ended(await _nora("logout", world.server))
            assert code == 0, said
            assert COMMAND_LINE_SIGN_INS.token(world.server)[0] is not None
