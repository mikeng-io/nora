"""Rooms of one unit whose channels share a name: every one is heard, under a label of its own.

Ids and names are generated.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nora.agent.security import scan_identifiers
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key
from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms
from nora.persons import Persons
from nora.platform.discord.bridge_control import BridgeChannelDirectory
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy, load_policy
from nora.testing import FakeRecordStore
from tests.fakes import FakeDiscordChannel
from tests.test_relay import _relay, _send
from tests.unit import test_bridge_projection as projection
from tests.unit.test_discord_private_threads import GUILD as BRIDGE_GUILD
from tests.unit.test_discord_private_threads import PUBLIC, ROOM, _world
from tests.unit.test_room_list_and_read import _call, _tools

GUILD, OTHER_GUILD = "100000000000000042", "100000000000000043"
A, B, C = "100000000000000101", "100000000000000102", "100000000000000103"


def _server(guild: str = GUILD, *, unit: str = "friends", extra: str = "") -> str:
    return (f'[[conversations]]\nplatform = "discord"\nguild = "{guild}"\n'
            f'label = "Zone {guild[-2:]}"\nunit = "{unit}"\npersons = ["miles_novak"]\n{extra}')


def _declared(label: str, room: str = "signal-room", platform: str = "signal") -> str:
    return (f'[[conversations]]\nplatform = "{platform}"\nid = "{room}"\nlabel = "{label}"\n'
            'unit = "friends"\npersons = ["miles_novak"]\n')


def _policy(tmp_path: Path, body: str, channels: dict, categories: dict | None = None,
            **kw) -> Policy:
    path = tmp_path / "policy.toml"
    path.write_text(body)
    return load_policy(
        path, channels=StaticChannelDirectory(channels, categories=categories), **kw)


def _labels(policy: Policy) -> dict[str, str]:
    return {room.primary_id: room.label for room in policy.rooms() if room.discovered}


def _ref(channel: str) -> str:
    return room_handle(room_key("discord", f"{GUILD}/{channel}"))


def test_channels_of_one_name_are_all_heard_and_told_apart(tmp_path):
    policy = _policy(
        tmp_path, _server(), {GUILD: {A: "nora", B: "Nora", C: "lounge"}},
        {GUILD: {A: "Games", B: "Work", C: "Games"}})

    assert _labels(policy) == {
        f"{GUILD}/{A}": "nora (Games)", f"{GUILD}/{B}": "Nora (Work)", f"{GUILD}/{C}": "lounge"}
    for channel in (A, B):
        assert policy.is_allowed(platform="discord", conversation_id=f"{GUILD}/{channel}",
                                 person_id="miles_novak")


@pytest.mark.parametrize(("categories", "labels"), [
    (None, ["nora (0101)", "nora (0102)"]),
    ({GUILD: {}}, ["nora (0101)", "nora (0102)"]),
    ({GUILD: {A: "Games", B: "games"}}, ["nora (0101)", "nora (0102)"]),
    ({GUILD: {A: "Games"}}, ["nora (Games)", "nora (0102)"]),
], ids=["unknown", "none", "shared", "one"])
def test_the_end_of_the_id_tells_apart_what_no_category_does(tmp_path, categories, labels):
    policy = _policy(tmp_path, _server(), {GUILD: {A: "nora", B: "nora"}}, categories)

    assert list(_labels(policy).values()) == labels
    assert not any(scan_identifiers(label) for label in labels)


def test_an_ending_two_ids_share_grows_until_it_differs(tmp_path):
    twin = "100000000000090101"
    policy = _policy(tmp_path, _server(), {GUILD: {A: "nora", twin: "nora"}})

    assert list(_labels(policy).values()) == ["nora (00101)", "nora (90101)"]


@pytest.mark.parametrize(("taken", "label"), [
    ("nora (Games)", "nora (0101)"), ("nora (0101)", "nora (00101)"),
])
def test_a_label_the_policy_already_uses_is_not_given_again(tmp_path, taken, label):
    categories = {GUILD: {A: "Games"}} if "Games" in taken else None
    policy = _policy(
        tmp_path, _server() + _declared("nora") + _declared(taken, "signal-other"),
        {GUILD: {A: "nora"}}, categories)

    assert _labels(policy) == {f"{GUILD}/{A}": label}


def test_only_the_discovered_room_gives_way_to_a_declared_one(tmp_path):
    policy = _policy(tmp_path, _server() + _declared("Nora"), {GUILD: {A: "nora"}},
                     {GUILD: {A: "Games"}})

    assert policy.conversation("signal", "signal-room").label == "Nora"
    assert _labels(policy) == {f"{GUILD}/{A}": "nora (Games)"}


def test_a_channel_named_like_a_network_is_heard_and_leaves_the_network_its_name(tmp_path):
    policy = _policy(tmp_path, _server(), {GUILD: {A: "signal", B: "lounge"}})

    assert _labels(policy) == {f"{GUILD}/{A}": "signal (0101)", f"{GUILD}/{B}": "lounge"}


@pytest.mark.parametrize(("unit", "labels"), [
    ("friends", ["nora (Games)", "nora (0102)"]), ("elsewhere", ["nora", "nora"]),
])
def test_two_servers_clash_only_inside_one_unit(tmp_path, unit, labels):
    policy = _policy(
        tmp_path, _server() + _server(OTHER_GUILD, unit=unit),
        {GUILD: {A: "nora"}, OTHER_GUILD: {B: "nora"}}, {GUILD: {A: "Games"}, OTHER_GUILD: {}})

    assert list(_labels(policy).values()) == labels


def test_the_plain_name_returns_when_the_clash_ends_and_the_room_stays_the_same(tmp_path):
    channels = {GUILD: {A: "nora", B: "nora"}}
    policy = _policy(tmp_path, _server(), channels)
    before = policy.registry.room_resource("discord", f"{GUILD}/{A}")

    del channels[GUILD][B]

    assert _labels(policy) == {f"{GUILD}/{A}": "nora"}
    assert policy.registry.room_resource("discord", f"{GUILD}/{A}") == before is not None


def test_a_listing_without_categories_keeps_the_ones_known(tmp_path):
    """A bridge that does not tell them, or an outage, changes no label."""
    channels, categories = {GUILD: {A: "nora", B: "nora"}}, {GUILD: {A: "Games", B: "Work"}}
    policy = _policy(tmp_path, _server(), channels, categories, discovery=DiscoveredRooms())
    known = _labels(policy)

    categories.clear()
    channels[GUILD][C] = "lounge"
    assert _labels(policy) == {**known, f"{GUILD}/{C}": "lounge"}
    channels.clear()
    assert _labels(policy) == {**known, f"{GUILD}/{C}": "lounge"}
    assert set(known.values()) == {"nora (Games)", "nora (Work)"}


def test_settings_that_name_a_channel_match_its_own_name(tmp_path):
    channels = {GUILD: {A: "nora", B: "nora", C: "lounge"}}
    ignoring = _policy(tmp_path, _server(extra='ignore = ["Nora"]\n'), channels)
    assert _labels(ignoring) == {f"{GUILD}/{C}": "lounge"}

    ambient = _policy(tmp_path, _server(extra='ambient = ["nora"]\n'), channels)
    assert {room.primary_id for room in ambient.rooms() if room.ambient} == {
        f"{GUILD}/{A}", f"{GUILD}/{B}"}


@pytest.fixture
def clash(tmp_path) -> Policy:
    """Two channels of one name beside the Signal room the asker writes from."""
    return _policy(tmp_path, _declared("Home") + _server(), {GUILD: {A: "nora", B: "nora"}},
                   {GUILD: {A: "Games", B: "Work"}})


async def _pass_on(policy: Policy, room: str) -> tuple[dict, list]:
    relay, fire, _ = _relay(policy)
    out = await _send(relay, room=room, from_platform="signal",
                      from_conversation_id="signal-room")
    return out, fire.spoken


async def test_words_for_a_shared_name_go_nowhere_and_the_answer_names_the_rooms(clash):
    out, spoken = await _pass_on(clash, "Nora")
    assert (out["status"], out["rooms"], spoken) == ("ambiguous", [_ref(A), _ref(B)], [])

    out, spoken = await _pass_on(clash, "nora (work)")
    assert (out["status"], [room for _, room, _ in spoken]) == ("ok", [f"{GUILD}/{B}"])


async def test_a_declared_room_does_not_take_the_name_it_shares_with_a_channel(tmp_path):
    policy = _policy(tmp_path, _declared("Home") + _declared("nora", "signal-other")
                     + _server(), {GUILD: {A: "nora"}})

    out, spoken = await _pass_on(policy, "nora")

    other = room_handle(room_key("signal", "signal-other"))
    assert (out["status"], set(out["rooms"]), spoken) == ("ambiguous", {other, _ref(A)}, [])


async def test_a_networks_word_is_not_taken_by_a_channel_named_like_it(tmp_path):
    policy = _policy(tmp_path, _declared("Home") + _declared("Crew", "wa-room", "whatsapp")
                     + _server(), {GUILD: {A: "whatsapp"}})

    out, spoken = await _pass_on(policy, "WhatsApp")

    crew = room_handle(room_key("whatsapp", "wa-room"))
    assert (out["status"], set(out["rooms"]), spoken) == ("ambiguous", {crew, _ref(A)}, [])


async def test_a_shared_name_is_not_read_and_the_answer_names_the_rooms(clash):
    read = _tools(clash, Persons(by_person={}, index={}), FakeRecordStore(),
                  conversation_id="signal-room")["transcript_read"]

    asked = await _call(read, room="nora")
    assert (asked["status"], asked["rooms"]) == ("ambiguous", [_ref(A), _ref(B)])
    assert asked["note"] and "messages" not in asked

    assert (await _call(read, room="nora (Games)"))["room"] == _ref(A)


async def test_the_bridges_list_admits_the_rooms_nora_does(example_config_path: Path):
    home = example_config_path.parent
    projection._sources(home, policy=projection._POLICY_GUILD)
    projection._enable_discord(example_config_path)
    named = {projection.GUILD_ID: {
        projection.GUILD_CHAN_A: "nora", projection.GUILD_CHAN_B: "nora"}}
    runner, base = await projection._bridge_server({"channels": named})
    publisher = projection._publisher(
        home, platform="discord", reads_url=f"{base}/v1/reads", self_url=f"{base}/v1/self")
    try:
        await publisher.tick()
        listed = json.loads(publisher.target.read_text())["rooms"]
    finally:
        await publisher.close()
        await runner.cleanup()

    policy = load_policy(home / "policy.toml", channels=StaticChannelDirectory(
        named, categories={projection.GUILD_ID: {projection.GUILD_CHAN_A: "Games"}}))
    assert listed == sorted(_labels(policy)) and len(listed) == 2


async def test_the_bridge_tells_which_category_a_room_channel_stands_in(tmp_path, aiohttp_client):
    bridge, _, thread = _world(tmp_path, PUBLIC)
    category = FakeDiscordChannel(900, "Games", thread.guild, 4)
    next(ch for ch in thread.guild.channels if ch.id == int(ROOM)).category = category
    client = await aiohttp_client(bridge.routes())

    response = await client.post(
        "/v1/reads", json={"op": "channels", "params": {"guild_id": BRIDGE_GUILD}},
        headers={"Authorization": "Bearer t"})

    assert (await response.json())["value"]["categories"] == {ROOM: "Games"}


@pytest.mark.parametrize(("told", "known"), [
    ({"categories": {A: "Games"}}, {A: "Games"}), ({"categories": {}}, {}),
    ({"categories": None}, None), ({}, None),
])
async def test_categories_a_bridge_does_not_tell_are_unknown_not_none(told, known):
    class _Control:
        async def read(self, _op, _params):
            return {"available": True, "value": {"channels": {A: "nora"}, "threads": {}, **told}}

    directory = BridgeChannelDirectory(control=_Control(), guild_ids=[GUILD])
    assert directory.guild_categories(guild_id=GUILD) is None
    await directory.refresh()

    assert directory.guild_channels(guild_id=GUILD) == {A: "nora"}
    assert directory.guild_categories(guild_id=GUILD) == known


def test_a_channel_that_goes_keeps_the_category_it_stood_in():
    rooms = DiscoveredRooms()
    rooms.apply_listing(GUILD, {A: "nora"}, {A: "Games"})
    rooms.apply_listing(GUILD, {}, {})

    assert rooms.observed(GUILD) == (
        ChannelObservation(GUILD, A, "nora", retired=True, category="Games"),)
