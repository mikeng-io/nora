"""The root builds Nora with nothing connected: well on a first set-up, and not quiet about an
installation that had something."""

# ruff: noqa: F811 — `cfg` and `env` are shared fixtures, imported below
import asyncio
import time
import tomllib

import pytest
import tomli_w

from nora.__main__ import App, StartupError, build_app
from nora.app.composition import build_dependencies
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.platform.bridge.serving import bridge_services, not_set_up_part
from nora.policy import PolicyError
from nora.web.v1.services import issue_service_credential
from tests.builders import override_config
from tests.test_composition import cfg, owned_dependencies  # noqa: F401
from tests.test_main import env as env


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
    monkeypatch.setenv("TELEGRAM_BRIDGE_INTAKE_RECOGNISER", issue_service_credential()[1])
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
    await first.background.cancel_all()
    after = await build_dependencies(on)

    assert after.registry.state_of("telegram") == "degraded"
    assert (await after.registry.get("telegram").health()).signed_out


#: The ways a file that reads well comes to allow nothing.
_NO_ROOMS = ['default = "deny"\n', "", 'default = "deny"\n[units.home]\nworkspace = "home"\n']


@pytest.mark.parametrize("emptied", _NO_ROOMS)
async def test_nora_does_not_start_on_an_emptied_policy_while_a_platform_is_on(
    cfg, tmp_path, clean_pg_url, emptied,
):
    """She would end every waiting message as refused (docs/design/identity/access.md)."""
    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    before = await build_dependencies(cfg, boot_config=(boot, boot.read_bytes()))
    await before.background.cancel_all()  # it looks at the file as long as it runs
    (tmp_path / "policy.toml").write_text(emptied)

    for _start in range(2):  # a restart is refused as the first was
        with pytest.raises(PolicyError, match="lists no conversation"):
            await build_dependencies(cfg, boot_config=(boot, boot.read_bytes()))

    engine = create_sql_engine(clean_pg_url)
    try:  # a file she did not start on is not on record as one she ran on
        assert emptied not in await SqlRevisionStore(engine).recorded_contents("policy.toml")
    finally:
        await engine.dispose()


@pytest.mark.parametrize("had_rooms, platform_on", [(True, False), (False, False), (False, True)])
async def test_a_start_that_allows_nothing_warns_and_says_when_rooms_were_allowed_before(
    cfg, tmp_path, caplog, had_rooms, platform_on,
):
    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    nothing = override_config(cfg, {"platforms.signal.enabled": platform_on})
    if had_rooms:
        before = await build_dependencies(nothing, boot_config=(boot, boot.read_bytes()))
        await before.background.cancel_all()  # it warns too, as long as it runs
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    caplog.clear()

    await build_dependencies(nothing, boot_config=(boot, boot.read_bytes()))

    (said,) = [r.getMessage() for r in caplog.records
               if r.levelname == "WARNING" and "lists no conversation" in r.getMessage()]
    assert ("listed rooms" in said) is had_rooms


async def test_with_no_platform_on_she_keeps_running_until_she_is_stopped(env):
    cfg = tomllib.loads(env.read_text())
    cfg["platforms"]["signal"]["enabled"] = False
    env.write_text(tomli_w.dumps(cfg))
    app = await build_app(env)
    running = asyncio.ensure_future(app.run())
    try:
        ended, _ = await asyncio.wait({running}, timeout=1)
        assert not ended, "with nothing to listen to she returned, and the process ended"
    finally:
        running.cancel()
        await asyncio.wait({running})
        await app.shutdown()


async def test_an_emptied_policy_refuses_to_start_and_says_why(env, tmp_path):
    app = await build_app(env)
    await app.shutdown()
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    with pytest.raises(StartupError, match="what waits for her keeps waiting"):
        await build_app(env)
