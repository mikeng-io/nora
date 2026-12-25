"""What Nora's list of slash commands does to the commands her Discord app already has."""

from __future__ import annotations

from typing import Any, cast

import pytest

from nora.platform.discord.music_commands import register
from tests.fakes import FakeDiscordClient, FakeDiscordCommands

LAUNCH = {
    "id": "100000000000000301", "application_id": "999999999", "version": "1",
    "type": 4, "name": "launch", "description": "Launch an activity", "handler": 2,
    "integration_types": [0, 1], "contexts": None,
}


def _client(*commands: dict[str, Any]) -> FakeDiscordClient:
    client = FakeDiscordClient([])
    client.http = FakeDiscordCommands(list(commands))
    return client


async def _register(client: FakeDiscordClient) -> None:
    await register(cast(Any, client), cast(Any, object()))


async def test_an_activitys_launch_command_survives_the_sync() -> None:
    client = _client(LAUNCH)

    await _register(client)

    by_name = {c["name"]: c for c in client.http.commands}
    assert by_name.keys() == {"launch", "music", "discord"}
    assert (by_name["launch"]["id"], by_name["launch"]["handler"]) == (LAUNCH["id"], 2)


async def test_a_command_nora_no_longer_has_still_goes_away() -> None:
    client = _client(LAUNCH, {"id": "100000000000000302", "type": 1, "name": "old"})

    await _register(client)

    assert "old" not in {c["name"] for c in client.http.commands}


async def test_a_refused_sync_does_not_stop_the_connection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client(LAUNCH)
    client.http.down = True

    await _register(client)

    assert "discord command sync refused: 400 Bad Request (error code: 50240)" in caplog.text


async def test_nora_sends_the_same_commands_with_and_without_a_launch_command() -> None:
    plain, launching = _client(), _client(LAUNCH)

    await _register(plain)
    await _register(launching)

    assert plain.http.commands
    assert [c for c in launching.http.commands if c["type"] != 4] == plain.http.commands
