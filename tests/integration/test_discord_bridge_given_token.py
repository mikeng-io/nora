"""Discord's bridge without a token of its own, with the real entry, custody, private door and
`discord.py` against a stand-in for Discord: it waits, connects with what was given to Nora, and
lets go of everything when that is paused, replaced or taken away."""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import json
import logging
import sys
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import discord
import pytest
import yarl
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer
from sqlalchemy.engine import make_url

import nora.platform.bridge.own_credential as own_credential
from nora.app.api import build_private_door
from nora.app.connection_trials import _discord
from nora.app.own_credential_api import OwnCredentials, own_credentials_route
from nora.domain.api import ContractName, ServiceRegistration
from nora.obs.metrics import Metrics
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.web.v1.services import Services, issue_service_credential
from tests.infra.test_connection_operations_door import (
    Nora,
    logins,  # noqa: F401 — the fixture
    nora,  # noqa: F401 — the fixture
)
from tests.integration.test_bridge_entry_smoke import _write_config
from tests.ports import lease_port

ROOT = Path(__file__).resolve().parents[2]
HERS, RENEWED, ANOTHERS = "planted.hers.first", "planted.hers.second", "planted.another.bot"
HER_ID = "7001700170"
NORAS, NORAS_RECOGNISER = issue_service_credential()
ASKS, ASKS_RECOGNISER = issue_service_credential()
BRIDGE = ServiceRegistration("discord-bridge", frozenset({ContractName.SYSTEM}),
                             connection="discord")


def _json(said: Any, *, status: int = 200) -> web.Response:
    """As Discord sends it, without a charset: its library takes anything else for text."""
    return web.Response(body=json.dumps(said).encode(), content_type="application/json",
                        status=status)


