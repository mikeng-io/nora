"""`DiscordRoster` — the guild members read the room-scoped tools resolve in.

The shared behaviour lives in `tests/contract/test_roster_source_contract.py`,
which this implementation passes alongside `SignalRoster` and the fake.
What is here is what only Discord has: four distinct REFUSAL branches, each of
which must answer `available=False` rather than an empty roster.

That distinction is the whole safety property. `Roster.available` exists
because an unreachable source and an empty room would otherwise be the same
value, and every room-scoped tool would answer «there is nobody here» when the
truth is «I could not look». Under R-5 the second is the only honest answer,
and it is the one an operator can act on.

The fake below answers like the REAL endpoint, including its wrong-call shapes
— 403 for a missing privileged intent, 404 for a guild the bot is not in, 500
for an outage — rather than one status for everything.
"""

from __future__ import annotations

import logging

import pytest
from aiohttp import web

from nora.domain.identity import Identifier
from nora.domain.managed import ObservedRows
from nora.platform.discord.discovery import DiscordDiscovery
from nora.platform.discord.listener import DiscordListener
from nora.platform.discord.roster import (
    MAX_MEMBERS_PER_PAGE,
    DiscordRoster,
    held_member_rows,
    held_roster,
)
from tests.fakes import FakeDiscordClient, FakeDiscordGuild, FakeDiscordMember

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


async def test_the_guild_half_of_the_conversation_id_is_what_is_read(api):
    """`conversation_id` is `"<guild_id>/<channel_id>"`. Discord exposes no
    per-channel membership endpoint, so the GUILD is what can be read — and
    addressing the channel id here would 404 against a guild route."""
    api.state["members"] = [{"user": {"id": "1"}}]

    roster = await _roster(api).roster(conversation_id=ROOM)

    assert roster.available is True
    assert api.state["calls"] == [GUILD], "the guild half, not the channel half"


async def test_one_frozenset_per_member_holding_the_snowflake(api):
    """One id form per account, and it is the immutable snowflake. The username
    is deliberately absent — it is not a matchable identity on any platform,
    because its owner can change it."""
    api.state["members"] = [
        {"user": {"id": "100000000000000001", "username": "someone"}},
        {"user": {"id": "100000000000000002", "username": "other"}},
    ]

    roster = await _roster(api).roster(conversation_id=ROOM)

    assert set(roster.members) == {
        frozenset({"100000000000000001"}),
        frozenset({"100000000000000002"}),
    }


async def test_a_forbidden_read_names_the_missing_intent_in_the_log(api, caplog):
    """403 — the GUILD_MEMBERS privileged intent is off for the application.

    The single most likely Discord misconfiguration, and the one where an empty
    roster would be catastrophic: every room-scoped tool would report the room
    as containing nobody, and `location_read`'s disclosure gate would be evaluating
    a room it thinks is empty.

    The RETURN VALUE is deliberately not what this test pins — 403 falls
    through to the same `available=False` a 500 gives, and asserting only that
    would pass with the whole branch deleted. What the branch buys is the
    DIAGNOSTIC, and `docs/operations/runbook.md` tells an operator to grep for exactly
    this line when every room-scoped tool has gone quiet on Discord while
    `/health` says the gateway is fine. That makes the string a contract.
    """
    api.state["status"] = 403

    with caplog.at_level(logging.ERROR, logger="nora.discord.roster"):
        roster = await _roster(api).roster(conversation_id=ROOM)

    assert roster.available is False
    assert roster.members == ()
    assert any(
        "roster read forbidden" in r.message and "GUILD_MEMBERS" in r.message
        for r in caplog.records
    ), "the 403 must name the privileged intent — the runbook greps for it"


async def test_an_http_error_is_unavailable_not_an_empty_room(api):
    api.state["status"] = 500

    roster = await _roster(api).roster(conversation_id=ROOM)

    assert roster.available is False
    assert roster.members == ()


async def test_a_server_repeating_the_same_full_page_refuses_the_whole_read(api):
    """A server ignoring the cursor cannot establish a complete roster."""
    api.state["members"] = [{"user": {"id": str(i + 1)}} for i in range(MAX_MEMBERS_PER_PAGE)]

    roster = await _roster(api).roster(conversation_id=ROOM)

    assert roster.available is False
    assert roster.members == ()


