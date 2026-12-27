"""A platform somebody paused or disconnected in Nora is closed and no lost account, and it opens
again once its bridge took what it connects with."""

from __future__ import annotations

import asyncio

from aiohttp.test_utils import TestServer

from nora.app.connecting import SetAside
from nora.domain.models import ConversationTarget
from nora.platform.bridge.serving import bridge_services
from tests.unit.test_bridge_not_set_up import (
    _RECOGNISER,
    _SET_UP,
    _registry,
    _told,
    _waiting,
)


async def test_one_that_was_paused_is_no_fault_and_opens_again(aiohttp_client) -> None:
    server = TestServer(_SET_UP.part(bridge_services(_RECOGNISER)))
    await server.start_server()
    port = server.port
    assert port is not None
    registry = await _registry(server)
    platforms = SetAside(registry)
    room = ConversationTarget("telegram", "1", "group")

    platforms.close("telegram")
    await server.close()
    waits = TestServer(_waiting(), port=port)
    await waits.start_server()

    written, transport, (status, degraded, _) = await _told(registry, aiohttp_client)
    assert (written, transport, status, degraded) == (
        [("not_set_up", "")], "not_running", 200, False)
    assert not (await registry.get("telegram").send(target=room, text="hello")).ok
    # What she wrote there before is still known as hers.
    assert registry.identity_for("telegram").primary == "999"

    await waits.close()
    back = TestServer(_SET_UP.part(bridge_services(_RECOGNISER)), port=port)
    await back.start_server()
    try:
        await platforms.open("telegram")
        await platforms.open("telegram")  # a second telling starts nothing more
        async with asyncio.timeout(10):
            await registry.wait_live("telegram")
        assert registry.state_of("telegram") == "live"
    finally:
        await back.close()


async def test_one_that_was_never_paused_is_left_to_whoever_looks_after_it(aiohttp_client) -> None:
    server = TestServer(_waiting())
    await server.start_server()
    try:
        registry = await _registry(server)
        platforms = SetAside(registry)
        platforms.close("telegram")
        await platforms.open("telegram")
        assert platforms._opening == {}
    finally:
        await server.close()
