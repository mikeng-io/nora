"""A platform signs Nora out while her bridge runs. The bridge says that it does not know, neither
who she was before nor that she has no rooms (docs/design/platform/liveness.md)."""

from __future__ import annotations

from pathlib import Path

import pytest

from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from tests.bridge_worlds import GOOD, GUILD, NARROW, ROOMS, WORLDS
from tests.fakes import FakeDiscordClient
from tests.unit.test_bridge_projection import (
    _POLICY_GUILD,
    GUILD_ID,
    _enable_discord,
    _publisher,
    _read,
    _sources,
)

pytestmark = pytest.mark.integration


async def test_discords_next_connection_does_not_speak_for_the_one_before(
    clean_pg_url: str, tmp_path: Path, example_config_path: Path,
) -> None:
    _sources(example_config_path.parent, policy=_POLICY_GUILD.replace(GUILD_ID, GUILD))
    _enable_discord(example_config_path)
    async with WORLDS["discord"](clean_pg_url, tmp_path) as world:
        address = await world.start()
        async with BridgeCalls(BridgeEndpoint(address, GOOD)) as calls:
            assert [a["id"] for a in await calls.own_accounts()] == ["999999999"]

            world.bridge._client = FakeDiscordClient([])  # the supervisor's next, never ready

            with pytest.raises(BridgeUnavailableError, match="own-accounts -> 503"):
                await calls.own_accounts()
            assert await calls.all_of("rooms", within=GUILD) is None
        publisher = _publisher(example_config_path.parent, platform="discord", bridge_url=address,
                               credential=NARROW)
        await publisher.tick()
        told = _read(publisher)
        await publisher.close()
        assert (told["rooms"], told["access_unknown"]) == ([], "server_unread")
        assert (publisher.status()["ok"], publisher.status()["self_stale"]) == (False, True)


async def test_signal_has_no_account_once_signal_cli_is_gone(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    """signal-cli 0.14.7 ends itself when Signal no longer takes its device."""
    async with (WORLDS["signal"](clean_pg_url, tmp_path) as world,
                BridgeCalls(BridgeEndpoint(await world.start(), GOOD)) as calls):
        assert len(await calls.own_accounts()) == 1
        await world._servers[0].cleanup()
        with pytest.raises(BridgeUnavailableError, match="own-accounts -> 503"):
            await calls.own_accounts()
        assert await calls.all_of("rooms", room=ROOMS["signal"]) is None
