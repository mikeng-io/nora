"""A Discord server's list through REST, and who of a held list may read one channel.

Each of four refusals must answer unavailable rather than an empty list: every room-scoped tool
would answer «there is nobody here» when the truth is «I could not look». The fake answers like the
real endpoint, wrong calls too: 403 for a missing privileged intent, 404 for a server the bot is
not in, 500 for an outage.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import discord
import pytest
from aiohttp import web

from nora.domain.identity import Identifier
from nora.domain.managed import ObservedRows
from nora.platform.discord.discovery import DiscordDiscovery
from nora.platform.discord.listener import DiscordListener
from nora.platform.discord.roster import (
    MAX_MEMBERS_PER_PAGE,
    DiscordRoster,
    HeldRoster,
    channel_readers,
    held_member_rows,
)
from tests.fakes import (
    FakeDiscordChannel,
    FakeDiscordClient,
    FakeDiscordGuild,
    FakeDiscordMember,
)

GUILD = "100000000000000203"
CHANNEL = "100000000000000204"
ROOM = f"{GUILD}/{CHANNEL}"


@pytest.fixture
async def api(aiohttp_server):
    """A stand-in for `GET /guilds/{id}/members` that distinguishes its own
    failure modes instead of answering everything identically."""
    state: dict = {"status": 200, "members": [], "calls": [], "body": None, "stray": []}

    async def handler(request: web.Request) -> web.Response:
        state["calls"].append(request.match_info["guild"])
        if state["status"] != 200:
            return web.json_response({"message": "no"}, status=state["status"])
        if state["body"] is not None:
            return web.json_response(state["body"])
        return web.json_response(state["members"])

    async def stray(request: web.Request) -> web.Response:
        state["stray"].append(request.path_qs)
        return web.json_response([])

    app = web.Application()
    app.router.add_get("/guilds/{guild}/members", handler)
    app.router.add_route("*", "/{tail:.*}", stray)
    server = await aiohttp_server(app)
    server.state = state
    return server


def _roster(server) -> DiscordRoster:
    return DiscordRoster("tok", base_url=str(server.make_url("")).rstrip("/"))


async def test_a_servers_list_is_its_member_rows(api):
    api.state["members"] = [
        {"user": {"id": "100000000000000001", "username": "someone"}},
        {"user": {"id": "100000000000000002", "username": "other"}},
    ]

    rows = await _roster(api).guild_members(GUILD)

    assert rows == api.state["members"]
    assert api.state["calls"] == [GUILD]


async def test_a_forbidden_read_names_the_missing_intent_in_the_log(api, caplog):
    """403: the GUILD_MEMBERS privileged intent is off, and the log names it.

    An empty roster would blind every room-scoped tool. A 500 gives the same unavailable roster,
    so the intent-naming log line is the contract (the runbook greps it)."""
    api.state["status"] = 403

    with caplog.at_level(logging.ERROR, logger="nora.discord.roster"):
        rows = await _roster(api).guild_members(GUILD)

    assert rows is None
    assert any(
        "roster read forbidden" in r.message and "GUILD_MEMBERS" in r.message
        for r in caplog.records
    ), "the 403 must name the privileged intent — the runbook greps for it"


async def test_an_http_error_is_unavailable_not_an_empty_room(api):
    api.state["status"] = 500

    rows = await _roster(api).guild_members(GUILD)

    assert rows is None


async def test_a_server_repeating_the_same_full_page_refuses_the_whole_read(api):
    """A server ignoring the cursor cannot establish a complete roster."""
    api.state["members"] = [{"user": {"id": str(i + 1)}} for i in range(MAX_MEMBERS_PER_PAGE)]

    rows = await _roster(api).guild_members(GUILD)

    assert rows is None


@pytest.mark.parametrize("bad", [
    "", "no-id", "../users/@me", f"{GUILD}?limit=1", f"{GUILD}%2F..%2Fx", "\u0661\u0662",
    f"+{GUILD}",
])
async def test_a_malformed_server_id_is_unavailable_and_never_reaches_the_network(
    api, bad,
):
    """An id that is not a snowflake never becomes part of a request path."""
    rows = await _roster(api).guild_members(bad)

    assert rows is None
    assert api.state["calls"] == []
    assert api.state["stray"] == []


async def test_an_unreachable_api_never_raises():
    roster = DiscordRoster("tok", base_url="http://127.0.0.1:1", timeout_seconds=0.2)
    rows = await roster.guild_members(GUILD)

    assert rows is None


async def test_a_non_list_body_is_unavailable(api):
    """Discord answering an object where a list was expected is a shape change,
    not an empty guild."""
    api.state["body"] = {"message": "unexpected"}

    rows = await _roster(api).guild_members(GUILD)

    assert rows is None


async def test_a_member_row_with_no_usable_id_is_reported_not_silently_dropped(api, caplog):
    """Losing even one member cannot produce an available disclosure roster."""
    api.state["members"] = [
        {"user": {"id": "100000000000000001"}},
        {"user": {}},                      # no id at all
        {"user": {"id": 12345}},           # not a string
        {"not_a_user": {}},                # wrong shape entirely
    ]

    with caplog.at_level(logging.ERROR, logger="nora.discord.roster"):
        rows = await _roster(api).guild_members(GUILD)

    assert rows is None
    assert any("malformed member rows" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# The held list: the members the live gateway connection already holds
# ---------------------------------------------------------------------------


ALICE = "100000000000000001"
BOT = "100000000000000002"


def _guild(**overrides) -> FakeDiscordGuild:
    guild = FakeDiscordGuild(int(GUILD))
    guild.channels.append(FakeDiscordChannel(int(CHANNEL), "general", guild, 0))
    guild.add_member(FakeDiscordMember(int(ALICE))).nick = "Alice"
    guild.add_member(FakeDiscordMember(int(BOT))).bot = True
    for name, value in overrides.items():
        setattr(guild, name, value)
    return guild


async def _connected(client: FakeDiscordClient) -> DiscordListener:
    """The real listener over the client; the client's `start` fires `on_ready`."""
    listener = DiscordListener(client, "tok")

    async def on_message(_message):
        pass

    await listener.listen(on_message)
    return listener


