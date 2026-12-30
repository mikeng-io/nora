"""A bridge without its credential or account waits, and Nora takes that for no fault
(docs/design/platform/README.md «Without an account», platform/liveness.md «Start-up»)."""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.app.source_health import AdapterHealthRecorder
from nora.domain.models import ConversationTarget
from nora.domain.platform_state import NOT_SET_UP
from nora.domain.ports import AdapterHealth
from nora.domain.self_presence import transport_state
from nora.domain.source_health import STATUS_SCOPE
from nora.obs.health import LLMState, build_health_app, measure_health
from nora.obs.health_api import _parts_from_measurement
from nora.obs.metrics import Metrics
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.contract import OwnAccountItem
from nora.platform.bridge.serving import bridge_services, not_set_up_part
from nora.platform.registry import AdapterRegistry
from nora.subject.platform_bridge import SaidByPlatform, StandInBridge
from nora.web.v1.services import issue_service_credential
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse
from tests.ports import lease_port

ROOT = Path(__file__).resolve().parents[2]
_CREDENTIAL, _RECOGNISER = issue_service_credential()
_AUTH = {"Authorization": f"Bearer {_CREDENTIAL}"}
_SET_UP = StandInBridge("telegram", SaidByPlatform(account=OwnAccountItem(
    id="999", name="Nora", accounts=["999"])))


def _waiting() -> web.Application:
    return not_set_up_part("telegram", services=bridge_services(_RECOGNISER))


@pytest.fixture
async def waiting():
    server = TestServer(_waiting())
    await server.start_server()
    yield server
    await server.close()


async def _never_wait(_seconds: float) -> None:
    raise AssertionError("a bridge that is not set up was waited for")


async def _never_up(_platform: str) -> bool:
    return False


async def _was_up(_platform: str) -> bool:
    return True


async def _no_record(_platform: str) -> bool:
    raise ConnectionError("the database is away")


async def _registry(server: TestServer, *, was_up=_never_up) -> AdapterRegistry:
    platforms = SimpleNamespace(telegram=SimpleNamespace(
        enabled=True, mode="bridge", base_url=str(server.make_url("")).rstrip("/")))
    return await AdapterRegistry.from_config(
        platforms, metrics=Metrics(), bridge_credentials={"telegram": _CREDENTIAL},
        was_up=was_up, sleep=_never_wait)


async def test_a_waiting_bridge_is_healthy_and_says_it_is_not_set_up(aiohttp_client):
    client = await aiohttp_client(_waiting())
    assert (await client.get("/ready")).status == 200
    health = await (await client.get("/v1/system/health", headers=_AUTH)).json()
    said = {part["id"]: (part["state"], part.get("reason")) for part in health["payload"]["items"]}
    assert said["session"] == said["sign-in"] == ("unavailable", "not_set_up")
    accounts = await (await client.get("/v1/platform/own-accounts", headers=_AUTH)).json()
    assert accounts["outcome"] == "unavailable", "never an account list that is empty"


async def test_a_waiting_bridge_cannot_say_whether_it_holds_a_file(waiting):
    async with BridgeCalls(BridgeEndpoint(str(waiting.make_url("")), _CREDENTIAL)) as calls:
        with pytest.raises(BridgeUnavailableError):
            await calls.get_file("some-key")  # None would say there is no such file
        with pytest.raises(BridgeUnavailableError):
            await calls.put_file(str(uuid4()), b"bytes")


async def test_a_waiting_bridge_leaves_every_act_to_be_asked_again(waiting):
    async with BridgeCalls(BridgeEndpoint(str(waiting.make_url("")), _CREDENTIAL)) as calls:
        for kind, said in (("relink", {}), ("send", {
            "authority": {"kind": "live_invocation", "id": "app"}, "direct": False,
            "subject": "1", "text": "hello",
        })):
            outcome, _item = await calls.submit({"id": str(uuid4()), "kind": kind, **said})
            assert outcome == "unavailable", f"{kind}: `unsupported` would never be asked again"


async def test_nora_starts_beside_a_waiting_bridge_and_takes_it_for_no_fault(waiting):
    registry = await _registry(waiting)

    adapter = registry.get("telegram")
    assert registry.state_of("telegram") == "not_set_up"
    assert registry.identities == {}
    sent = await adapter.send(
        target=ConversationTarget("telegram", "1", "group"), text="hello")
    assert not sent.ok
    health = await adapter.health()
    assert (health.connected, health.degraded) == (False, False)
    assert transport_state(health) == "not_running"


