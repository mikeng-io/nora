"""Each Python bridge hands its journal over by the one route its settings name, and over
`intake` its own publisher reaches the real private door and a real Postgres with no Redis
(docs/design/platform/README.md, «Inbound» 4). Telegram confirms an update only once it is
journaled, and keeps capturing while Nora holds its journal."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import itertools
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.api import build_private_door, private_operations
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.obs.metrics import Metrics
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.intake import IntakeProducer, IntakeSettings
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
from nora.platform.telegram.bot_api import BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.testing.telegram_bot_api import FakeBotApi
from nora.web.v1.services import Services, issue_service_credential

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "example-account"
BRIDGES = ("discord", "signal", "telegram")
CREDENTIALS = {platform: issue_service_credential() for platform in BRIDGES}
BEARER = "generated-bearer"
TOKEN = "7000000001:GENERATEDfakeTokenValue_0123456789abc"  # noqa: S105 — generated
BOT_ID, GROUP, SENDER = 7000000001, -1009000000001, 5000000101
_modules = itertools.count()


def _load(relative: str) -> ModuleType:
    """A deploy entry, loaded afresh so it reads the environment it is given now."""
    spec = importlib.util.spec_from_file_location(f"entry_{next(_modules)}", ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass in it looks its module up here
    spec.loader.exec_module(module)
    return module


SIGNAL = _load("deploy/signal-bridge/wrapper.py")
_ROUTES = {"NORA_REDIS_URL", "NORA_BRIDGE_INTAKE_URL", "NORA_BRIDGE_INTAKE_CREDENTIAL"}


def _env(tmp_path: Path, **route: str) -> dict[str, str]:
    return {
        "NORA_BRIDGE_ACCOUNT_KEY": ACCOUNT, "NORA_BRIDGE_API_TOKEN": "generated-bearer",
        "DISCORD_BOT_TOKEN": "generated-discord-token", "TELEGRAM_BOT_TOKEN": TOKEN,
        "SIGNAL_ACCOUNT": "+00000000001", "DATABASE_URL": "postgresql+asyncpg://n@db/n",
        "NORA_BRIDGE_JOURNAL": str(tmp_path / "journal.log"),
        "NORA_BRIDGE_CORRELATION_KEY": "00" * 32, **route,
    }


def _settings_read_by(bridge: str, env: dict[str, str], monkeypatch) -> IntakeSettings | None:
    """What the bridge's own entry reads from this environment when it starts."""
    if bridge == "telegram":
        intake: IntakeSettings | None = _load(
            "deploy/telegram-bridge/entry.py").config_from_env(env).intake
        return intake
    for name in _ROUTES:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    if bridge == "signal":
        return SIGNAL.BridgeConfig.from_env().intake
    return _load("deploy/discord-bridge/entry.py").INTAKE


@pytest.mark.parametrize("bridge", BRIDGES)
def test_each_bridge_hands_over_by_the_route_its_settings_name(bridge, tmp_path, monkeypatch):
    queue = _settings_read_by(bridge, _env(tmp_path, NORA_REDIS_URL="redis://r"), monkeypatch)
    intake = _settings_read_by(bridge, _env(
        tmp_path, NORA_BRIDGE_INTAKE_URL="http://nora.invalid",
        NORA_BRIDGE_INTAKE_CREDENTIAL="generated"), monkeypatch)
    assert queue is None
    assert intake == IntakeSettings("http://nora.invalid", "generated")


@pytest.mark.parametrize("bridge", BRIDGES)
@pytest.mark.parametrize("route", [
    {},
    {"NORA_REDIS_URL": "redis://r", "NORA_BRIDGE_INTAKE_URL": "http://nora.invalid",
     "NORA_BRIDGE_INTAKE_CREDENTIAL": "generated"},
], ids=["neither", "both"])
def test_each_bridge_set_to_both_routes_or_neither_refuses_to_start(
    bridge, route, tmp_path, monkeypatch,
):
    with pytest.raises(SystemExit, match="exactly one"):
        _settings_read_by(bridge, _env(tmp_path, **route), monkeypatch)


@pytest.fixture
async def door(clean_pg_url, aiohttp_client):
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    services = Services([(ServiceRegistration(
        name=f"{platform}-bridge", contracts=frozenset({ContractName.INTAKE}),
        kinds=frozenset({"intake.event"}), sources=frozenset({platform}),
        platform_account=f"{platform}:{ACCOUNT}"), recogniser)
        for platform, (_credential, recogniser) in CREDENTIALS.items()])
    client = await aiohttp_client(build_private_door(
        routes=(), metrics=Metrics(), token="", services=services,
        operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
            store=store)))))
    yield SimpleNamespace(store=store, url=str(client.server.make_url("")))
    await store._engine.dispose()


def _envelope(platform: str, n: int) -> Envelope:
    room = "-1009000000001" if platform == "telegram" else "room-1"
    source = canonical_source_key(platform, ACCOUNT, room, "message", str(n))
    return Envelope(
        platform=platform, account_key=ACCOUNT, kind="message", source_key=source,
        event_id=event_id(source, key=b"generated-key", key_version=1), conversation_id=room,
        conversation_type="group", sender_id="300", sender_name=None, sent_ms=n,
        received_ms=n, queued_ms=n, time_quality="upstream",
        message=message_to_dict(NormalizedMessage(
            platform=platform, conversation_id=room, conversation_type="group",
            sender_id="300", sender_name=None, timestamp=n, body=f"line {n}", raw={})))


