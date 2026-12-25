"""The bridge stubs answer from the case world; anything undeclared is a boundary violation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web

from evals.case import World
from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget
from nora.domain.ports import OutboundAttachment
from nora.domain.self_presence import transport_state
from nora.infra.sql import create_sql_engine
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import BRIDGE_ACTION, MESSAGES
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.client import BridgeAdapter, file_key
from nora.platform.discord.bridge_control import BridgeControlClient, BridgeMusicTool
from nora.platform.instagram.self_id import derive_identity, read_username
from nora.subject.bridge_stubs import BridgeStubs
from nora.subject.environment import BoundaryEvidenceError, IsolatedServices
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import evidence_run

QUERIES = "/v1/platform/queries"


async def _get(url: str, path: str) -> tuple[int, dict | None]:
    async with aiohttp.ClientSession() as session, session.get(url + path) as response:
        return response.status, (await response.json() if response.status == 200 else None)


def _app(stubs: BridgeStubs, platform: str, *, direct: bool = False) -> web.Application:
    app = web.Application()
    stubs.add_routes(platform, app, direct=direct)
    return app


@pytest.mark.parametrize(("state", "well"), [
    ("up", (True, False)), ("reconnecting", (False, False)), ("needs_a_person", (False, True)),
])
async def test_health_and_identity_answer_from_the_declared_transport(clean_pg_url, state, well):
    stubs = BridgeStubs({"signal": state}, {"signal": "generated-self"})
    async with IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.signal.base_url": _app(stubs, "signal")},
    ) as env:
        adapter = BridgeAdapter("signal", BridgeEndpoint(
            env.urls["platforms.signal.base_url"], "t"))
        try:
            health = await adapter.health()
            assert (health.connected, health.signed_out) == well
            assert transport_state(health) == state
            assert (await adapter.resolve_identity()).primary == "generated-self"
        finally:
            await adapter.close()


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


async def test_a_call_the_stub_does_not_serve_is_an_undeclared_world_call(clean_pg_url, tmp_path):
    stubs = BridgeStubs({"signal": "up"}, {"signal": "generated-self"})
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.signal.base_url": _app(stubs, "signal")},
        promote_denials=True)
    statuses = []
    with evidence_run(tmp_path) as evidence:
        with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
            async with env:
                status, _ = await _get(env.urls["platforms.signal.base_url"], QUERIES)
                statuses.append(status)
        events = read_events(evidence.path)
    assert statuses == [404]
    assert [(row["cause"], row.get("path")) for row in env.denied] == [
        ("external_response_not_recorded", QUERIES)]
    mismatch = [event for event in events if event["kind"] == "external_service_mismatch"]
    assert [row.get("path") for row in mismatch] == [QUERIES]


@pytest.mark.parametrize(("platform", "status"), [("whatsapp", 404), ("discord", 400)])
async def test_a_bridge_roster_read_is_an_undeclared_world_call(clean_pg_url, platform, status):
    """An eval's members come from the recorded roster: no bridge answers one."""
    service = f"platforms.{platform}.base_url"
    stubs = BridgeStubs({platform: "up"}, {}, {"100": {}})
    env = IsolatedServices(database_url=clean_pg_url,
                           applications={service: _app(stubs, platform)}, promote_denials=True)
    stubs.environment = env
    with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
        async with env, aiohttp.ClientSession() as session, session.post(
            env.urls[service] + QUERIES,
            json={"collection": "members", "room": "100/200"},
        ) as r:
            assert r.status == status
    assert [(row["operation"], row["method"]) for row in env.denied] == [
        ("unrecorded_response", "POST")]


