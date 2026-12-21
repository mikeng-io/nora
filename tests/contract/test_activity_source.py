"""All adapters emit only requested accounts, including explicit read failures."""

from datetime import UTC, datetime

import pytest

from nora.domain.activity import Activity, ActivityObservation, ActivitySource
from nora.domain.ports import DiscordPresenceState, VoiceChannelRef
from nora.platform.discord.discord_presence import DiscordActivity
from nora.testing.activity import FakeActivitySource
from nora.testing.online import FakeDiscordPresenceSource, FakeVoicePresenceSource
from tests.contract.test_steam_presence_contract import _SteamAdapter


@pytest.fixture(params=["steam", "discord", "generated"])
async def source(request):
    if request.param == "steam":
        server = _SteamAdapter()
        await server.start()
        try:
            yield server.provider
        finally:
            await server.stop()
    elif request.param == "discord":
        yield DiscordActivity(
            FakeDiscordPresenceSource(
                states={
                    "111": DiscordPresenceState("idle", game="Generated"),
                    "222": DiscordPresenceState("dnd"),
                }
            ),
            FakeVoicePresenceSource(channels={"111": VoiceChannelRef("example", "Voice")}),
        )
    else:
        yield FakeActivitySource(
            "ea",
            (
                ActivityObservation(
                    "ea",
                    "111",
                    datetime.now(UTC),
                    "observed",
                    "away",
                    (Activity("playing", "Generated"),),
                ),
                ActivityObservation("ea", "222", datetime.now(UTC), "private_hidden"),
                ActivityObservation("ea", "missing", datetime.now(UTC), "unavailable"),
            ),
        )


async def test_scoped_observations(source: ActivitySource):
    assert not [item async for item in source.observations(frozenset())]
    rows = {
        item.account_id: item async for item in source.observations(frozenset({"111", "missing"}))
    }
    assert set(rows) == {"111", "missing"}
    assert all(
        r.source == source.source and r.observed_at.utcoffset() is not None for r in rows.values()
    )
    assert rows["111"].activities[0].kind == "playing"
    assert rows["missing"].visibility == "unavailable"
    assert not rows["missing"].activities
    if source.source == "discord":
        assert rows["111"].availability == "idle"
        assert rows["111"].activities[-1].kind == "voice"
    else:
        (hidden,) = [item async for item in source.observations(frozenset({"222"}))]
        assert hidden.visibility == "private_hidden" and not hidden.activities
