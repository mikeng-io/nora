"""The root builds Nora with nothing connected: well on a first set-up, and not quiet about an
installation that had something."""

# ruff: noqa: F811 — `cfg` is the shared composition fixture, imported below
import time

import pytest

from nora.__main__ import App
from nora.app.composition import build_dependencies
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.platform.bridge.serving import bridge_services, not_set_up_part
from nora.web.v1.services import issue_service_credential
from tests.builders import override_config
from tests.test_composition import cfg, owned_dependencies  # noqa: F401


async def test_nora_starts_with_nothing_connected_and_is_well(cfg, tmp_path, aiohttp_client):
    """No platform is on, Signal included, and the contract allows nothing yet: a first set-up,
    not a fault (docs/design/platform/README.md «Without an account»)."""
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    nothing = override_config(cfg, {"platforms.signal.enabled": False})

    deps = await build_dependencies(nothing)

    assert (deps.adapter, deps.account, len(deps.registry)) == (None, None, 0)
    client = await aiohttp_client(App(cfg=nothing, deps=deps).health_app(started_at=time.time()))
    response = await client.get("/health")
    body = await response.json()
    assert (response.status, body["platforms"]) == (200, {}), body


async def test_a_platform_on_record_as_up_is_signed_out_when_its_bridge_waits(
    cfg, monkeypatch, clean_pg_url, aiohttp_server,
):
    """Her own record is what tells a lost account from one never set up, so the root wires it."""
    credential, recogniser = issue_service_credential()
    bridge = await aiohttp_server(
        not_set_up_part("telegram", services=bridge_services(recogniser)))
    monkeypatch.setenv("TELEGRAM_BRIDGE_CREDENTIAL", credential)
    monkeypatch.setenv("NORA_REDIS_URL", "redis://127.0.0.1:1/0")
    on = override_config(cfg, {
        "platforms.signal.enabled": False, "platforms.telegram.enabled": True,
        "platforms.telegram.base_url": str(bridge.make_url("")).rstrip("/")})

    first = await build_dependencies(on)
    assert first.registry.state_of("telegram") == "not_set_up"
    engine = create_sql_engine(clean_pg_url)
    try:
        assert await SqlSourceHealthLog(engine).record(
            source="telegram", scope="", event="transition", outcome="up", at_ms=1)
    finally:
        await engine.dispose()
    after = await build_dependencies(on)

    assert after.registry.state_of("telegram") == "degraded"
    assert (await after.registry.get("telegram").health()).signed_out


@pytest.mark.parametrize("had_rooms", [True, False])
async def test_a_start_that_allows_nothing_warns_and_says_when_rooms_were_allowed_before(
    cfg, tmp_path, caplog, had_rooms,
):
    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    nothing = override_config(cfg, {"platforms.signal.enabled": False})
    if had_rooms:
        await build_dependencies(nothing, boot_config=(boot, boot.read_bytes()))
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    caplog.clear()

    await build_dependencies(nothing, boot_config=(boot, boot.read_bytes()))

    (said,) = [r.getMessage() for r in caplog.records
               if r.levelname == "WARNING" and "lists no conversation" in r.getMessage()]
    assert ("listed rooms" in said) is had_rooms
