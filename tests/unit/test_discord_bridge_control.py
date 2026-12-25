"""The app's side of a Discord bridge: reads through the `platform` contract, the player and the
voice at addresses of their own. The real client asks a real local server each time."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.models import ConversationTarget
from nora.domain.ports import (
    DiscordPresenceState,
    MusicToolOutcome,
    Speaker,
    SpeakResult,
    VoiceChannelRef,
)
from nora.platform.bridge.calls import BridgeEndpoint, Listed
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.contract import OwnAccountItem, PlatformActivityItem, PlatformRoomItem
from nora.platform.bridge.serving import bridge_services
from nora.platform.discord.bridge_control import (
    BridgeChannelDirectory,
    BridgeControlClient,
    BridgeDiscordAdapter,
    BridgeDiscordPresence,
    BridgeMusicTool,
    BridgeVoicePresence,
)
from nora.subject.platform_bridge import SaidByPlatform, StandInBridge
from nora.web.v1 import RoomRef
from nora.web.v1.services import issue_service_credential
from tests.fakes import FakeClock
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

TOKEN, VOICE_TOKEN = "nora-herself", "for-player-and-voice"
GUILD = "100000000000000001"
CHANNEL = "100000000000000002"
MEMBER = "100000000000000003"


class _Said(SaidByPlatform):
    """What the bridge can say now; what `state` lacks it cannot read."""

    def __init__(self, state: dict) -> None:
        super().__init__(account=OwnAccountItem(id="999", name="nora", accounts=["999"]))
        self._state = state

    async def rooms(self, query):
        self._state["rooms_asked"].append(query.within)
        listed = self._state["rooms"].get(query.within)
        return None if listed is None else [
            PlatformRoomItem(id=f"{query.within}/{channel}", name=name, threads=threads)
            for channel, (name, threads) in listed.items()]

    async def activity(self, query):
        said = self._state["activity"]
        return None if said is None else [item for item in said if item.kind == query.kind]


def _bridge_app(state: dict) -> web.Application:
    """The contract from a stand-in, and the player and voice behind the shared token."""

    @web.middleware
    async def auth(req: web.Request, handler):
        beside = req.path.startswith(("/v1/music/", "/v1/voice/"))
        if beside and req.headers.get("Authorization") != f"Bearer {VOICE_TOKEN}":
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(req)

    async def music(req: web.Request) -> web.Response:
        state["music"].append((req.match_info["op"], await req.json()))
        outcome = state["music_outcome"]
        if outcome is None:
            return web.json_response({"error": "down"}, status=503)
        return web.json_response({"outcome": outcome})

    async def voice_state(req: web.Request) -> web.Response:
        state["voice_state"].append(req.match_info["guild_id"])
        return web.json_response(state["voice"])

    async def speech(req: web.Request) -> web.Response:
        data = await req.read()
        state["speech"].append((req.match_info["guild_id"], data,
                                req.headers.get("X-Speech-Media-Type")))
        return web.Response(status=state["speech_status"])

    app = web.Application(middlewares=[auth])
    app.router.add_post("/v1/music/{op}", music)
    app.router.add_get("/v1/voice/{guild_id}", voice_state)
    app.router.add_post("/v1/voice/{guild_id}/speech", speech)
    StandInBridge("discord", _Said(state), actions=state["actions"]).serve_on(app)
    return app


@pytest.fixture
def bridge_state() -> dict:
    return {
        "music": [], "rooms_asked": [], "voice_state": [], "speech": [], "actions": [],
        "music_outcome": {"status": "ok", "title": "t", "url": "u",
                          "queued": False, "note": ""},
        "activity": [], "rooms": {},
        "voice": {"connected": True, "session": True, "generation": "g1",
                  "channel_id": CHANNEL},
        "speech_status": 204,
    }


@pytest.fixture
async def server(bridge_state):
    server = TestServer(_bridge_app(bridge_state))
    await server.start_server()
    yield server
    await server.close()


@pytest.fixture
def control(server) -> BridgeControlClient:
    return BridgeControlClient(
        BridgeEndpoint(base_url=str(server.make_url("")).rstrip("/"), token=TOKEN),
        voice_token=VOICE_TOKEN)


async def test_music_tool_forwards_and_maps(control, bridge_state):
    tool = BridgeMusicTool(control=control)
    outcome = await tool.play(
        conversation_id=f"{GUILD}/{CHANNEL}",
        sender_ids=frozenset({MEMBER}), query_or_url="song",
    )
    assert outcome.status == "ok" and outcome.title == "t"
    op, body = bridge_state["music"][-1]
    assert op == "play"
    assert body["conversation_id"] == f"{GUILD}/{CHANNEL}"
    assert body["sender_ids"] == [MEMBER]
    assert body["query_or_url"] == "song"


async def test_music_tool_transport_failure_is_unavailable(control, bridge_state):
    bridge_state["music_outcome"] = None  # bridge answers 503
    outcome = await BridgeMusicTool(control=control).skip(
        conversation_id=f"{GUILD}/{CHANNEL}")
    assert outcome == MusicToolOutcome(status="unavailable")


async def test_who_is_in_voice_and_where(control, bridge_state):
    bridge_state["activity"] = [PlatformActivityItem(
        id=MEMBER, kind="in_voice", room=RoomRef(id=f"{GUILD}/777", name="hall"))]
    out = await BridgeVoicePresence(control=control).in_voice(
        member_ids=frozenset({MEMBER}))
    assert out == {MEMBER: VoiceChannelRef(channel_id="777", channel_name="hall")}


async def test_who_is_online_and_what_they_play(control, bridge_state):
    bridge_state["activity"] = [PlatformActivityItem(
        id=MEMBER, kind="online", state="online", game="x")]
    out = await BridgeDiscordPresence(control=control).presence(
        member_ids=frozenset({MEMBER}))
    assert out == {MEMBER: DiscordPresenceState(
        status="online", game="x", listening=None, custom_status=None)}


async def test_activity_the_bridge_cannot_read_is_none_never_nobody(control, bridge_state):
    asked = frozenset({MEMBER})
    voice, presence = BridgeVoicePresence(control=control), BridgeDiscordPresence(control=control)
    assert (await voice.in_voice(member_ids=asked), await presence.presence(member_ids=asked)) == (
        {}, {})
    bridge_state["activity"] = None
    assert (await voice.in_voice(member_ids=asked), await presence.presence(member_ids=asked)) == (
        None, None)


async def test_channel_directory_snapshot_and_staleness(control, bridge_state):
    bridge_state["rooms"] = {GUILD: {CHANNEL: ("general", ["999"])}}
    clock = FakeClock()
    directory = BridgeChannelDirectory(
        control=control, guild_ids=[GUILD], ttl_seconds=30.0, clock=clock)
    # Nothing refreshed yet — unknown, not empty.
    assert directory.guild_channels(guild_id=GUILD) is None
    await directory.refresh()
    assert directory.guild_channels(guild_id=GUILD) == {CHANNEL: "general"}
    assert directory.parent_channel(channel_id="999") == CHANNEL
    # A stale snapshot is unavailable, not silently old.
    clock.advance(120)
    assert directory.guild_channels(guild_id=GUILD) is None
    assert directory.parent_channel(channel_id="999") is None


async def test_every_server_is_asked_for_and_one_unread_is_never_empty(control, bridge_state):
    unread = "100000000000000009"
    bridge_state["rooms"] = {GUILD: {CHANNEL: ("general", [])}}
    directory = BridgeChannelDirectory(control=control, guild_ids=[GUILD, unread])
    await directory.refresh()
    assert set(bridge_state["rooms_asked"]) == {GUILD, unread}
    assert directory.guild_channels(guild_id=GUILD) == {CHANNEL: "general"}
    assert directory.guild_channels(guild_id=unread) is None


async def test_a_server_whose_read_hangs_holds_up_no_other_and_is_unavailable():
    """Each server's listing is as old as its own read, counted from before it."""
    clock, answered, hung = FakeClock(), asyncio.Event(), "100000000000000009"

    async def all_of(_collection, *, within):
        if within == hung:
            await asyncio.Event().wait()
        clock.advance(4)
        answered.set()
        return Listed(({"id": f"{GUILD}/{CHANNEL}", "name": "general"},))

    directory = BridgeChannelDirectory(
        control=SimpleNamespace(calls=SimpleNamespace(all_of=all_of)), guild_ids=[GUILD, hung],
        read_seconds=0.05, clock=clock)
    refreshing = asyncio.ensure_future(directory.refresh())
    await answered.wait()
    await asyncio.sleep(0)
    assert not refreshing.done()
    assert directory.guild_channels(guild_id=GUILD) == {CHANNEL: "general"}
    assert directory.listing_age(guild_id=GUILD) == 4

    await refreshing
    assert directory.guild_channels(guild_id=GUILD) == {CHANNEL: "general"}
    assert directory.guild_channels(guild_id=hung) is None


