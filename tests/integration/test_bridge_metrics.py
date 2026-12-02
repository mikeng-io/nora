"""Durable capture records its event and the bridge authenticates health reads."""

import json
import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import redis.asyncio as aioredis
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import create_async_engine

from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.queue import StreamProducer
from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
from nora.platform.discord.bridge_app import DiscordBridge
from nora.testing.metrics import metric_readback
from tests.integration.test_bridge_entry_smoke import _DOTENV
from tests.integration.test_signal_bridge_routes import wrapper

API_TOKEN = "generated-current-bearer"  # noqa: S105 — generated fixture
LEGACY_TOKEN = "generated-legacy-bearer"  # noqa: S105 — generated fixture


@asynccontextmanager
async def producer(platform, tmp_path, monkeypatch, *, metrics, api_override=API_TOKEN):
    env = {
        "NORA_BRIDGE_API_TOKEN": API_TOKEN,
        "NORA_BRIDGE_TOKEN": LEGACY_TOKEN,
        "NORA_BRIDGE_ACCOUNT_KEY": "generated-account",
        "NORA_BRIDGE_JOURNAL": str(tmp_path / "journal.jsonl"),
        "NORA_BRIDGE_CORRELATION_KEY": "11" * 32,
        "NORA_BRIDGE_ATTACH_DIR": str(tmp_path / "attachments"),
        "NORA_BRIDGE_PROJECTION_DIR": str(tmp_path / "projection"),
        "SIGNAL_ACCOUNT": "generated-signal-account",
        "NORA_REDIS_URL": "redis://127.0.0.1:9/0",
        "DATABASE_URL": "postgresql+asyncpg://127.0.0.1:9/generated",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    if api_override is None:
        monkeypatch.delenv("NORA_BRIDGE_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("NORA_BRIDGE_API_TOKEN", api_override)
    async def signal_rpc(method, params):
        assert method == "getUserStatus"
        assert params == {}
        return {"registered": True}

    cfg = wrapper.BridgeConfig.from_env()
    redis = aioredis.from_url(cfg.redis_url)
    engine = create_async_engine(cfg.database_url)
    if platform == "signal":
        bridge = wrapper.Bridge(
            cfg, store=SqlBridgeStore(engine), redis_client=redis,
            rpc_client=signal_rpc, metrics=metrics)
        sink = bridge._sink
    else:
        journal = Journal(cfg.journal_path)
        publisher = JournalPublisher(
            journal=journal, producer=StreamProducer(redis, cfg.stream), metrics=metrics)
        sink = JournalCaptureSink(journal=journal, publisher=publisher, metrics=metrics)
        bridge = DiscordBridge(
            api_token=cfg.token, account_key=cfg.account_key,
            client=SimpleNamespace(is_ready=lambda: True, is_closed=lambda: False),
            capture=sink, publisher=publisher,
            journal=journal)
    client = TestClient(TestServer(bridge.routes()))
    await client.start_server()
    try:
        yield client, sink
    finally:
        await client.close()
        await engine.dispose()
        await redis.aclose()


def rendered_service_bearers(tmp_path, api_override):
    root = Path(__file__).resolve().parents[2]
    values = {
        **_DOTENV, "NORA_BRIDGE_TOKEN": LEGACY_TOKEN,
        "SIGNOZ_CLICKHOUSE_PASSWORD": "11" * 32,
        "SIGNOZ_POSTGRES_PASSWORD": "22" * 32, "SIGNOZ_JOURNAL_GID": "0",
        "NORA_DEPLOYMENT_ENVIRONMENT": "generated-test",
    }
    if api_override is not None:
        values["NORA_BRIDGE_API_TOKEN"] = api_override
    else:
        values.pop("NORA_BRIDGE_API_TOKEN", None)
    envfile = tmp_path / "generated.env"
    envfile.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    clean_env = {k: v for k, v in os.environ.items()
                 if not k.startswith(("NORA_", "SIGNOZ_"))}
    result = subprocess.run(  # noqa: S603 — fixed public Compose path
        ["docker", "compose", "--env-file", str(envfile), "-f", str(root / "docker-compose.yml"),
         "config", "--format", "json"],
        env=clean_env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, "generated Compose render failed"
    application = json.loads(result.stdout)["services"]
    return {
        application[platform + "-bridge"]["environment"]["NORA_BRIDGE_API_TOKEN"]
        for platform in ("signal", "discord", "whatsapp", "instagram")
    }


@pytest.mark.parametrize("platform", ["signal", "discord"])
@pytest.mark.parametrize("api_override", [None, "", API_TOKEN])
async def test_durable_capture_records_an_event_with_the_configured_service_bearer(
    recorded_metrics,
    platform, api_override, tmp_path, monkeypatch,
):
    bearer = api_override or LEGACY_TOKEN
    assert rendered_service_bearers(tmp_path, api_override) == {bearer}
    wrong_bearer = LEGACY_TOKEN if api_override else API_TOKEN
    metrics = metric_readback()
    async with producer(platform, tmp_path, monkeypatch, metrics=metrics,
                        api_override=api_override) as (http, sink):
        for headers in ({}, {"Authorization": f"Bearer {wrong_bearer}"}):
            assert (await http.get("/health", headers=headers)).status == 401
        response = await http.get("/health", headers={"Authorization": f"Bearer {bearer}"})
        assert response.status == 200
        assert (await response.json())["ok"] is True
        assert recorded_metrics.get(
            'nora.bridge.queue.events', platform=platform, event="captured",
        ) == 0
        envelope = Envelope(
            platform=platform, account_key="generated-account", kind="message",
            source_key="generated-source", event_id="generated-event",
            conversation_id="generated-room", conversation_type="group",
            sender_id="generated-sender", sender_name=None, sent_ms=1,
            received_ms=1, queued_ms=1, time_quality="upstream", message={})
        assert await sink.capture(envelope)
        assert recorded_metrics.get(
            'nora.bridge.queue.events', platform=platform, event="captured",
        ) == 1


@pytest.mark.parametrize("deployment_environment", [None, "", "generated-test"])
def test_backend_rejects_unknown_deployment_environment(tmp_path, deployment_environment):
    values = {"SIGNOZ_CLICKHOUSE_PASSWORD": "generated-clickhouse",
              "SIGNOZ_POSTGRES_PASSWORD": "generated-postgres", "SIGNOZ_JOURNAL_GID": "0"}
    if deployment_environment is not None:
        values["NORA_DEPLOYMENT_ENVIRONMENT"] = deployment_environment
    envfile = tmp_path / "generated.env"
    envfile.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("NORA_", "SIGNOZ_"))}
    path = Path(__file__).resolve().parents[2] / "deploy/signoz/deployment/compose.yaml"
    result = subprocess.run(  # noqa: S603 — actual Compose interpolation, generated values only
        ["docker", "compose", "--env-file", str(envfile), "-f", str(path), "config", "--quiet"],
        env=env, capture_output=True, text=True, check=False)
    if deployment_environment:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "NORA_DEPLOYMENT_ENVIRONMENT" in result.stderr
