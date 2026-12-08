"""The bridge stubs answer from the case world; anything undeclared is a boundary violation."""

from __future__ import annotations

import aiohttp
import pytest
from aiohttp import web

from nora.platform.instagram.self_id import derive_identity, read_username
from nora.subject.bridge_stubs import BridgeStubs
from nora.subject.environment import BoundaryEvidenceError, IsolatedServices


async def _get(url: str, path: str) -> tuple[int, dict | None]:
    async with aiohttp.ClientSession() as session, session.get(url + path) as response:
        return response.status, (await response.json() if response.status == 200 else None)


def _app(stubs: BridgeStubs, platform: str, *, direct: bool = False) -> web.Application:
    app = web.Application()
    stubs.add_routes(platform, app, direct=direct)
    return app


@pytest.mark.parametrize(("state", "body"), [
    ("up", {"ok": True, "degraded": False}),
    ("reconnecting", {"ok": False, "degraded": False}),
    ("needs_a_person", {"ok": False, "degraded": True}),
])
async def test_health_and_identity_answer_from_the_declared_transport(clean_pg_url, state, body):
    stubs = BridgeStubs({"signal": state}, {"signal": "generated-self"})
    async with IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.signal.base_url": _app(stubs, "signal")},
    ) as env:
        url = env.urls["platforms.signal.base_url"]
        assert await _get(url, "/v1/health") == (200, body)
        assert await _get(url, "/v1/self") == (200, {"primary": "generated-self", "aliases": []})


async def test_instagram_direct_mode_serves_the_health_body_production_derives_identity_from(
    clean_pg_url, monkeypatch,
):
    monkeypatch.setenv("NORA_BRIDGE_TOKEN", "generated-token")
    stubs = BridgeStubs({"instagram": "up"}, {"instagram": "@generated.handle"})
    async with IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.instagram.base_url": _app(stubs, "instagram", direct=True)},
    ) as env:
        url = env.urls["platforms.instagram.base_url"]
        primary, identifiers = await derive_identity(url)
        assert primary == "1" and identifiers
        assert await read_username(url) == "generated.handle"


async def test_an_instagram_session_that_needs_a_person_is_not_authenticated(
    clean_pg_url, monkeypatch,
):
    monkeypatch.setenv("NORA_BRIDGE_TOKEN", "generated-token")
    from nora.platform.instagram.self_id import InstagramIdentityError

    stubs = BridgeStubs({"instagram": "needs_a_person"}, {"instagram": "generated.handle"})
    async with IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.instagram.base_url": _app(stubs, "instagram", direct=True)},
    ) as env:
        with pytest.raises(InstagramIdentityError, match="needs_a_person"):
            await derive_identity(env.urls["platforms.instagram.base_url"])


async def test_a_call_the_stub_does_not_serve_is_an_undeclared_world_call(clean_pg_url):
    stubs = BridgeStubs({"signal": "up"}, {"signal": "generated-self"})
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.signal.base_url": _app(stubs, "signal")},
        promote_denials=True)
    statuses = []
    with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
        async with env:
            status, _ = await _get(env.urls["platforms.signal.base_url"], "/v1/reads")
            statuses.append(status)
    assert statuses == [404]
    assert [row["cause"] for row in env.denied] == ["external_response_not_recorded"]


async def test_a_malformed_action_is_an_undeclared_call_and_a_missing_ledger_is_unwired(
    clean_pg_url,
):
    stubs = BridgeStubs({"signal": "up"}, {})
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.signal.base_url": _app(stubs, "signal")},
        promote_denials=True)
    stubs.environment = env
    statuses = []
    with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
        async with env:
            url = env.urls["platforms.signal.base_url"]
            async with aiohttp.ClientSession() as session:
                for payload in ({"data": "not json"}, {"json": {"op": "send"}}):
                    async with session.post(url + "/v1/actions", **payload) as response:
                        statuses.append(response.status)
    # 400: refused and recorded as undeclared; 500: the route exists but no ledger is wired.
    assert statuses == [400, 500]


def test_a_transport_that_is_not_running_serves_no_route():
    app = _app(BridgeStubs({"signal": "not_running"}, {"signal": "generated-self"}), "signal")
    assert list(app.router.routes()) == []


def test_an_instagram_adapter_that_is_not_running_serves_no_health():
    stubs = BridgeStubs({"instagram": "not_running"}, {"instagram": "generated.handle"})
    assert list(_app(stubs, "instagram", direct=True).router.routes()) == []


def test_a_declaration_outside_the_known_transports_is_refused():
    with pytest.raises(ValueError, match="invalid world transport declaration"):
        BridgeStubs({"signal": "generated-state"}, {})
    with pytest.raises(ValueError, match="invalid world transport declaration"):
        BridgeStubs({"unknown-platform": "up"}, {})
    assert BridgeStubs({"discord": "not_running"}, {}).overrides() == {
        "platforms.discord.enabled": False}


