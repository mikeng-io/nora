"""What a Discord send is told as: refused only when nothing left the bridge, and in doubt from the
moment Discord may have the message."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import discord
import pytest
from aiohttp import web
from discord.http import Route

from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint
from tests.bridge_worlds import CHANNEL, GOOD, DiscordWorld, act

pytestmark = pytest.mark.integration


async def _sent(address: str, line: str, **said: Any) -> tuple[str, str | None]:
    async with BridgeCalls(BridgeEndpoint(address, GOOD)) as nora:
        outcome, item = await nora.submit(act("send", "discord", line, **said))
        return outcome, item.get("reason")


async def test_a_message_whose_file_is_missing_does_not_go_without_it(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with DiscordWorld(clean_pg_url, tmp_path) as world:
        address = await world.start()
        file = {"key": "nobody-put-this", "name": "a.png", "media_type": "image/png"}
        assert await _sent(address, world.line, attachments=[file]) == (
            "rejected", "no_such_file")
        assert world.outside.effects == 0


async def test_discord_out_of_reach_is_refused_and_a_broken_connection_is_in_doubt(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with DiscordWorld(clean_pg_url, tmp_path) as world:
        there, world.platform_url = world.platform_url, "http://127.0.0.1:1"
        assert (await _sent(await world.start(), world.line))[0] == "rejected"
        assert world.outside.effects == 0

        world.platform_url = there
        address = await world.start()
        world.outside.breaks_next = True
        assert (await _sent(address, await world.pending_line()))[0] == "uncertain"
        assert world.outside.effects == 1


@pytest.mark.parametrize(("kind", "method"), [("edit", "PATCH"), ("react", "PUT")])
async def test_an_act_that_a_library_repeats_is_in_doubt_though_the_repeat_is_refused(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, method: str,
) -> None:
    """The first request may have been taken: discord.py repeats a 502, and aiohttp a `PUT` whose
    connection broke. What Discord then says of the repeat is not said of the act."""
    asked: list[str] = []

    async def _discord(request: web.Request) -> web.Response:
        if request.method == "GET":
            author = {"id": "999999999", "username": "nora", "discriminator": "0", "avatar": None}
            told = author if request.path.endswith("/users/@me") else {
                "id": "777000111", "channel_id": CHANNEL, "type": 0, "content": "hello",
                "author": author, "attachments": [], "embeds": [], "edited_timestamp": None,
                "pinned": False, "mention_everyone": False, "tts": False, "mentions": [],
                "mention_roles": [], "timestamp": "2026-12-25T00:00:00+00:00"}
            # discord.py reads JSON only under this very word, which aiohttp's helper adds to.
            return web.Response(body=json.dumps(told).encode(), content_type="application/json")
        asked.append(request.method)
        if len(asked) > 1:
            return web.json_response({"code": 50001, "message": "Missing Access"}, status=403)
        if method == "PATCH":
            return web.Response(status=502)
        assert request.transport is not None
        request.transport.abort()
        raise ConnectionResetError("broken off")

    async with DiscordWorld(clean_pg_url, tmp_path) as world:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", _discord)
        await world._servers.pop().cleanup()
        world.platform_url = await world.serve(app)
        monkeypatch.setattr(Route, "BASE", world.platform_url)
        async with discord.Client(intents=discord.Intents.none()) as library:
            await library.http.static_login("made-up")
            address = await world.start()
            monkeypatch.setattr(world.bridge, "_channel",
                                lambda _id: library.get_partial_messageable(int(CHANNEL)))
            async with BridgeCalls(BridgeEndpoint(address, GOOD)) as nora:
                outcome, _item = await nora.submit(act(kind, "discord", world.line))
    assert (asked, outcome) == ([method, method], "uncertain")
