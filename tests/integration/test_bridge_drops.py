"""What Nora is told while her connection to a platform is away: that it comes back by itself,
unless a person must mend it (docs/design/platform/liveness.md)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nora.domain.api import PartState
from nora.domain.self_presence import transport_state
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.contract import CAPTURE, SESSION
from nora.platform.bridge.serving import health_parts
from tests.bridge_worlds import GOOD, WORLDS, World
from tests.fakes import FakeDiscordClient

pytestmark = pytest.mark.integration


async def _drop(world: World) -> None:
    """The platform goes away under a bridge that was well."""
    if world.platform == "discord":
        world.bridge._client = after = FakeDiscordClient([])  # the supervisor's next one
        after.is_ready = lambda: False  # type: ignore[method-assign]
        return
    await world._servers[0].cleanup()
    if world.platform == "telegram":
        world._running.append(asyncio.create_task(world.bridge._read()))
        async with asyncio.timeout(10):
            while world.bridge.state != "unreachable":  # noqa: ASYNC110 — the bridge tells nobody
                await asyncio.sleep(0.01)


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_dropped_connection_is_told_as_one_that_comes_back(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        nora = BridgeAdapter(platform, BridgeEndpoint(await world.start(), GOOD))
        try:
            if platform == "telegram":
                world.bridge.state = "called"
            assert transport_state(await nora.health()) == "up"
            await _drop(world)
            assert transport_state(await nora.health()) == "reconnecting"
        finally:
            await nora.close()


async def test_a_token_that_telegram_refuses_needs_a_person(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS["telegram"](clean_pg_url, tmp_path) as world:
        nora = BridgeAdapter("telegram", BridgeEndpoint(await world.start(), GOOD))
        try:
            world.api.token = "0:the-next"  # noqa: S105 — made up: the bot's token was replaced
            assert not await world.bridge.identify()
            assert transport_state(await nora.health()) == "needs_a_person"
        finally:
            await nora.close()


def test_capture_is_not_blamed_while_the_session_is_away() -> None:
    def states(**said: str | None) -> tuple[PartState, PartState]:
        parts = {part.id: part.state for part in health_parts(**said)}  # type: ignore[arg-type]
        return parts[SESSION], parts[CAPTURE]

    assert states(session="away", capture="not_reading") == (PartState.UNAVAILABLE, PartState.OK)
    assert states(session=None, capture="not_reading") == (PartState.OK, PartState.UNAVAILABLE)
