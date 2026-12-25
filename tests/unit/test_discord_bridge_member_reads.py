"""The discord-bridge's member reads answer from the members its gateway
connection holds: the `roster` and `members` read ops and the name fallback
of an outbound mention. The fake Discord REST base serves the members list
only as a tripwire; a read that reaches it is the per-read REST call this
bridge no longer makes.
"""

from __future__ import annotations

import pytest
from aiohttp import web

from nora.domain.activity import SourceAnswer, round_outcome
from nora.domain.models import ConversationTarget
from nora.platform.bridge.client import BridgeEndpoint
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.bridge_app import DiscordBridge
from nora.platform.discord.bridge_control import (
    BridgeControlClient,
    BridgeDiscordPresence,
    BridgeVoicePresence,
)
from nora.platform.discord.discord_presence import DiscordActivity, DiscordPresence
from nora.platform.discord.voice_presence import DiscordVoicePresence
from tests.fakes import FakeDiscordClient, FakeDiscordGuild, FakeDiscordMember
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

TOKEN = "unit-bearer"  # noqa: S105 — a synthetic fixture token, not a secret
GUILD = "100000000000000001"
CHANNEL = "100000000000000002"
MEMBER = "100000000000000004"
CONV = f"{GUILD}/{CHANNEL}"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
async def world(aiohttp_server, aiohttp_client):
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
    guild.add_member(FakeDiscordMember(int(MEMBER))).nick = "Alice"
    client = FakeDiscordClient([guild])
    bridge = DiscordBridge(
        api_token=TOKEN, account_key="unit-account", client=client,
        bot_token="unit-bot-token",  # noqa: S106 — a synthetic fixture token
        api_base=str(rest_server.make_url("")).rstrip("/"))
    await bridge.start()  # the fake client's `start` fires `on_ready`
    http = await aiohttp_client(bridge.routes())

    async def read(op: str, params: dict) -> dict:
        resp = await http.post("/v1/reads", json={"op": op, "params": params}, headers=AUTH)
        return await resp.json()

    return {"bridge": bridge, "client": client, "guild": guild, "rest": rest, "read": read,
            "url": str(http.make_url("")).rstrip("/")}


async def test_a_loaded_guild_answers_its_members_with_no_rest_read(world):
    roster = await world["read"]("roster", {"conversation_id": CONV})
    rows = await world["read"]("members", {"guild_id": GUILD})

    assert roster["available"] is True
    assert roster["value"] == {"members": [[MEMBER]],
                               "member_names": {MEMBER: ["Alice", f"m{MEMBER}"]},
                               "room_name": "", "server_name": ""}
    assert rows["available"] is True
    assert rows["value"] == {"members": [{
        "nick": "Alice",
        "user": {"id": MEMBER, "username": f"m{MEMBER}", "global_name": None,
                 "bot": False, "system": False}}]}
    assert world["rest"]["member_reads"] == []


async def test_a_mention_resolves_from_the_held_members(world):
    target = ConversationTarget(
        platform="discord", conversation_id=CONV, conversation_type="group")

    result = await world["bridge"]._sender.send(target, "@Alice hi")

    assert result.ok is True
    assert world["rest"]["posts"] == [{
        "content": f"<@{MEMBER}> hi",
        "allowed_mentions": {"parse": [], "users": [MEMBER]}}]
    assert world["rest"]["member_reads"] == []


@pytest.mark.parametrize("break_it", [
    pytest.param(lambda w: w["client"]._handlers["on_disconnect"](), id="disconnected"),
    pytest.param(lambda w: w["client"]._handlers["on_guild_unavailable"](w["guild"]),
                 id="stale-after-outage"),
])
async def test_a_held_list_that_may_be_wrong_answers_cache_unavailable(world, break_it):
    await break_it(world)

    for op, params in (("roster", {"conversation_id": CONV}), ("members", {"guild_id": GUILD})):
        body = await world["read"](op, params)
        assert body["available"] is False, op
        assert body["value"] is None
        assert body["reason"] == "cache_unavailable"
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
        control = BridgeControlClient(BridgeEndpoint(base_url=world["url"], token=TOKEN))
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