@pytest.mark.parametrize(("platform", "room", "transport", "op", "state"), [
    pytest.param("whatsapp", "100000001@g.us", "reconnecting", "send", "rejected", id="reconnect"),
    pytest.param("whatsapp", "100000001@g.us", "up", "react", "uncertain", id="whatsapp-react"),
    pytest.param("instagram", "12345", "up", "react", "uncertain", id="instagram-react"),
])
async def test_bridge_action_ledger_honors_case_transport_and_outcome(
    clean_pg_url, platform, room, transport, op, state,
):
    # Probe the action after admission: a room_send preflight would stop at degraded health.
    world = World({}, {}, {platform: transport}, {platform: "generated-self"},
                  actions={platform: {op: "uncertain"}})
    stubs = BridgeStubs(world.transports, world.handles)
    service = f"platforms.{platform}.base_url"
    env = IsolatedServices(database_url=clean_pg_url,
                           applications={service: _app(stubs, platform)}, promote_denials=True)
    stubs.environment = env
    engine = create_sql_engine(clean_pg_url)
    store = SqlBridgeStore(engine)
    runtime = SimpleNamespace(store=store, readers=[
        SimpleNamespace(_platform=platform, _account_key="default"),
    ])
    stubs.wire_actions(runtime, lambda: 1, world.actions)
    try:
        async with engine.begin() as conn:
            pending_id = await conn.scalar(MESSAGES.insert().values(
                platform=platform, conversation_id=room, conversation_type="group",
                sender_id="generated-self", ts=1, body="Generated outbound text.", is_nora=1,
                delivery_status="pending",
            ).returning(MESSAGES.c.id))
        async with env:
            url = env.urls[service]
            client = BridgeAdapter(platform, BridgeEndpoint(url, "test"),
                                   owner=ActionOwner("live_invocation", str(pending_id)))
            target = ConversationTarget(platform, room, "group")
            try:
                if op == "send":
                    result = await client.send(target=target, text="Generated outbound text.")
                else:
                    result = await client.react(target=target, emoji="👍", to_author="generated",
                                                to_timestamp=1, to_message_id="generated-id")
            finally:
                await client.close()
            assert not result.ok

            async with engine.connect() as conn:
                (row,) = (await conn.execute(sa.select(BRIDGE_ACTION).where(
                    BRIDGE_ACTION.c.message_id == pending_id,
                ))).mappings().all()
            assert (row["platform"], row["state"], row["op"]) == (platform, state, op)
            assert row["completed_at"] is not None
            if transport == "reconnecting":
                assert row["error"]["kind"] == "transport"
            status, body = await _get(url, f"/v1/platform/operations/{row['action_id']}")
            assert (status, body["payload"]["outcome"]) == (200, state)
    finally:
        await engine.dispose()


async def test_signal_attachment_custody_round_trips_the_production_upload(clean_pg_url):
    gif = b"GIF89a generated reaction bytes"
    stubs = BridgeStubs({"signal": "up"}, {"signal": "generated-self"})
    service = "platforms.signal.base_url"
    env = IsolatedServices(database_url=clean_pg_url,
                           applications={service: _app(stubs, "signal")}, promote_denials=True)
    stubs.environment = env
    engine = create_sql_engine(clean_pg_url)
    store = SqlBridgeStore(engine)
    runtime = SimpleNamespace(store=store, readers=[
        SimpleNamespace(_platform="signal", _account_key="default"),
    ])
    stubs.wire_actions(runtime, lambda: 1, {})
    try:
        async with engine.begin() as conn:
            pending_id = await conn.scalar(MESSAGES.insert().values(
                platform="signal", conversation_id="generated-room", conversation_type="group",
                sender_id="generated-self", ts=1, body="Generated outbound text.", is_nora=1,
                delivery_status="pending",
            ).returning(MESSAGES.c.id))
        async with env:
            url = env.urls[service]
            client = BridgeAdapter("signal", BridgeEndpoint(url, "test"),
                                   owner=ActionOwner("live_invocation", str(pending_id)))
            target = ConversationTarget("signal", "generated-room", "group")
            try:
                result = await client.send(
                    target=target, text="Generated outbound text.",
                    attachments=(OutboundAttachment(
                        content=gif, media_type="image/gif", filename="reaction.gif"),))
            finally:
                await client.close()
            assert result.ok

            async with engine.connect() as conn:
                (row,) = (await conn.execute(sa.select(BRIDGE_ACTION).where(
                    BRIDGE_ACTION.c.message_id == pending_id,
                ))).mappings().all()
            (attachment,) = row["request"]["attachments"]
            assert attachment["key"] == file_key(f"signal:out-{pending_id}:send:0-0")
            assert attachment["media_type"] == "image/gif"
            async with BridgeCalls(BridgeEndpoint(url, "test")) as calls:
                assert await calls.get_file(attachment["key"]) == gif
                await calls.put_file(attachment["key"], gif)
                with pytest.raises(BridgeUnavailableError):
                    await calls.put_file(attachment["key"], b"different bytes")
        assert env.denied == []
    finally:
        await engine.dispose()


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
                for payload in ({"data": "not json"}, {"json": {
                        "id": "a-1", "kind": "send", "subject": "g1", "direct": False,
                        "text": "x", "authority": {"kind": "live_invocation", "id": "1"}}}):
                    async with session.post(url + "/v1/platform/operations", **payload) as response:
                        statuses.append(response.status)
    # 400: refused and recorded as undeclared; 503: the route exists but no ledger is wired.
    assert statuses == [400, 503]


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
            env.urls["platforms.discord.base_url"] + QUERIES,
            json={"collection": "rooms", "within": "100"}) as response:
        body = await response.json()
    assert (response.status, body["outcome"], body["payload"]) == (503, "unavailable", None)


