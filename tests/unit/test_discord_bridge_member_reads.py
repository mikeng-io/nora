"""The discord-bridge's member reads answer from the members its gateway
connection holds: the members of a room and of a server, and the name fallback
of an outbound mention. The fake Discord REST base serves the members list
only as a tripwire; a read that reaches it is the per-read REST call this
bridge no longer makes.
"""

from __future__ import annotations

import pytest
from aiohttp import web

from nora.domain.activity import SourceAnswer, round_outcome
from nora.domain.models import ConversationTarget
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint
from nora.platform.bridge.client import BridgeRoster
from nora.platform.bridge.contract import PlatformMemberItem
from nora.platform.bridge.serving import bridge_services
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.bridge_app import DiscordBridge
from nora.platform.discord.bridge_control import (
    BridgeControlClient,
    BridgeDiscordPresence,
    BridgeVoicePresence,
)
from nora.platform.discord.discord_presence import DiscordActivity, DiscordPresence
from nora.platform.discord.voice_presence import DiscordVoicePresence
from nora.subject.platform_bridge import StandInBridge
from nora.web.v1.services import issue_service_credential
from tests.fakes import (
    FakeDiscordChannel,
    FakeDiscordClient,
    FakeDiscordGuild,
    FakeDiscordMember,
)
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

CREDENTIAL, RECOGNISER = issue_service_credential()
GUILD = "100000000000000001"
CHANNEL = "100000000000000002"
MEMBER = "100000000000000004"
OTHER = "100000000000000005"
CONV = f"{GUILD}/{CHANNEL}"


@pytest.fixture
async def world(aiohttp_server):
    rest: dict = {"member_reads": [], "posts": []}

    async def members(req: web.Request) -> web.Response:
        rest["member_reads"].append(req.match_info["guild_id"])
        return web.json_response([])

    async def post_message(req: web.Request) -> web.Response:
        rest["posts"].append(await req.json())
        return web.json_response({"id": "777000111"})

    app = web.Application()
    app.router.add_get("/guilds/{guild_id}/members", members)
    app.router.add_post("/channels/{channel_id}/messages", post_message)
    rest_server = await aiohttp_server(app)

    guild = FakeDiscordGuild(int(GUILD))
    guild.channels.append(FakeDiscordChannel(int(CHANNEL), "general", guild, 0))
    guild.add_member(FakeDiscordMember(int(MEMBER))).nick = "Alice"
    client = FakeDiscordClient([guild])
    bridge = DiscordBridge(
        services=bridge_services(RECOGNISER), account_key="unit-account",
        client=client,
        bot_token="unit-bot-token",  # noqa: S106 — a synthetic fixture token
        api_base=str(rest_server.make_url("")).rstrip("/"))
    await bridge.start()  # the fake client's `start` fires `on_ready`
    bridge.attach(records=StandInBridge("discord").records)  # nothing is asked of it here
    server = await aiohttp_server(bridge.routes())
    endpoint = BridgeEndpoint(str(server.make_url("")), CREDENTIAL)
    async with BridgeCalls(endpoint) as calls:
        yield {"bridge": bridge, "client": client, "guild": guild, "rest": rest, "calls": calls,
               "endpoint": endpoint}


async def test_a_loaded_guild_answers_its_members_with_no_rest_read(world):
    roster = await BridgeRoster("discord", world["endpoint"]).roster(conversation_id=CONV)
    rows = await world["calls"].all_of("members", within=GUILD)

    assert roster.available is True
    assert roster.members == (frozenset({MEMBER}),)
    assert roster.member_names == {MEMBER: ("Alice", f"m{MEMBER}")}
    assert rows.items == ({"id": MEMBER, "name": "Alice", "names": ["Alice", f"m{MEMBER}"],
                           "accounts": [MEMBER], "bot": False, "in_room": None},)
    assert world["rest"]["member_reads"] == []


async def test_whoever_may_not_read_a_channel_is_told_as_outside_it(world):
    world["guild"].add_member(FakeDiscordMember(int(OTHER)))
    world["guild"].channels[0].closed_to.add(int(OTHER))
    roster = await BridgeRoster("discord", world["endpoint"]).roster(conversation_id=CONV)

    assert roster.members == (frozenset({MEMBER}), frozenset({OTHER}))
    assert roster.outside == {OTHER}


async def test_a_channel_that_is_not_held_has_no_list(world):
    world["guild"].channels.clear()
    roster = await BridgeRoster("discord", world["endpoint"]).roster(conversation_id=CONV)

    assert await world["calls"].all_of("members", room=CONV) is None
    assert roster.available is False


