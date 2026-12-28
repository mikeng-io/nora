"""The app's side of a Discord bridge: reads through the `platform` contract; the
player's are tested beside the player. The real client asks a real local server."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget
from nora.domain.ports import (
    DiscordPresenceState,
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
    BridgeVoicePresence,
    Voiced,
)
from nora.subject.platform_bridge import SaidByPlatform, StandInBridge
from nora.web.v1 import RoomRef
from nora.web.v1.services import issue_service_credential
from tests.fakes import FakeClock
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

TOKEN = "nora-herself"  # noqa: S105 — a synthetic one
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
    app = web.Application()
    StandInBridge("discord", _Said(state), actions=state["actions"]).serve_on(app)
    return app


@pytest.fixture
def bridge_state() -> dict:
    return {
        "rooms_asked": [], "actions": [], "activity": [], "rooms": {},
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
        BridgeEndpoint(base_url=str(server.make_url("")).rstrip("/"), token=TOKEN))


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


async def test_adapter_delegates_identity_and_health(control, server):
    adapter = BridgeDiscordAdapter(
        delegate=BridgeAdapter("discord", BridgeEndpoint(
            base_url=str(server.make_url("")).rstrip("/"), token=TOKEN)),
        control=control, speaker=None)
    identity = await adapter.resolve_identity()
    assert identity.primary == "999"
    health = await adapter.health()
    assert health.connected is True
    assert await adapter.own_address() == await adapter.own_handle() is not None


async def test_a_discord_facade_answers_the_one_private_chat_and_keeps_its_owner(
    control, server, monkeypatch,
):
    async def act(self, operation):
        return {"outcome": "complete", "messages": ["1"]}

    async def nobody(address):
        return False

    monkeypatch.setattr(BridgeAdapter, "_act", act)
    root = BridgeDiscordAdapter(
        delegate=BridgeAdapter("discord", BridgeEndpoint(
            base_url=str(server.make_url("")).rstrip("/"), token=TOKEN), dm_gate=nobody),
        control=control, speaker=None)
    owner = ActionOwner(kind="otp_challenge", id="c-1")
    bound = root.answering("@me/77").bind_owner(owner)
    assert bound.action_owner == owner
    assert [(await one.send(target=ConversationTarget("discord", room, "dm"), text="hello")).ok
            for one, room in ((bound, "@me/77"), (bound, "@me/78"), (root, "@me/77"))
            ] == [True, False, False]


async def test_a_caller_the_bridge_does_not_know_is_told_nothing(aiohttp_server):
    _credential, recogniser = issue_service_credential()
    part = StandInBridge("discord", SaidByPlatform(activity_there=[])).part(
        bridge_services(recogniser))
    knows_nobody_here = await aiohttp_server(part)
    control = BridgeControlClient(BridgeEndpoint(str(knows_nobody_here.make_url("")), TOKEN))
    assert await control.activity("online", ["1"]) is None
    assert (await control.music("clear", f"{GUILD}/{CHANNEL}", room=f"{GUILD}/{CHANNEL}")
            ).ended is Voiced.REFUSED
