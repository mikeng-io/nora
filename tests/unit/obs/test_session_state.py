"""Read session changes through the real connection event handlers."""

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web

from nora.platform.discord.bridge_app import DiscordBridge
from tests.unit.obs.test_no_scrape_endpoints import _signal_bridge


def _assert_state(metrics, platform, state):
    points = {
        labels["state"]: value
        for (name, pairs), value in metrics.snapshot().items()
        if name == "nora.bridge.session.state"
        and (labels := dict(pairs)).get("nora.platform") == platform
    }
    assert points == {
        candidate: int(candidate == state)
        for candidate in ("connected", "disconnected", "logged_out", "unavailable")
    }


async def test_signal_and_discord_publish_session_state(
    recorded_metrics, aiohttp_server, tmp_path,
):
    after_read, finish_read, unavailable = (asyncio.Event() for _ in range(3))
    calls = 0

    async def events(req):
        nonlocal calls
        calls += 1
        if calls > 1:
            unavailable.set()
            return web.Response(status=502)
        resp = web.StreamResponse()
        await resp.prepare(req)
        await resp.write(b'data: {}\n')
        await finish_read.wait()
        return resp

    app = web.Application()
    app.router.add_get("/api/v1/events", events)
    server = await aiohttp_server(app)
    bridge = _signal_bridge(
        tmp_path, SimpleNamespace(register_script=lambda _: None),
        signal_http=str(server.make_url("")).rstrip("/"),
    )

    async def handled(event):
        assert event == {}
        after_read.set()

    bridge._handle = handled
    run = asyncio.create_task(bridge.capture())
    try:
        await asyncio.wait_for(after_read.wait(), timeout=2)
        _assert_state(recorded_metrics, "signal", "connected")
        finish_read.set()
        async with asyncio.timeout(2):
            while recorded_metrics.get(  # noqa: ASYNC110 — wait for the exported point
                "nora.bridge.session.disconnects", **{"nora.platform": "signal"},
            ) != 1:
                await asyncio.sleep(0.01)
        _assert_state(recorded_metrics, "signal", "disconnected")
        await asyncio.wait_for(unavailable.wait(), timeout=2)
        async with asyncio.timeout(2):
            while not recorded_metrics.get(  # noqa: ASYNC110 — wait for the exported point
                "nora.bridge.session.state", **{"nora.platform": "signal", "state": "unavailable"},
            ):
                await asyncio.sleep(0.01)
        _assert_state(recorded_metrics, "signal", "unavailable")
    finally:
        finish_read.set()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

    handlers = {}
    generated_credential = "generated"

    async def gateway(token):
        assert token == generated_credential
        _assert_state(recorded_metrics, "discord", "unavailable")
        await handlers["on_ready"]()
        _assert_state(recorded_metrics, "discord", "connected")
        await handlers["on_disconnect"]()
        _assert_state(recorded_metrics, "discord", "disconnected")
        await handlers["on_resumed"]()
        _assert_state(recorded_metrics, "discord", "connected")
        raise ConnectionError("generated upstream check failure")

    client = SimpleNamespace(
        event=lambda coro: handlers.update({coro.__name__: coro}),
        start=gateway, is_closed=lambda: False,
    )
    discord = DiscordBridge(
        api_token=generated_credential, account_key="discord-test", client=client,
    )
    with pytest.raises(ConnectionError):
        await discord.start("generated")
    _assert_state(recorded_metrics, "discord", "unavailable")
    for platform in ("signal", "discord"):
        assert recorded_metrics.get(
            "nora.bridge.session.disconnects",
            **{"nora.platform": platform, "reason": "unknown"},
        ) == 1