async def test_discord_music_answers_unavailable_not_an_undeclared_call(clean_pg_url):
    stubs = BridgeStubs({"discord": "up"}, {}, {"100": {}})
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.discord.base_url": _app(stubs, "discord")},
        promote_denials=True)
    stubs.environment = env
    async with env:
        control = BridgeControlClient(
            BridgeEndpoint(env.urls["platforms.discord.base_url"], "t"))
        tool = BridgeMusicTool(control=control)
        try:
            async with asyncio.timeout(5):  # an answer that is final, not one to wait for
                told = (await tool.status(conversation_id="100/200"),
                        await tool.skip(conversation_id="100/200"))
        finally:
            await control.close()
    assert [(one.status, one.uncertain) for one in told] == [("unavailable", False)] * 2
    assert env.denied == []


async def test_any_other_discord_read_is_an_undeclared_world_call(clean_pg_url):
    stubs = BridgeStubs({"discord": "up"}, {}, {"100": {}})
    env = IsolatedServices(
        database_url=clean_pg_url,
        applications={"platforms.discord.base_url": _app(stubs, "discord")},
        promote_denials=True)
    stubs.environment = env
    with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
        async with env, aiohttp.ClientSession() as session, session.post(
                env.urls["platforms.discord.base_url"] + QUERIES,
                json={"collection": "unknown", "within": "100"}) as response:
            assert response.status == 400


def test_a_snapshot_that_is_not_a_channel_map_is_refused(monkeypatch, tmp_path):
    from nora.subject.bridge_stubs import DISCORD_CHANNELS_ENV, discord_channels

    snapshot = tmp_path / "channels.json"
    snapshot.write_text('{"100": ["200"]}', encoding="utf-8")
    monkeypatch.setenv(DISCORD_CHANNELS_ENV, str(snapshot))
    with pytest.raises(ValueError, match=DISCORD_CHANNELS_ENV):
        discord_channels()


async def test_a_recorded_discord_read_wins_over_the_snapshot(clean_pg_url):
    from nora.platform.discord.bridge_control import BridgeChannelDirectory, BridgeControlClient
    from nora.subject.case_world import CaseWorld

    playback = CaseWorld({
        "bindings": {"platforms.discord.base_url": "discord"},
        "endpoints": {"discord": [{
            "method": "POST", "path": QUERIES,
            "match": {"collection": "rooms", "within": "100"},
            "response": {"status": 200, "json": {
                "outcome": "ok", "payload": {"complete": True, "next_cursor": None, "items": [
                    {"id": "100/300", "name": "recorded-room"}]}}},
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
