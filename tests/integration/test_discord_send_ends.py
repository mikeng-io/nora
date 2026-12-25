"""What a Discord send is told as: refused only when nothing left the bridge, and in doubt from the
moment Discord may have the message."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint
from tests.bridge_worlds import GOOD, DiscordWorld, act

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