@pytest.mark.parametrize("told", [
    pytest.param([None], id="a bridge from before it said so"),
    pytest.param(["false"], id="not yes or no"), pytest.param([True, None], id="said of some"),
    pytest.param([], id="nobody, not even her")])
async def test_a_bridge_that_does_not_say_who_is_in_the_channel_has_no_list(
    world, monkeypatch, told,
):
    async def servers_list(_query):
        return [PlatformMemberItem.model_construct(
            id=str(n), name=None, accounts=[str(n)], in_room=said) for n, said in enumerate(told)]

    monkeypatch.setattr(world["bridge"].reads, "members", servers_list)
    roster = await BridgeRoster("discord", world["endpoint"]).roster(conversation_id=CONV)

    assert roster.available is False


async def test_a_mention_resolves_from_the_held_members(world):
    target = ConversationTarget(
        platform="discord", conversation_id=CONV, conversation_type="group")

    result = await world["bridge"]._sender.send(target, "@Alice hi")

    assert result.ok is True
    assert world["rest"]["posts"] == [{
        "content": f"<@{MEMBER}> hi",
        "allowed_mentions": {"parse": [], "users": [MEMBER]}}]
    assert world["rest"]["member_reads"] == []


@pytest.mark.parametrize("mode", ["direct", "bridge"])
async def test_whoever_may_not_read_a_channel_is_not_mentioned_in_it(world, mode):
    world["guild"].channels[0].closed_to.add(int(MEMBER))
    sender = world["bridge"]._sender
    if mode == "direct":
        adapter = DiscordAdapter("tok", base_url=sender._base_url)
        adapter._current_client, adapter._listener = world["client"], world["bridge"]._listener
        sender = adapter._sender

    await sender.send(ConversationTarget(
        platform="discord", conversation_id=CONV, conversation_type="group"), "@Alice hi")

    assert world["rest"]["posts"] == [{
        "content": "@Alice hi", "allowed_mentions": {"parse": [], "users": []}}]


@pytest.mark.parametrize("break_it", [
    pytest.param(lambda w: w["client"]._handlers["on_disconnect"](), id="disconnected"),
    pytest.param(lambda w: w["client"]._handlers["on_guild_unavailable"](w["guild"]),
                 id="stale-after-outage"),
])
async def test_a_held_list_that_may_be_wrong_is_unavailable(world, break_it):
    await break_it(world)

    assert await world["calls"].all_of("members", within=GUILD) is None
    assert await world["calls"].all_of("members", room=CONV) is None
    roster = await BridgeRoster("discord", world["endpoint"]).roster(conversation_id=CONV)
    assert roster.available is False
    assert world["rest"]["member_reads"] == []


@pytest.mark.parametrize("mode", ["direct", "bridge"])
async def test_what_people_do_is_answered_only_while_the_gateway_is_connected(world, mode):
    """The client keeps its members while it reconnects, and they say what was so before."""
    if mode == "direct":
        adapter = DiscordAdapter("tok")
        adapter._current_client = world["client"]
        adapter._listener = world["bridge"]._listener
        source = DiscordActivity(
            DiscordPresence(adapter=adapter), DiscordVoicePresence(adapter=adapter))
    else:
        control = BridgeControlClient(world["endpoint"])
        source = DiscordActivity(
            BridgeDiscordPresence(control=control), BridgeVoicePresence(control=control))

    async def told() -> tuple[str | None, set[str]]:
        items = [item async for item in source.observations(frozenset({MEMBER}))]
        return (round_outcome([i for i in items if isinstance(i, SourceAnswer)]),
                {i.visibility for i in items if not isinstance(i, SourceAnswer)})

    handlers = world["client"]._handlers
    assert await told() == ("ok", {"observed"})
    await handlers["on_disconnect"]()
    assert await told() == ("unavailable", {"unavailable"})
    await handlers["on_resumed"]()
    assert await told() == ("ok", {"observed"})
    world["bridge"]._listener.connected = False  # never ready, as before the first one
    assert await told() == ("unavailable", {"unavailable"})


async def test_a_server_she_is_not_in_is_no_such_server_and_one_not_shown_yet_is_unread(world):
    """The first has no rooms to wait for; the second may have, so nobody can say."""
    elsewhere = await world["calls"].all_of("rooms", within="100000000000000099")
    assert elsewhere is not None and not elsewhere.found
    world["guild"].unavailable = True
    assert await world["calls"].all_of("rooms", within=GUILD) is None
