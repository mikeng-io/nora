"""All adapters emit only requested accounts, including explicit read failures, and say of each
request whether the source itself answered."""

from datetime import UTC, datetime

import pytest

from nora.domain.activity import (
    Activity,
    ActivityObservation,
    ActivitySource,
    SourceAnswer,
    round_outcome,
)
from nora.domain.ports import DiscordPresenceState, VoiceChannelRef
from nora.platform.discord.discord_presence import DiscordActivity
from nora.testing.activity import FakeActivitySource
from nora.testing.online import FakeDiscordPresenceSource, FakeVoicePresenceSource
from tests.contract.test_steam_presence_contract import PRIVATE, PUBLIC, _SteamAdapter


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
                    PUBLIC: DiscordPresenceState("idle", game="Generated"),
                    PRIVATE: DiscordPresenceState("dnd"),
                }
            ),
            FakeVoicePresenceSource(channels={PUBLIC: VoiceChannelRef("example", "Voice")}),
        )
    else:
        yield FakeActivitySource(
            "ea",
            (
                ActivityObservation(
                    "ea",
                    PUBLIC,
                    datetime.now(UTC),
                    "observed",
                    "away",
                    (Activity("playing", "Generated"),),
                ),
                ActivityObservation("ea", PRIVATE, datetime.now(UTC), "private_hidden"),
                ActivityObservation("ea", "missing", datetime.now(UTC), "unavailable"),
            ),
        )


async def _round(source: ActivitySource, *accounts: str):
    """What a round yields of the accounts, and of the source."""
    items = [item async for item in source.observations(frozenset(accounts))]
    answers = [item for item in items if isinstance(item, SourceAnswer)]
    return [item for item in items if not isinstance(item, SourceAnswer)], answers


async def test_scoped_observations(source: ActivitySource):
    assert not [item async for item in source.observations(frozenset())]
    found, answers = await _round(source, PUBLIC, "missing")
    assert round_outcome(answers) == "ok", "an account it does not know is no fault of the source"
    rows = {item.account_id: item for item in found}
    assert set(rows) == {PUBLIC, "missing"}
    assert all(
        r.source == source.source and r.observed_at.utcoffset() is not None for r in rows.values()
    )
    assert rows[PUBLIC].activities[0].kind == "playing"
    assert rows["missing"].visibility == "unavailable"
    assert not rows["missing"].activities
    if source.source == "discord":
        assert rows[PUBLIC].availability == "idle"
        assert rows[PUBLIC].activities[-1].kind == "voice"
    else:
        (hidden,), answers = await _round(source, PRIVATE)
        assert hidden.visibility == "private_hidden" and not hidden.activities
        assert round_outcome(answers) == "ok"


@pytest.mark.parametrize(("mode", "outcome"), [
    ("unauth", "refused"), ("limited", "refused"), ("broken", "unavailable"),
    ("notjson", "unavailable"), ("odd", "unavailable"), ("malformed", "ok"),
])
async def test_steam_says_whether_it_answered_or_turned_her_away(mode, outcome):
    server = _SteamAdapter()
    await server.start()
    try:
        server.mode = mode
        (item,), answers = await _round(server.provider, PUBLIC)
    finally:
        await server.stop()
    assert item.visibility == "unavailable", "the account's own row is the same in every case"
    assert answers == [SourceAnswer(outcome)]


@pytest.mark.parametrize("bad", [
    "generated-name", "https://steamcommunity.example/id/x", "STEAM_0:1:4", "7656119000000011",
    "７６５６１１９０００００００１１１"])
async def test_a_malformed_steam_id_is_its_accounts_own_fault(bad):
    """Linking accepts any text. The host here refuses a whole request for one such id."""
    server = _SteamAdapter()
    await server.start()
    try:
        server.mode = "strict"
        found, answers = await _round(server.provider, PUBLIC, bad)
        assert {item.account_id: item.visibility for item in found} == {
            PUBLIC: "observed", bad: "unavailable"}
        assert answers == [SourceAnswer("ok")]
        assert (await _round(server.provider, bad))[1] == [SourceAnswer("ok")], "nobody to ask"
        assert server.requests == [PUBLIC]
    finally:
        await server.stop()


async def test_steam_that_cannot_be_reached_did_not_answer():
    server = _SteamAdapter()
    await server.start()
    await server.stop()
    _, answers = await _round(server.provider, PUBLIC)
    assert answers == [SourceAnswer("unavailable")]


@pytest.mark.parametrize(("presence_fails", "voice_fails", "outcome"), [
    (False, False, "ok"), (True, False, "degraded"), (False, True, "degraded"),
    (True, True, "unavailable"),
])
async def test_discord_answers_for_presence_and_for_voice(presence_fails, voice_fails, outcome):
    source = DiscordActivity(FakeDiscordPresenceSource(fail=presence_fails),
                             FakeVoicePresenceSource(fail=voice_fails))
    assert round_outcome((await _round(source, PUBLIC))[1]) == outcome


@pytest.mark.parametrize(("answers", "outcome"), [
    ((), None), (("ok", "ok"), "ok"), (("ok", "refused"), "degraded"),
    (("unavailable", "ok"), "degraded"), (("refused", "refused"), "refused"),
    (("refused", "unavailable"), "unavailable"),
])
def test_a_round_is_what_its_requests_say_together(answers, outcome):
    assert round_outcome([SourceAnswer(answer) for answer in answers]) == outcome
