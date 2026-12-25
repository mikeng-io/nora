"""Real HTTP scrapes read the registry that durable capture increments."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import redis.asyncio as aioredis
from aiohttp.test_utils import TestClient, TestServer
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.ext.asyncio import create_async_engine

from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.obs.metrics import Metrics
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.queue import StreamProducer
from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
from nora.platform.discord.bridge_app import DiscordBridge
from nora.subject.platform_bridge import StandInBridge
from nora.web.v1.services import Services
from tests.integration.test_signal_bridge_routes import wrapper


@asynccontextmanager
async def producer(platform, tmp_path, monkeypatch, *, metrics):
    env = {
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
    cfg = wrapper.BridgeConfig.from_env()
    redis = aioredis.from_url(cfg.redis_url)
    engine = create_async_engine(cfg.database_url)
    if platform == "signal":
        bridge = wrapper.Bridge(
            cfg, store=SqlBridgeStore(engine), redis_client=redis, metrics=metrics)
        sink = bridge._sink
    else:
        journal = Journal(cfg.journal_path)
        publisher = JournalPublisher(
            journal=journal, producer=StreamProducer(redis, cfg.stream), metrics=metrics)
        sink = JournalCaptureSink(journal=journal, publisher=publisher, metrics=metrics)
        bridge = DiscordBridge(
            services=Services(), voice_token="", account_key=cfg.account_key,
            client=SimpleNamespace(), capture=sink, publisher=publisher,
            journal=journal, metrics=metrics)
        bridge.attach(records=StandInBridge("discord").records)
    client = TestClient(TestServer(bridge.routes()))
    await client.start_server()
    try:
        yield client, sink
    finally:
        await client.close()
        await engine.dispose()
        await redis.aclose()


def captured_count(text, platform):
    return sum(
        sample.value
        for family in text_string_to_metric_families(text)
        for sample in family.samples
        if sample.name == "nora_bridge_queue_events_total"
        and sample.labels == {"platform": platform, "event": "captured"}
    )


@pytest.mark.parametrize("platform", ["signal", "discord"])
async def test_the_durable_capture_counter_can_be_scraped_by_who_asks(
    platform, tmp_path, monkeypatch,
):
    async with producer(platform, tmp_path, monkeypatch, metrics=Metrics()) as (http, sink):
        before = await http.get("/metrics")
        assert before.status == 200
        assert captured_count(await before.text(), platform) == 0
        envelope = Envelope(
            platform=platform, account_key="generated-account", kind="message",
            source_key="generated-source", event_id="generated-event",
            conversation_id="generated-room", conversation_type="group",
            sender_id="generated-sender", sender_name=None, sent_ms=1,
            received_ms=1, queued_ms=1, time_quality="upstream", message={})
        assert await sink.capture(envelope)
        after = await http.get("/metrics")
        assert after.status == 200
        assert "version=0.0.4" in after.headers["Content-Type"]
        assert captured_count(await after.text(), platform) == 1


@pytest.mark.parametrize("platform", ["signal", "discord"])
async def test_missing_metric_registry_reports_unavailable(platform, tmp_path, monkeypatch):
    async with producer(platform, tmp_path, monkeypatch, metrics=None) as (http, _):
        assert (await http.get("/metrics")).status == 503