async def test_discord_channel_reads_answer_from_the_private_snapshot(
    clean_pg_url, monkeypatch, tmp_path,
):
    from nora.platform.bridge.client import BridgeEndpoint
    from nora.platform.discord.bridge_control import BridgeChannelDirectory, BridgeControlClient
    from nora.subject.bridge_stubs import DISCORD_CHANNELS_ENV, discord_channels

    snapshot = tmp_path / "channels.json"
    snapshot.write_text('{"100": {"200": "generated-room"}}', encoding="utf-8")
    monkeypatch.setenv(DISCORD_CHANNELS_ENV, str(snapshot))
    stubs = BridgeStubs({"discord": "up"}, {}, discord_channels())
    async with IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.discord.base_url": _app(stubs, "discord")},
        promote_denials=True,
    ) as env:
        control = BridgeControlClient(BridgeEndpoint(env.urls["platforms.discord.base_url"], "t"))
        directory = BridgeChannelDirectory(control=control, guild_ids=("100", "999"))
        try:
            await directory.refresh()
        finally:
            await control.close()
        assert directory.guild_channels(guild_id="100") == {"200": "generated-room"}
        # A guild the snapshot does not hold reads unavailable, never empty.
        assert directory.guild_channels(guild_id="999") is None


async def test_without_a_snapshot_discord_channels_read_unavailable(clean_pg_url, monkeypatch):
    from nora.subject.bridge_stubs import DISCORD_CHANNELS_ENV, discord_channels

    monkeypatch.delenv(DISCORD_CHANNELS_ENV, raising=False)
    stubs = BridgeStubs({"discord": "up"}, {}, discord_channels())
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.discord.base_url": _app(stubs, "discord")},
        promote_denials=True)
    async with env, aiohttp.ClientSession() as session, session.post(
            env.urls["platforms.discord.base_url"] + "/v1/reads",
            json={"op": "channels", "params": {"guild_id": "100"}}) as response:
        body = await response.json()
    assert body == {"available": False, "value": None, "reason": "cache_unavailable"}


async def test_any_other_discord_read_is_an_undeclared_world_call(clean_pg_url):
    stubs = BridgeStubs({"discord": "up"}, {}, {"100": {}})
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.discord.base_url": _app(stubs, "discord")},
        promote_denials=True)
    stubs.environment = env
    with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
        async with env, aiohttp.ClientSession() as session, session.post(
                env.urls["platforms.discord.base_url"] + "/v1/reads",
                json={"op": "unknown", "params": {"guild_id": "100"}}) as response:
            assert response.status == 400


def test_a_snapshot_that_is_not_a_channel_map_is_refused(monkeypatch, tmp_path):
    from nora.subject.bridge_stubs import DISCORD_CHANNELS_ENV, discord_channels

    snapshot = tmp_path / "channels.json"
    snapshot.write_text('{"100": ["200"]}', encoding="utf-8")
    monkeypatch.setenv(DISCORD_CHANNELS_ENV, str(snapshot))
    with pytest.raises(ValueError, match=DISCORD_CHANNELS_ENV):
        discord_channels()


async def test_a_recorded_discord_read_wins_over_the_snapshot(clean_pg_url):
    from nora.platform.bridge.client import BridgeEndpoint
    from nora.platform.discord.bridge_control import BridgeChannelDirectory, BridgeControlClient
    from nora.subject.case_world import CaseWorld

    playback = CaseWorld({
        "bindings": {"platforms.discord.base_url": "discord"},
        "endpoints": {"discord": [{
            "method": "POST", "path": "/v1/reads",
            "match": {"op": "channels", "params": {"guild_id": "100"}},
            "response": {"status": 200, "json": {
                "available": True,
                "value": {"channels": {"300": "recorded-room"}, "threads": {}}}},
        }]},
    }).playback()
    stubs = BridgeStubs({"discord": "up"}, {}, {"100": {"200": "snapshot-room"}})
    apps = playback.applications(before=lambda _service, app: stubs.add_routes(
        "discord", app, direct=False, recorded=True))
    env = IsolatedServices(database_url=clean_pg_url, applications=apps, promote_denials=True)
    playback.bind(env)
    async with env:
        control = BridgeControlClient(BridgeEndpoint(env.urls["platforms.discord.base_url"], "t"))
        directory = BridgeChannelDirectory(control=control, guild_ids=("100",))
        try:
            await directory.refresh()
        finally:
            await control.close()
    assert directory.guild_channels(guild_id="100") == {"300": "recorded-room"}
