"""Nora starts from a settings file with no `[platforms.signal]`, whatever else is on."""

from __future__ import annotations

import asyncio
import base64
import time
import tomllib
from pathlib import Path

import pytest
import tomli_w

from nora.__main__ import build_app
from nora.platform.bridge.contract import OwnAccountItem
from nora.subject.platform_bridge import SaidByPlatform, StandInBridge
from nora.web.v1.services import issue_service_credential

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("platform", [None, "discord", "telegram", "whatsapp"])
async def test_nora_runs_with_no_signal_section(
    platform, tmp_path, monkeypatch, clean_pg_url, example_config_path,
    aiohttp_server, aiohttp_client,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    monkeypatch.setenv("NORA_TEST_MEDIA_KEY", base64.b64encode(bytes(range(32))).decode())
    data = tomllib.loads(example_config_path.read_text())
    del data["platforms"]
    on = []
    if platform is not None:
        name = platform.upper()
        monkeypatch.setenv(f"{name}_BRIDGE_CREDENTIAL", f"{platform}-credential")
        monkeypatch.setenv(f"{name}_BRIDGE_INTAKE_RECOGNISER", issue_service_credential()[1])
        bridge = await aiohttp_server(StandInBridge(platform, SaidByPlatform(
            OwnAccountItem(id="nora", name=None, accounts=["nora"]))).app())
        data["platforms"] = {platform: {
            "enabled": True, "mode": "bridge", "base_url": str(bridge.make_url("")).rstrip("/")}}
        on = [platform]
    # Media custody is where each platform's source is built, Signal's among them.
    data["media"].update(enabled=True, encryption_key_env="NORA_TEST_MEDIA_KEY")
    data["store"]["data_dir"] = str(tmp_path)
    data["doctrine"]["dir"] = str(ROOT / "nora" / "doctrine")
    data["dreamer"]["dir"] = str(ROOT / "nora" / "prompts" / "reflection")
    data["obs"]["metrics"]["port"] = 0
    (tmp_path / "identity.toml").write_text("")
    rooms = "" if platform is None else (
        f'[[conversations]]\nplatform = "{platform}"\nid = "r1"\nlabel = "r1"\npersons = "*"\n')
    (tmp_path / "policy.toml").write_text('default = "deny"\n' + rooms)
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps(data))

    app = await build_app(path)
    running = asyncio.ensure_future(app.run())
    try:
        ended, _ = await asyncio.wait({running}, timeout=1)
        assert not ended, running.exception()
        deps = app.deps
        assert list(deps.registry.adapters) == on
        assert (deps.adapter, deps.account) == (None, None)
        client = await aiohttp_client(app.health_app(started_at=time.time()))
        response = await client.get("/health")
        body = await response.json()
        assert response.status == 200, body
        states = {name: entry["state"] for name, entry in body["platforms"].items()}
        assert states == dict.fromkeys(on, "live")
    finally:
        running.cancel()
        await asyncio.wait({running})
        await app.shutdown()
