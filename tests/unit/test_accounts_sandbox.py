"""The social bridge on the accounts sandbox (docs/design/social/accounts.md): the real bridge, the
real `accountsd` and a stand-in for `opencli`, so what crosses between them is what is tested."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
from collections.abc import AsyncIterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from nora.domain.api import ContractName, ServiceRegistration
from nora.infra.social import OpenCliBridgeClient
from nora.infra.social.__main__ import build_bridge
from nora.infra.social.accounts_sandbox import AccountsSandbox
from nora.infra.social.bridge_server import SocialBridge
from nora.web.v1.services import Services, issue_service_credential

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "accountsd", ROOT / "deploy/accounts-sandbox/accountsd.py")
assert _spec is not None and _spec.loader is not None
accountsd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(accountsd)

NORA, NORA_KNOWN = issue_service_credential()
BRIDGE, BRIDGE_KNOWN = issue_service_credential()
ALIVE = {"ok": True, "data": [{"site": "twitter", "logged_in": False}]}
# What OpenCLI 2.2.0 said over a frozen Chrome, exit 0 (measured 26 Dec 2026).
FROZEN = {"ok": True, "data": [{"site": "twitter", "status": "error", "logged_in": ""}]}


class World:
    """One sandbox and the bridge in front of it."""

    def __init__(self, directory: Path) -> None:
        self.directory, self.restarts = directory, 0
        self.says("check", ALIVE)
        self.says("read", {"ok": True, "data": {"screen_name": "nasa", "bio": "space"}})
        program = directory / "opencli"
        program.write_text(
            f'#!/bin/sh\ncd "{directory}"\nwhat=read; [ "$1" = auth ] && what=check\n'
            'echo "$@" >> asked\n[ -f $what.slow ] && exec sleep 30\ncat $what.json\n'
            'exit "$(cat $what.code)"\n')
        program.chmod(0o755)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), accountsd.handler(
            accountsd.recogniser_digest(BRIDGE_KNOWN), accountsd.OpenCli(str(program)),
            self._restart))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.sandbox = AccountsSandbox(
            url=self.url, credential=BRIDGE, start_seconds=0.3, poll_seconds=0.05)
        self.heals = False

    def says(self, what: str, body: Any, code: int = 0) -> None:
        (self.directory / f"{what}.json").write_text(json.dumps(body))
        (self.directory / f"{what}.code").write_text(str(code))

    def asked(self) -> list[str]:
        return (self.directory / "asked").read_text().splitlines()

    def _restart(self) -> None:
        self.restarts += 1
        if self.heals:
            self.says("check", ALIVE)

    async def repaired(self) -> None:
        assert self.sandbox._repair is not None
        await self.sandbox._repair


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[tuple[World, str]]:
    it = World(tmp_path)
    nora = ServiceRegistration(name="nora", contracts=frozenset({ContractName.SOURCES}))
    bridge = SocialBridge(
        callers=Services([(nora, NORA_KNOWN)]), sandbox=it.sandbox, timeout_seconds=1.0)
    front = TestServer(bridge.app())
    await front.start_server()
    yield it, str(front.make_url("")).rstrip("/")
    await front.close()
    it.server.shutdown()
    it.server.server_close()


async def _read(url: str, credential: str = NORA) -> dict[str, Any]:
    client = OpenCliBridgeClient(bridge_url=url, credential=credential)
    return await client.read(platform="x", what="profile", target="nasa", limit=5)


async def _health(url: str) -> dict[str, Any]:
    async with ClientSession() as session, session.get(f"{url}/health") as response:
        return await response.json()


async def test_a_read_reaches_opencli_and_comes_back_out_of_its_envelope(world) -> None:
    it, url = world
    said = await _read(url)
    assert said["status"] == "ok" and "space" in said["text"]
    assert it.asked() == ["twitter profile nasa -f json"]
    assert await _health(url) == {"ok": True, "sandbox": "ok"}


@pytest.mark.parametrize("credential", ["", BRIDGE], ids=["none", "of-another"])
async def test_a_caller_the_bridge_does_not_know_reads_nothing(world, credential: str) -> None:
    it, url = world
    assert (await _read(url, credential))["status"] == "unavailable"
    assert not (it.directory / "asked").exists()


@pytest.mark.parametrize("path", ["/run", "/check", "/restart"])
async def test_the_sandbox_answers_the_social_bridge_alone(world, path: str) -> None:
    it, _ = world
    for credential in ("", f"Bearer {NORA}", BRIDGE):
        async with ClientSession() as session, session.post(
                it.url + path, json={"args": ["x"], "seconds": 1},
                headers={"Authorization": credential}) as response:
            assert response.status == 401
    assert it.restarts == 0 and not (it.directory / "asked").exists()


def test_what_the_machine_starts_gets_its_proxy_and_neither_wayland_nor_the_recogniser() -> None:
    env = {"ACCOUNTS_RECOGNISER": BRIDGE_KNOWN, "WAYLAND_DISPLAY": "wayland-0",
           "HTTPS_PROXY": "http://proxy"}
    assert accountsd.settle(env) == accountsd.recogniser_digest(BRIDGE_KNOWN)
    assert env == {"HTTPS_PROXY": "http://proxy", "DISPLAY": accountsd.DISPLAY}


async def test_a_frozen_browser_is_started_again_and_reads_go_on(world) -> None:
    it, url = world
    (it.directory / "read.slow").touch()
    it.says("check", FROZEN)
    it.heals = True
    assert (await _read(url))["status"] == "unavailable"
    await it.repaired()
    assert it.restarts == 1
    (it.directory / "read.slow").unlink()
    assert (await _read(url))["status"] == "ok"
    assert (await _health(url))["sandbox"] == "ok"


async def test_a_restart_that_did_not_help_is_not_repeated_until_something_answered(world) -> None:
    it, url = world
    (it.directory / "read.slow").touch()
    it.says("check", FROZEN)
    for _ in range(2):
        assert (await _read(url))["status"] == "unavailable"
        await it.repaired()
        assert (await _health(url))["sandbox"] == "unavailable"
    assert it.restarts == 1
    it.says("check", ALIVE)
    await _read(url)
    await it.repaired()
    it.says("check", FROZEN)
    await _read(url)
    await it.repaired()
    assert it.restarts == 2


async def test_a_browser_that_is_only_starting_is_left_to_start(world) -> None:
    it, url = world
    (it.directory / "read.slow").touch()
    it.says("check", FROZEN)
    it.sandbox._poll_seconds = 1.0
    assert (await _read(url))["status"] == "unavailable"
    await asyncio.sleep(0.5)
    it.says("check", ALIVE)
    await it.repaired()
    assert it.restarts == 0 and (await _health(url))["sandbox"] == "ok"


async def test_a_slow_site_over_a_living_browser_restarts_nothing(world) -> None:
    it, url = world
    (it.directory / "read.slow").touch()
    assert (await _read(url))["status"] == "unavailable"
    await it.repaired()
    assert it.restarts == 0 and (await _health(url))["sandbox"] == "ok"


async def test_a_read_that_waits_behind_a_slow_one_restarts_nothing(world) -> None:
    it, _ = world
    (it.directory / "read.slow").touch()
    it.says("check", FROZEN)
    _, (code, _, why) = await asyncio.gather(
        it.sandbox._ask("/run", {"args": ["twitter"], "seconds": 1.5}, 5),
        _later(it.sandbox(["twitter"], 0.2)))
    assert (code, why) == (None, "busy")
    assert it.sandbox._repair is None and it.restarts == 0


async def _later(asked: Any) -> Any:
    await asyncio.sleep(0.4)
    return await asked


async def test_signed_out_is_an_answer_and_restarts_nothing(world) -> None:
    it, url = world
    it.says("read", {"ok": False, "error": {"code": "AUTH_REQUIRED"}}, code=77)
    assert (await _read(url))["status"] == "unavailable"
    assert it.sandbox._repair is None and it.restarts == 0


@pytest.mark.parametrize("answer", ["elsewhere", "endless"])
async def test_an_answer_no_sandbox_gives_is_followed_nowhere(aiohttp_server, answer: str) -> None:
    reached = []

    async def run(_request: web.Request) -> web.Response:
        if answer == "elsewhere":
            raise web.HTTPTemporaryRedirect("/other")
        return web.Response(body=b" " * 10_000_001 + b'{"code": 0, "out": "x", "err": ""}')

    async def other(_request: web.Request) -> web.Response:
        reached.append(1)
        return web.json_response({"code": 0, "out": "x", "err": ""})

    app = web.Application()
    app.router.add_post("/run", run)
    app.router.add_post("/other", other)
    server = await aiohttp_server(app)
    sandbox = AccountsSandbox(url=str(server.make_url("")), credential=BRIDGE)
    assert await sandbox._ask("/run", {}, 5) == (None, "", "")
    assert not reached


async def test_a_sandbox_that_is_gone_makes_a_read_unavailable(world) -> None:
    it, url = world
    it.server.shutdown()
    it.server.server_close()
    assert (await _read(url))["status"] == "unavailable"
    await it.repaired()
    assert (await _health(url))["sandbox"] == "unavailable"


def test_the_bridge_refuses_to_start_on_the_sandbox_without_its_credentials() -> None:
    env = {"NORA_ACCOUNTS_SANDBOX_URL": "http://sandbox",
           "NORA_ACCOUNTS_SANDBOX_CREDENTIAL": BRIDGE, "NORA_SOCIAL_BRIDGE_RECOGNISER": NORA_KNOWN}
    build_bridge(env)
    for name in ("NORA_ACCOUNTS_SANDBOX_CREDENTIAL", "NORA_SOCIAL_BRIDGE_RECOGNISER"):
        with pytest.raises(SystemExit, match=name):
            build_bridge({**env, name: ""})
    with pytest.raises(SystemExit, match="a credential each"):
        build_bridge({**env, "NORA_SOCIAL_BRIDGE_RECOGNISER": BRIDGE_KNOWN})
