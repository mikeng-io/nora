"""Exercise each production HTTP application with an authenticated probe."""
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from redis.asyncio import Redis

from nora.analytics.__main__ import _health_app as analytics_health
from nora.obs.health import LLMState, build_health_app
from nora.obs.metrics import Metrics
from nora.platform.bridge.projection import _fleet_health_app
from nora.platform.discord.bridge_app import DiscordBridge
from nora.presence.__main__ import _health_app as presence_health
from nora.testing import FakeMemoryStore, FakeRecordStore
from tests.fakes import SinkSender

API_TOKEN = "generated-test-service-token"  # noqa: S105 — generated fixture


def _nora_app():
    return build_health_app(
        adapter=SinkSender(), store=FakeRecordStore(), honcho=FakeMemoryStore(),
        doctrine_store=SimpleNamespace(get=lambda: SimpleNamespace(sha256="generated")),
        metrics=Metrics(), started_at=0.0, llm_state=LLMState(),
    )


def _signal_app(tmp_path, redis):
    wrapper = runpy.run_path(str(
        Path(__file__).resolve().parents[3] / "deploy/signal-bridge/wrapper.py"
    ))
    cfg = wrapper["BridgeConfig"](
        account_key="signal-test", token=API_TOKEN, signal_http="http://signal.test",
        signal_account="generated-account", port=0, redis_url="", database_url="",
        journal_path=tmp_path / "journal.jsonl", attach_dir=tmp_path / "attachments",
        projection_dir=tmp_path, correlation_key=b"fixture", key_version=1,
    )

    async def rpc(method, params):
        assert method == "getUserStatus"
        assert params == {}
        return {"registered": True}

    return wrapper["Bridge"](
        cfg, rpc_client=rpc, redis_client=redis, store=SimpleNamespace(),
    ).routes()


@pytest.mark.parametrize("service", [
    "nora", "presence", "analytics", "bridge-projection", "signal-bridge", "discord-bridge",
])
async def test_metrics_route_is_gone(service, tmp_path, aiohttp_client, unused_tcp_port):
    if service == "nora":
        app = _nora_app()
    elif service == "presence":
        app = presence_health()
    elif service == "analytics":
        app = analytics_health(
            SimpleNamespace(subjects=[], units=[], runner=None, reload_files=None),
        )
    elif service == "bridge-projection":
        app = _fleet_health_app([SimpleNamespace(platform="signal", status=lambda: {"ok": True})])
    elif service == "signal-bridge":
        async with Redis(host="127.0.0.1", port=unused_tcp_port) as redis:
            app = _signal_app(tmp_path, redis)
    else:
        app = DiscordBridge(
            api_token=API_TOKEN, account_key="discord-test",
            client=SimpleNamespace(is_ready=lambda: True, is_closed=lambda: False),
        ).routes()
    client = await aiohttp_client(app)
    headers = {"Authorization": f"Bearer {API_TOKEN}"}

    assert (await client.get("/metrics", headers=headers)).status == 404
    assert (await client.get("/health", headers=headers)).status == 200
    if service == "bridge-projection":
        assert (await client.get("/live")).status == 200