def _speaker(audio: bytes = b"pcm") -> Speaker:
    speaker = Mock(spec=Speaker)
    speaker.speak = AsyncMock(return_value=SpeakResult(
        available=True, audio=audio, media_type="audio/wav"))
    return speaker


def _delegate(server) -> BridgeAdapter:
    return BridgeAdapter("discord", BridgeEndpoint(
        base_url=str(server.make_url("")).rstrip("/"), token=TOKEN))


async def test_voice_send_forwards_speech_to_session(control, server, bridge_state):
    adapter = BridgeDiscordAdapter(
        delegate=_delegate(server), control=control, speaker=_speaker())
    target = ConversationTarget(
        platform="discord", conversation_id=f"{GUILD}/{CHANNEL}",
        conversation_type="group", voice=True)
    result = await adapter.send(target=target, text="hello there")
    assert result.ok is True
    # Bounded bytes reached the bridge's speech route for the right guild.
    guild, data, media_type = bridge_state["speech"][-1]
    assert guild == GUILD and data == b"pcm" and media_type == "audio/wav"
    assert bridge_state["actions"] == []  # no text send


async def test_voice_send_without_session_falls_back_to_text(
        control, server, bridge_state):
    bridge_state["voice"] = {"connected": False, "session": False,
                             "generation": None, "channel_id": None}
    adapter = BridgeDiscordAdapter(
        delegate=_delegate(server), control=control, speaker=_speaker())
    target = ConversationTarget(
        platform="discord", conversation_id=f"{GUILD}/{CHANNEL}",
        conversation_type="group", voice=True)
    result = await adapter.send(target=target, text="read it instead")
    assert result.ok is True
    # The words went as a send, speech never paid for.
    assert bridge_state["actions"], "expected a text send"
    assert bridge_state["speech"] == []


