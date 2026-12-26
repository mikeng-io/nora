"""What Nora is told while her connection to a platform is away: that it comes back by itself,
unless a person must mend it (docs/design/platform/liveness.md)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
from aiohttp import web
from discord.http import Route

from nora.domain.api import PartState
from nora.domain.self_presence import transport_state
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.contract import CAPTURE, SESSION
from nora.platform.bridge.journal import JournalError
from nora.platform.bridge.serving import health_parts
from nora.platform.discord.listener import token_refused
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


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_broken_journal_needs_a_person_while_the_platform_is_away_too(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        nora = BridgeAdapter(platform, BridgeEndpoint(await world.start(), GOOD))
        journal = world.bridge._journal if platform == "discord" else world.bridge.journal
        try:
            await _drop(world)
            journal.probe()
            assert transport_state(await nora.health()) == "reconnecting"
            journal._path.chmod(0o444)
            with pytest.raises(JournalError):
                journal.probe()
            assert transport_state(await nora.health()) == "needs_a_person"
            journal._path.chmod(0o644)
            journal.probe()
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


async def test_a_token_that_discord_refuses_needs_a_person_until_one_is_taken(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _refuse(_request: web.Request) -> web.Response:
        return web.json_response({"code": 0, "message": "401: Unauthorized"}, status=401)

    async with WORLDS["discord"](clean_pg_url, tmp_path) as world:
        nora = BridgeAdapter("discord", BridgeEndpoint(await world.start(), GOOD))
        app = web.Application()
        app.router.add_get("/users/@me", _refuse)
        monkeypatch.setattr(Route, "BASE", await world.serve(app))
        taken, world.bridge._client = world.bridge._client, None
        world.bridge._client_factory = lambda: discord.Client(intents=discord.Intents.none())
        try:
            with pytest.raises(discord.LoginFailure):
                await world.bridge.start()
            assert transport_state(await nora.health()) == "needs_a_person"
            await world.bridge.close()  # as the supervisor does before its next try
            assert transport_state(await nora.health()) == "needs_a_person"
            taken._closed, world.bridge._client = False, taken
            await world.bridge.start()
            assert transport_state(await nora.health()) == "up"
        finally:
            await nora.close()


@pytest.mark.parametrize(("code", "refused"), [(4004, True), (4000, False), (1006, False)])
def test_only_a_gateway_that_does_not_take_the_token_refuses_it(code: int, refused: bool) -> None:
    closed = discord.ConnectionClosed(SimpleNamespace(close_code=code), shard_id=None)  # type: ignore[arg-type]
    assert token_refused(closed) is refused


def test_while_the_session_is_away_only_a_broken_journal_is_blamed_on_capture() -> None:
    def states(**said: str | None) -> tuple[PartState, PartState]:
        parts = {part.id: part.state for part in health_parts(**said)}  # type: ignore[arg-type]
        return parts[SESSION], parts[CAPTURE]

    assert states(session="away", capture="not_reading") == (PartState.UNAVAILABLE, PartState.OK)
    assert states(session="away", capture="journal_broken") == (PartState.UNAVAILABLE,) * 2
    assert states(session=None, capture="not_reading") == (PartState.OK, PartState.UNAVAILABLE)