@pytest.mark.parametrize("bad", [
    "", "no-slash", "/100000000000000205", "100000000000000203/",
    f"../users/@me/{CHANNEL}", f"{GUILD}?limit=1/{CHANNEL}", f"{GUILD}%2F..%2Fx/{CHANNEL}",
    f"\u0661\u0662/{CHANNEL}", f"+{GUILD}/{CHANNEL}",
])
async def test_a_malformed_conversation_id_is_unavailable_and_never_reaches_the_network(
    api, bad,
):
    """A wiring fault, not an empty room — and it must not be attempted: a guild
    half that is not a snowflake never becomes part of a request path."""
    roster = await _roster(api).roster(conversation_id=bad)

    assert roster.available is False
    assert api.state["calls"] == []
    assert api.state["stray"] == []


async def test_an_unreachable_api_never_raises():
    """`RosterSource.roster` is documented never to raise: the caller is a tool
    inside a live turn, and an exception there has nobody to report to."""
    roster = await DiscordRoster("tok", base_url="http://127.0.0.1:1", timeout_seconds=0.2).roster(
        conversation_id=ROOM
    )

    assert roster.available is False


async def test_a_non_list_body_is_unavailable(api):
    """Discord answering an object where a list was expected is a shape change,
    not an empty guild."""
    api.state["body"] = {"message": "unexpected"}

    roster = await _roster(api).roster(conversation_id=ROOM)

    assert roster.available is False


async def test_a_member_row_with_no_usable_id_is_reported_not_silently_dropped(api, caplog):
    """Losing even one member cannot produce an available disclosure roster."""
    api.state["members"] = [
        {"user": {"id": "100000000000000001"}},
        {"user": {}},                      # no id at all
        {"user": {"id": 12345}},           # not a string
        {"not_a_user": {}},                # wrong shape entirely
    ]

    with caplog.at_level(logging.ERROR, logger="nora.discord.roster"):
        roster = await _roster(api).roster(conversation_id=ROOM)

    assert roster.available is False
    assert roster.members == ()
    assert any("malformed member rows" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# The held list: the members the live gateway connection already holds
# ---------------------------------------------------------------------------


ALICE = "100000000000000001"
BOT = "100000000000000002"


def _guild(**overrides) -> FakeDiscordGuild:
    guild = FakeDiscordGuild(int(GUILD))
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


async def test_a_loaded_guild_answers_its_members_from_the_held_list():
    gateway = FakeDiscordClient([_guild()])

    roster = held_roster(gateway, await _connected(gateway), ROOM)

    assert roster.available is True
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

    assert held_roster(gateway, listener, ROOM).available is False
    assert held_member_rows(gateway, listener, GUILD) is None


async def test_a_disconnected_gateway_is_unavailable_until_it_resumes():
    gateway = FakeDiscordClient([_guild()])
    listener = await _connected(gateway)

    await gateway._handlers["on_disconnect"]()
    assert held_roster(gateway, listener, ROOM).available is False

    await gateway._handlers["on_resumed"]()
    assert held_roster(gateway, listener, ROOM).available is True


async def test_a_guild_outage_is_stale_until_the_next_full_ready():
    """A resume does not reload members, so only `on_ready` clears the mark."""
    gateway = FakeDiscordClient([_guild()])
    listener = await _connected(gateway)

    await gateway._handlers["on_guild_unavailable"](_guild())
    await gateway._handlers["on_resumed"]()
    assert held_roster(gateway, listener, ROOM).available is False
    assert held_member_rows(gateway, listener, GUILD) is None

    await gateway._handlers["on_ready"]()
    assert held_roster(gateway, listener, ROOM).available is True


@pytest.mark.parametrize(
    "conversation_id",
    [pytest.param(GUILD, id="no-channel-half"),
     pytest.param(f"100000000000000999/{CHANNEL}", id="guild-not-held")],
)
async def test_a_room_the_held_list_cannot_name_is_unavailable(conversation_id):
    gateway = FakeDiscordClient([_guild()])

    assert held_roster(gateway, await _connected(gateway), conversation_id).available is False


def test_no_client_or_listener_is_unavailable():
    assert held_roster(None, None, ROOM).available is False
    assert held_member_rows(FakeDiscordClient([_guild()]), None, GUILD) is None