async def test_voice_send_unspeakable_text_falls_back(
        control, server, bridge_state):
    adapter = BridgeDiscordAdapter(
        delegate=_delegate(server), control=control, speaker=_speaker())
    target = ConversationTarget(
        platform="discord", conversation_id=f"{GUILD}/{CHANNEL}",
        conversation_type="group", voice=True)
    result = await adapter.send(target=target, text="see https://example.com/x")
    assert result.ok is True
    assert bridge_state["speech"] == []


async def test_adapter_delegates_identity_and_health(control, server):
    adapter = BridgeDiscordAdapter(
        delegate=_delegate(server), control=control, speaker=None)
    identity = await adapter.resolve_identity()
    assert identity.primary == "999"
    health = await adapter.health()
    assert health.connected is True


async def test_a_caller_the_bridge_does_not_know_is_told_nothing(server, aiohttp_server):
    """Neither half takes the other's word for who asks."""
    _credential, recogniser = issue_service_credential()
    part = StandInBridge("discord", SaidByPlatform(activity_there=[])).part(
        bridge_services(recogniser))
    knows_nobody_here = await aiohttp_server(part)
    control = BridgeControlClient(BridgeEndpoint(str(server.make_url("")), VOICE_TOKEN),
                                  voice_token=TOKEN)
    outcome = await BridgeMusicTool(control=control).status(
        conversation_id=f"{GUILD}/{CHANNEL}")
    assert outcome.status == "unavailable"
    await control.close()
    control = BridgeControlClient(BridgeEndpoint(str(knows_nobody_here.make_url("")), TOKEN))
    assert await BridgeVoicePresence(control=control).in_voice(
        member_ids=frozenset({MEMBER})) is None
    await control.close()