async def _held(client, listener, room):
    return await HeldRoster(lambda: client, lambda: listener).roster(conversation_id=room)


async def test_whoever_may_not_read_a_channel_is_on_the_servers_list_and_not_in_it():
    guild = _guild()
    guild.channels[0].closed_to.add(int(BOT))
    gateway = FakeDiscordClient([guild])

    roster = await _held(gateway, await _connected(gateway), ROOM)

    assert set(roster.members) == {frozenset({ALICE}), frozenset({BOT})}
    assert roster.outside == {BOT}


@pytest.mark.parametrize("fault", ["private thread", "of another server", "its channel not held"])
async def test_a_channel_whose_readers_cannot_be_told_has_no_list(fault):
    guild = _guild()
    [channel] = guild.channels
    gateway = FakeDiscordClient([guild])
    if fault == "private thread":
        channel.type.value = 12
    elif fault == "of another server":
        channel.guild = FakeDiscordGuild(int(GUILD) + 1)
    else:
        def unheld(_member):
            raise discord.ClientException("Parent channel not found")

        channel.permissions_for = unheld

    listener = await _connected(gateway)
    assert channel_readers(gateway, listener, ROOM) is None
    assert (await _held(gateway, listener, ROOM)).available is False


async def test_a_role_is_waited_for_until_it_is_there_or_was_deleted():
    """Its members keep a deleted role in what the client holds, for as long as it runs."""
    guild = _guild()
    guild.channels[0].closed_to.add(int(BOT))
    guild.get_member(int(BOT))._roles = (77,)
    gateway = FakeDiscordClient([guild])
    listener = await _connected(gateway)
    assert (await _held(gateway, listener, ROOM)).available is False

    await gateway._handlers["on_guild_role_delete"](SimpleNamespace(id=77))

    assert (await _held(gateway, listener, ROOM)).outside == {BOT}