async def test_a_bridge_that_is_given_its_credential_goes_live_without_nora_restarting(waiting):
    registry = await _registry(waiting)
    port = waiting.port
    assert port is not None
    set_up: list[TestServer] = []

    async def give_it_the_credential(_seconds: float) -> None:
        await waiting.close()
        server = TestServer(_SET_UP.part(bridge_services(_RECOGNISER)), port=port)
        await server.start_server()
        set_up.append(server)

    async with asyncio.timeout(10):
        await registry.recover_forever(sleep=give_it_the_credential)

    assert registry.state_of("telegram") == "live"
    assert registry.identity_for("telegram").primary == "999"
    await set_up[0].close()


async def test_a_waiting_platform_is_told_as_not_set_up_and_never_recorded_as_down(waiting):
    registry = await _registry(waiting)
    written: list[tuple[str, str]] = []

    class _Log:
        async def record(self, *, scope, outcome, **_kwargs):
            written.append((scope, outcome))
            return True

    await AdapterHealthRecorder(log=_Log(), metrics=Metrics()).sample(
        await registry.get("telegram").health())
    measured = await measure_health(
        adapters=registry.adapters, registry=registry, store=_Store(), doctrine_store=_Doctrine())

    assert written == [(STATUS_SCOPE, NOT_SET_UP)], "for Status only, and no outage"
    part = next(p for p in _parts_from_measurement(measured) if p.id == "platform.telegram")
    assert (part.state, part.reason) == ("unavailable", "not_set_up")


async def test_health_is_well_with_nothing_set_up_and_not_when_one_that_is_set_up_is_away(
    waiting, aiohttp_client,
):
    registry = await _registry(waiting)

    async def status(adapters) -> int:
        app = build_health_app(
            adapter=None, adapters=adapters, registry=registry, store=_Store(),
            doctrine_store=_Doctrine(), metrics=Metrics(), started_at=0.0, llm_state=LLMState())
        client = await aiohttp_client(app)
        return (await client.get("/health")).status

    assert await status(registry.adapters) == 200
    registry.states["signal"] = "degraded"
    assert await status({**registry.adapters, "signal": _Away()}) == 503


async def _told(registry: AdapterRegistry, aiohttp_client) -> tuple:
    """What is recorded, shown and answered of the one platform there is."""
    written: list[tuple[str, str]] = []

    class _Log:
        async def record(self, *, outcome, detail, **_kwargs):
            written.append((outcome, detail))
            return True

    health = await registry.get("telegram").health()
    await AdapterHealthRecorder(log=_Log(), metrics=Metrics()).sample(health)
    app = build_health_app(
        adapter=None, adapters=registry.adapters, registry=registry, store=_Store(),
        doctrine_store=_Doctrine(), metrics=Metrics(), started_at=0.0, llm_state=LLMState())
    response = await (await aiohttp_client(app)).get("/health")
    said = (await response.json())["platforms"]["telegram"]
    return written, transport_state(health), (response.status, said["degraded"], said["detail"])


def _lost(reason: str) -> tuple:
    return [("signed_out", reason)], "needs_a_person", (503, True, reason)


async def test_a_platform_that_loses_its_credential_while_nora_runs_is_signed_out(
    aiohttp_client,
):
    server = TestServer(_SET_UP.part(bridge_services(_RECOGNISER)))
    await server.start_server()
    port = server.port
    assert port is not None
    registry = await _registry(server)  # nothing on record yet: she saw it live herself
    assert registry.state_of("telegram") == "live"

    await server.close()
    again = TestServer(_waiting(), port=port)
    await again.start_server()
    try:
        assert await _told(registry, aiohttp_client) == _lost("account_lost")
    finally:
        await again.close()


@pytest.mark.parametrize(("record", "reason"), [
    (_was_up, "account_lost"), (_no_record, "account_unread"),
])
async def test_after_a_restart_a_platform_that_was_up_is_signed_out_not_new(
    waiting, aiohttp_client, record, reason,
):
    registry = await _registry(waiting, was_up=record)

    assert registry.state_of("telegram") == "degraded"
    assert await _told(registry, aiohttp_client) == _lost(reason)
    assert not (await registry.get("telegram").send(
        target=ConversationTarget("telegram", "1", "group"), text="hello")).ok


async def test_a_record_that_reads_again_clears_the_doubt_about_a_new_platform(waiting):
    registry = await _registry(waiting, was_up=_no_record)
    registry.get("telegram")._was_up = functools.partial(_never_up, "telegram")

    async def once(_seconds: float) -> None:
        if registry.state_of("telegram") == "not_set_up":
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(10):
            await registry.recover_forever(sleep=once)
    assert (await registry.get("telegram").health()).detail == "not_set_up"