@dataclass
class Discord:
    """As much of it as a bot needs to sign in and be connected."""

    bots: dict[str, dict[str, Any]] = field(default_factory=lambda: {
        HERS: {"id": HER_ID, "username": "her_bot"},
        RENEWED: {"id": HER_ID, "username": "her_bot"},
        ANOTHERS: {"id": "7002700270", "username": "other_bot"}})
    #: The token of each Gateway connection there is, and of each there was.
    connected: list[str] = field(default_factory=list)
    gone: list[str] = field(default_factory=list)

    def _user(self, token: str) -> dict[str, Any]:
        return {"discriminator": "0", "avatar": None, "bot": True, **self.bots[token]}

    async def rest(self, request: web.Request) -> web.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bot ")
        if token not in self.bots:
            return _json({"message": "401: Unauthorized", "code": 0}, status=401)
        if request.path.endswith("/users/@me"):
            return _json(self._user(token))
        if request.path.endswith("/applications/@me"):
            return _json({
                "id": self.bots[token]["id"], "name": "made up", "description": "", "icon": None,
                "bot_public": False, "bot_require_code_grant": False, "verify_key": "",
                "owner": self._user(token)})
        return _json([])

    async def gateway(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json(
            {"op": 10, "d": {"heartbeat_interval": 40_000}, "s": None, "t": None})
        token = ""
        async for frame in socket:
            said = frame.json() if frame.type is WSMsgType.TEXT else {}
            if said.get("op") == 2:
                token = said["d"]["token"]
                self.connected.append(token)
                await socket.send_json({"op": 0, "t": "READY", "s": 1, "d": {
                    "session_id": "made-up", "resume_gateway_url": str(request.url.origin()),
                    "user": self._user(token), "guilds": [],
                    "application": {"id": self.bots[token]["id"], "flags": 0}}})
        self.connected.remove(token)
        self.gone.append(token)
        return socket


@dataclass
class World:
    nora: Nora
    discord: Discord
    bridge: asyncio.Task[None]
    url: str
    login: str
    hidden: list[tuple[str, list[str]]]

    async def until(self, holds: Callable[[], Awaitable[bool]]) -> None:
        async with asyncio.timeout(30):
            while not await holds():
                assert not self.bridge.done(), self.bridge.exception()
                await asyncio.sleep(0.02)

    async def account(self) -> str | None:
        """Whose account the bridge says it has now."""
        async with BridgeCalls(BridgeEndpoint(self.url, NORAS)) as calls:
            try:
                return str((await calls.own_accounts())[0]["id"])
            except BridgeUnavailableError:
                return None

    async def session(self) -> str | None:
        """Why there is no session, as the bridge's health tells it."""
        async with BridgeCalls(BridgeEndpoint(self.url, NORAS)) as calls:
            try:
                return str((await calls.health())["session"].get("reason"))
            except BridgeUnavailableError:
                return None

    async def connects_with(self, token: str) -> None:
        async def holds() -> bool:
            return self.discord.connected == [token] and await self.account() == HER_ID
        await self.until(holds)

    async def plays(self) -> None:
        """The player is there, which comes after the connection: one, and no earlier one's."""
        async def holds() -> bool:
            return _watches() == 1
        await self.until(holds)

    async def waits(self) -> None:
        async def holds() -> bool:
            return await self.session() == "not_set_up"
        await self.until(holds)

    async def database_logins(self) -> int:
        """The connections to this database that the bridge's own login of it holds."""
        [[count]] = await self.nora.sql(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND usename = :login", login=self.login)
        return int(count)


def _watches() -> int:
    """The player's look at the audio controllers, which runs for as long as its bridge."""
    return Counter(getattr(task.get_coro(), "__qualname__", "")
                   for task in asyncio.all_tasks())["MusicWatch._loop"]


@pytest.fixture
async def world(
    nora: Nora, logins: dict[str, str], tmp_path: Path, example_config_path: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    there = Discord()
    app = web.Application()
    app.router.add_get("/", there.gateway)
    app.router.add_route("*", "/api/v10/{rest:.*}", there.rest)
    stand_in = TestServer(app)
    await stand_in.start_server()
    base = str(stand_in.make_url("/api/v10"))
    monkeypatch.setattr(discord.gateway.DiscordWebSocket, "DEFAULT_GATEWAY",
                        yarl.URL(str(stand_in.make_url("/"))))
    monkeypatch.setattr(discord.http.Route, "BASE", base)  # which the entry sets for the process
    nora.main._trials["discord"] = functools.partial(_discord, base_url=base)

    own = OwnCredentials(nora.main._custody, nora.main._desk)
    nora.main._bridges = own.at_host
    private = TestServer(build_private_door(
        routes=(own_credentials_route(own),), metrics=Metrics(), token="operator-of-this-test",  # noqa: S106
        services=Services([(BRIDGE, ASKS_RECOGNISER)])))
    await private.start_server()

    hidden: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(own_credential, "never_log",
                        lambda secret: hidden.append((secret, list(there.connected))))
    monkeypatch.setattr(own_credential, "WAITING_SECONDS", 0.05)
    monkeypatch.setattr(own_credential, "RUNNING_SECONDS", 0.05)
    port = lease_port()
    monkeypatch.setattr(sys, "argv", ["entry.py", "--config", str(_write_config(
        example_config_path, tmp_path / "config.toml", sidecar_endpoint="http://127.0.0.1:1",
        music_enabled=True))])
    spec = importlib.util.spec_from_file_location(
        "given_discord_entry", ROOT / "deploy/discord-bridge/entry.py")
    assert spec is not None and spec.loader is not None
    entry = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, entry)
    spec.loader.exec_module(entry)
    bridge = asyncio.create_task(entry.serving({
        "DISCORD_BOT_TOKEN": "", "DISCORD_API_BASE": base,
        "DATABASE_URL": logins["discord_bridge"],
        "NORA_BRIDGE_PORT": str(port), "NORA_BRIDGE_ACCOUNT_KEY": "dc-1",
        "NORA_BRIDGE_RECOGNISER": NORAS_RECOGNISER,
        "NORA_BRIDGE_JOURNAL": str(tmp_path / "journal" / "discord.jsonl"),
        "NORA_BRIDGE_PROJECTION_DIR": str(tmp_path / "projection"),
        "NORA_BRIDGE_CORRELATION_KEY": "00" * 32,
        "NORA_BRIDGE_INTAKE_URL": "http://127.0.0.1:1", "NORA_BRIDGE_INTAKE_CREDENTIAL": "made-up",
        "NORA_BRIDGE_CONNECTION_URL": str(private.make_url("")),
        "NORA_BRIDGE_CONNECTION_CREDENTIAL": ASKS}))
    try:
        yield World(nora, there, bridge, f"http://127.0.0.1:{port}",
                    str(make_url(logins["discord_bridge"]).username), hidden)
    finally:
        bridge.cancel()
        await asyncio.wait({bridge})
        await private.close()
        await stand_in.close()


async def _connected(world: World) -> None:
    given = await world.nora.give("discord", HERS)
    await world.nora.main.once()
    accepted = await world.nora.ask(
        "accept_account", "discord", trying=given["id"], account="@her_bot")
    assert await world.nora.done(accepted) == ("complete", None)
    await world.connects_with(HERS)


async def test_the_bridge_waits_connects_and_lets_go_of_everything_with_each_change(
    world: World, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    await world.waits()
    assert (world.discord.connected, await world.database_logins()) == ([], 0)
    assert not (tmp_path / "journal").exists()

    await _connected(world)
    assert world.hidden[0] == (HERS, []), "hidden from the log before Discord was asked"
    await world.plays()
    assert await world.database_logins() > 0

    async def let_go(*, was: str) -> None:
        await world.waits()
        assert (world.discord.connected, world.discord.gone[-1]) == ([], was)
        assert (_watches(), await world.database_logins()) == (0, 0)

    paused = await world.nora.ask("pause_connection", "discord")
    assert await world.nora.done(paused) == ("complete", None)
    await let_go(was=HERS)
    resumed = await world.nora.ask("resume_connection", "discord")
    assert await world.nora.done(resumed) == ("complete", None)
    await world.connects_with(HERS)

    assert await world.nora.done(await world.nora.give("discord", RENEWED)) == ("complete", None)
    await world.connects_with(RENEWED)
    await world.plays()
    assert world.discord.gone == [HERS, HERS]

    ended = await world.nora.ask("disconnect", "discord")
    assert await world.nora.done(ended) == ("complete", None)
    await let_go(was=RENEWED)
    assert "planted." not in caplog.text


async def test_the_token_of_another_bot_is_refused_and_the_bridge_goes_on(world: World) -> None:
    await _connected(world)
    other = await world.nora.give("discord", ANOTHERS)
    assert await world.nora.done(other) == ("rejected", "other_account")
    assert (world.discord.connected, world.discord.gone) == ([HERS], [])

    ended = await world.nora.ask("disconnect", "discord")
    assert await world.nora.done(ended) == ("complete", None)
    await world.waits()
    again = await world.nora.give("discord", ANOTHERS)
    assert await world.nora.done(again) == ("rejected", "other_account")
    assert ANOTHERS not in world.discord.gone