def _telegram_config(tmp_path: Path, intake: IntakeSettings | None) -> TelegramBridgeConfig:
    return TelegramBridgeConfig(
        account_key=ACCOUNT, api_token=BEARER, bot_token=TOKEN,
        api_base="http://telegram.invalid", port=0, redis_url="", database_url="",
        journal_path=tmp_path / "telegram.jsonl", projection_dir=tmp_path / "proj",
        correlation_key=b"generated-key", key_version=1, intake=intake)


async def _confirmed(offsets: list[Any], update_id: int) -> bool:
    return any(isinstance(o, int) and o > update_id for o in offsets)


async def _health(bridge: TelegramBridge, field: str) -> Any:
    return json.loads((await bridge.get_health(None)).text)[field]  # type: ignore[arg-type]


async def _until(check: Callable[[], Awaitable[Any]]) -> None:
    """Wait for polled state: a row in the store, or an offset the fake was sent."""
    for _ in range(500):
        if await check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition never reached")


Built = tuple[JournalCaptureSink, Callable[[], Awaitable[None]], IntakeProducer, Any]


def _build(bridge: str, intake: IntakeSettings, tmp_path: Path, store: SqlBridgeStore) -> Built:
    """The bridge's capture sink and publish loop, made as its entry makes them."""
    if bridge == "discord":
        journal = Journal(tmp_path / "journal.log")
        producer = intake.producer(tmp_path / "journal.log")
        publisher = JournalPublisher(journal=journal, producer=producer, metrics=Metrics())
        sink = JournalCaptureSink(journal=journal, publisher=publisher)
        return sink, publisher.run, producer, publisher.stop
    if bridge == "signal":
        cfg = SIGNAL.BridgeConfig(
            account_key=ACCOUNT, token=BEARER, signal_http="http://signal.invalid",
            signal_account="+00000000001", port=0, redis_url="", database_url="",
            journal_path=tmp_path / "journal.log", attach_dir=tmp_path / "attach",
            projection_dir=tmp_path / "proj", correlation_key=b"generated-key",
            key_version=1, intake=intake)
        signal = SIGNAL.Bridge(cfg, store=store, redis_client=None)
        return signal._sink, signal.replay_journal, signal.producer, signal.stop_replay
    telegram = TelegramBridge(_telegram_config(tmp_path, intake), api=BotApi(TOKEN),
                              redis_client=None, store=store)
    return telegram._sink, telegram.publish, telegram.producer, telegram.close


@pytest.mark.parametrize("bridge", BRIDGES)
async def test_each_bridges_own_publisher_hands_an_event_over_through_intake(
    bridge, door, tmp_path,
):
    intake = IntakeSettings(door.url, CREDENTIALS[bridge][0])
    sink, publish, producer, stop = _build(bridge, intake, tmp_path, door.store)
    envelope = _envelope(bridge, 1000)
    task = asyncio.ensure_future(publish())
    try:
        await sink.capture(envelope)
        await _until(lambda: door.store.event(envelope.event_id))
    finally:
        result = stop()
        if asyncio.iscoroutine(result):
            await result
        await task
        await producer.close()
    assert isinstance(producer, IntakeProducer)
    assert json.loads(producer.spool.position_path.read_text())["offset"] >= 1


async def test_telegram_confirms_only_journaled_updates_and_captures_while_nora_holds_them(
    door, tmp_path, aiohttp_server,
):
    fake = FakeBotApi(token=TOKEN, bot_id=BOT_ID)
    fake.add_chat({"id": GROUP, "type": "supergroup", "title": "Sample room"})
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "telegram.json").write_text(json.dumps(
        {"revision": 1, "enabled": True, "rooms": [str(GROUP)], "dm_allowed_senders": []}))
    api = str((await aiohttp_server(fake.app())).make_url("")).rstrip("/")
    held = IntakeSettings(door.url, issue_service_credential()[0])
    bridge = TelegramBridge(_telegram_config(tmp_path, held), api=BotApi(TOKEN, base_url=api),
                            redis_client=None, store=door.store)
    user = {"id": SENDER, "is_bot": False, "first_name": "Ash"}
    last = 0
    for n in (1, 2):
        last = fake.push(message={"message_id": 40 + n, "date": 1767000000, "from": user,
                                  "chat": {"id": GROUP, "type": "supergroup"},
                                  "text": f"held line {n}"})
    tasks = [asyncio.ensure_future(bridge.capture()), asyncio.ensure_future(bridge.publish())]
    journal = Journal(tmp_path / "telegram.jsonl")
    try:
        await _until(lambda: _confirmed(fake.offsets, last))
        journaled = [r["envelope"]["message"]["body"] for r in journal.recover()
                     if "envelope" in r]
        assert journaled == ["held line 1", "held line 2"]
        # The publisher runs beside the capture, so its first refusal may come after the confirms.
        await _until(lambda: _health(bridge, "intake_refused"))
        assert await _health(bridge, "intake_refused") == "not_signed_in"
        assert await _health(bridge, "degraded") is True
        assert await door.store.event(journal.recover()[-1]["envelope"]["event_id"]) is None
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task
        await bridge.close()
        await bridge.producer.close()