class _Store:
    async def stats(self):
        return {"messages": 0}


class _Doctrine:
    def get(self):
        return SimpleNamespace(sha256="0" * 64)


class _Away:
    platform = "signal"

    async def health(self):
        return AdapterHealth(platform="signal", connected=False, degraded=True)


def _entry(path: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location("_waiting_entry", ROOT / "deploy" / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look themselves up here
    spec.loader.exec_module(module)
    return module


def _nothing_given(monkeypatch, tmp_path, port: int) -> None:
    # What compose hands a bridge of a platform nothing was given for: the infrastructure's
    # settings, and every one of the platform's own empty.
    for name in list(os.environ):
        if name.startswith(("NORA_BRIDGE_", "SIGNAL_", "DISCORD_", "TELEGRAM_")):
            monkeypatch.delenv(name)
    for name, value in {
        "NORA_BRIDGE_PORT": str(port), "SIGNAL_ACCOUNT": "", "DISCORD_BOT_TOKEN": "",
        "TELEGRAM_BOT_TOKEN": "", "NORA_BRIDGE_ACCOUNT_KEY": "",
        "NORA_BRIDGE_CORRELATION_KEY": "00" * 32,
        "DATABASE_URL": "postgresql+asyncpg://nobody@127.0.0.1:1/none",
        "NORA_BRIDGE_INTAKE_URL": "http://127.0.0.1:1",
        "NORA_BRIDGE_INTAKE_CREDENTIAL": "",
        "NORA_BRIDGE_JOURNAL": str(tmp_path / "journal.jsonl"),
        "NORA_BRIDGE_RECOGNISER": _RECOGNISER,
        "NORA_BRIDGE_CONTROLLER_RECOGNISER": issue_service_credential()[1],
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(("path", "start"), [
    ("signal-bridge/wrapper.py", lambda module: module.supervise()),
    ("discord-bridge/entry.py", lambda module: module.main()),
    ("telegram-bridge/entry.py", lambda module: module.serving(dict(os.environ))),
])
async def test_each_bridge_without_its_credential_stays_up_and_starts_nothing_else(
    path, start, monkeypatch, tmp_path,
):
    async def no_child(*_args, **_kwargs):
        raise AssertionError("the platform's own machinery was started")

    port = lease_port()
    _nothing_given(monkeypatch, tmp_path, port)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_child)
    running = asyncio.ensure_future(start(_entry(path)))
    try:
        async with asyncio.timeout(10), aiohttp.ClientSession() as session:
            while True:
                assert not running.done(), running.exception()
                try:
                    async with session.get(
                        f"http://127.0.0.1:{port}/v1/system/health", headers=_AUTH,
                    ) as response:
                        items = (await response.json())["payload"]["items"]
                        assert response.status == 200
                        assert {part.get("reason") for part in items} >= {"not_set_up"}
                        break
                except aiohttp.ClientConnectorError:
                    await asyncio.sleep(0.02)
        assert not running.done()
        assert not (tmp_path / "journal.jsonl").exists()
    finally:
        running.cancel()
        await asyncio.wait({running})


@pytest.mark.parametrize(("path", "credential"), [
    ("discord-bridge/entry.py", "DISCORD_BOT_TOKEN"),
    ("telegram-bridge/entry.py", "TELEGRAM_BOT_TOKEN"),
])
def test_a_bridge_given_its_credential_still_wants_its_account_key(
    path, credential, monkeypatch, tmp_path,
):
    _nothing_given(monkeypatch, tmp_path, 1)
    monkeypatch.setenv(credential, "given")
    with pytest.raises(SystemExit, match="NORA_BRIDGE_ACCOUNT_KEY"):
        # Discord's entry refuses as it is read, Telegram's as it starts.
        _entry(path).serving(dict(os.environ))


@pytest.mark.parametrize(("path", "credential"), [
    ("discord-bridge/entry.py", "DISCORD_BOT_TOKEN"),
    ("telegram-bridge/entry.py", "TELEGRAM_BOT_TOKEN"),
])
def test_a_bridge_given_its_credential_and_account_key_wants_its_intake_credential(
    path, credential, monkeypatch, tmp_path,
):
    _nothing_given(monkeypatch, tmp_path, 1)
    monkeypatch.setenv(credential, "given")
    monkeypatch.setenv("NORA_BRIDGE_ACCOUNT_KEY", "acct-1")
    with pytest.raises(SystemExit, match="NORA_BRIDGE_INTAKE_CREDENTIAL"):
        _entry(path).serving(dict(os.environ))