async def test_a_loaded_guild_answers_its_members_from_the_held_list():
    gateway = FakeDiscordClient([_guild()])

    roster = await _held(gateway, await _connected(gateway), ROOM)

    assert roster.available is True and roster.outside == frozenset()
    assert set(roster.members) == {frozenset({ALICE}), frozenset({BOT})}


async def test_held_member_rows_keep_the_fields_discovery_and_mentions_read():
    gateway = FakeDiscordClient([_guild()])

    rows = held_member_rows(gateway, await _connected(gateway), GUILD)

    assert rows == [
        {"nick": "Alice", "user": {"id": ALICE, "username": f"m{ALICE}", "global_name": None,
                                   "bot": False, "system": False}},
        {"nick": None, "user": {"id": BOT, "username": f"m{BOT}", "global_name": None,
                                "bot": True, "system": False}},
    ]

    async def fetch(_guild_id: str) -> ObservedRows:
        return ObservedRows(rows=tuple(rows or ()), observed_ms=1)

    snapshot = await DiscordDiscovery(fetch=fetch).members(collection=GUILD)
    assert snapshot.available is True
    assert {(m.identifiers, m.classification) for m in snapshot.members} == {
        (frozenset({Identifier("discord", "user_id", ALICE)}), "person"),
        (frozenset({Identifier("discord", "user_id", BOT)}), "bot"),
    }


@pytest.mark.parametrize(
    "guild",
    [
        pytest.param(_guild(chunked=False), id="not-chunked"),
        pytest.param(_guild(unavailable=True), id="guild-unavailable"),
        pytest.param(_guild(_members={}), id="empty-member-list"),
    ],
)
async def test_a_held_list_that_is_not_the_whole_guild_is_unavailable(guild):
    gateway = FakeDiscordClient([guild])
    listener = await _connected(gateway)

    assert (await _held(gateway, listener, ROOM)).available is False
    assert held_member_rows(gateway, listener, GUILD) is None


async def test_a_disconnected_gateway_is_unavailable_until_it_resumes():
    gateway = FakeDiscordClient([_guild()])
    listener = await _connected(gateway)

    await gateway._handlers["on_disconnect"]()
    assert (await _held(gateway, listener, ROOM)).available is False

    await gateway._handlers["on_resumed"]()
    assert (await _held(gateway, listener, ROOM)).available is True


async def test_a_guild_outage_is_stale_until_the_next_full_ready():
    """A resume does not reload members, so only `on_ready` clears the mark."""
    gateway = FakeDiscordClient([_guild()])
    listener = await _connected(gateway)

    await gateway._handlers["on_guild_unavailable"](_guild())
    await gateway._handlers["on_resumed"]()
    assert (await _held(gateway, listener, ROOM)).available is False
    assert held_member_rows(gateway, listener, GUILD) is None

    await gateway._handlers["on_ready"]()
    assert (await _held(gateway, listener, ROOM)).available is True


@pytest.mark.parametrize(
    "conversation_id",
    [pytest.param(GUILD, id="no-channel-half"),
     pytest.param(f"100000000000000999/{CHANNEL}", id="guild-not-held"),
     pytest.param(f"{GUILD}/100000000000000998", id="channel-not-held")],
)
async def test_a_room_the_held_list_cannot_name_is_unavailable(conversation_id):
    gateway = FakeDiscordClient([_guild()])

    assert (await _held(gateway, await _connected(gateway), conversation_id)).available is False


async def test_no_client_or_listener_is_unavailable():
    assert (await _held(None, None, ROOM)).available is False
    assert held_member_rows(FakeDiscordClient([_guild()]), None, GUILD) is None
