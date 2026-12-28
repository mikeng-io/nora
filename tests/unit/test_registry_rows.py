"""The registry's rows say what the file says, and what they cannot say is refused."""

import re
from dataclasses import fields, replace
from pathlib import Path

import pytest

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    Question,
    ResourceKind,
    evaluate,
)
from nora.domain.admitted_senders import AdmittedSenders
from nora.domain.registry_rows import (
    AddressRow,
    NamedResource,
    PermitRow,
    RegistryRefusedError,
    RegistryRows,
    RoomRow,
    SpaceRow,
    UnitRow,
)
from nora.domain.resource_registry import Conversation
from nora.people.app.registry_change import refusals
from nora.people.app.registry_compare import SETTINGS
from nora.people.app.registry_from_file import rows_from_policy
from nora.people.app.registry_policy import policy_from_rows
from nora.platform.bridge.projection import _semantic
from tests.unit.registry_shape import (
    BENCH,
    BOTS,
    CLUB,
    DESK,
    LAB,
    MUSIC,
    OBSERVED,
    PEOPLE,
    POLICY,
    VOICE,
    built,
    compared,
    directory,
    file_policy,
)

DESK_KEY = f"discord/{CLUB}/{DESK}"
CLUB_KEY = f"discord/{CLUB}"
TOPIC = "100000000000001003"


@pytest.fixture
def file(tmp_path):
    return file_policy(tmp_path)


@pytest.fixture
def rows(file):
    return rows_from_policy(file, OBSERVED)


#: What a `Conversation` holds only for the registry to answer from: a room of the file names its
#: server's music channel, and a server's choices are names in the file and ids in the rows.
FOR_THE_REGISTRY = {
    "music_channel": None, "ignore": frozenset(), "ambient_channels": frozenset(),
    "ignored_ids": frozenset(), "ambient_ids": frozenset(),
}


def answered(room):
    return replace(room, **FOR_THE_REGISTRY)


def test_the_comparison_looks_at_every_field_that_anybody_reads():
    known = {field.name for field in fields(Conversation)}
    assert known - set(SETTINGS) == set(FOR_THE_REGISTRY)
    nora = Path(__file__).resolve().parents[2] / "nora"
    own = {"policy.py", "domain/resource_registry.py", "people/app/registry_from_file.py",
           "app/registry_cli.py"}
    reads = re.compile(rf"\b\w+\.({'|'.join(FOR_THE_REGISTRY)})\b(?!\()")
    assert [
        (path.relative_to(nora).as_posix(), found.group())
        for path in nora.rglob("*.py") if path.relative_to(nora).as_posix() not in own
        for found in reads.finditer(path.read_text())] == []


@pytest.mark.parametrize("platform", ["signal", "discord", "telegram", "whatsapp"])
def test_a_bridge_is_told_the_same_from_the_rows(file, rows, example_config, platform):
    def told(policy):
        senders = AdmittedSenders(
            rooms={room.primary_id: tuple(sorted(room.persons or ("*",)))
                   for room in policy.rooms()}, direct=("ada",))
        return _semantic(
            cfg=example_config, policy=policy, senders=senders, platform=platform,
            account_key="own", self_aliases=frozenset(), ack_emoji="")

    assert told(built(rows, file)) == told(file)
    assert told(file)["music_channels"] == ({CLUB: MUSIC} if platform == "discord" else {})
    assert told(file)["rooms"]


def edited(rows, table, key, **changes):
    """The rows with one of a table's changed."""
    def named(row):
        return getattr(row, "native_id", None) if table == "addresses" else row.key
    held = getattr(rows, table)
    [found] = [row for row in held if named(row) == key]
    return replace(rows, **{table: held - {found} | {replace(found, **changes)}})


def test_the_policy_built_from_the_rows_answers_as_the_file(file, rows):
    policy = built(rows, file)

    def rooms(source):
        return {(room.platform, room.primary_id or room.guild): answered(room)
                for room in (*source.rooms(), *source.conversations)}

    assert len(rooms(file)) == 2 + 10 + 29
    assert rooms(policy) == rooms(file)
    assert set(policy.registry.registered()) == set(file.registry.registered())
    assert policy.statements == file.statements
    assert policy.registry.direct_tools == {"weather", "maps"}
    assert policy.unit_workspaces() == file.unit_workspaces()
    assert policy.registry.primary_unit() == file.registry.primary_unit()
    assert policy.home_rooms() == file.home_rooms() and len(policy.home_rooms()) == 2
    assert policy.registry.spaces() == file.registry.spaces()
    for unit in ("friends", "club", "lab-9"):
        assert policy.unit_name(unit) == file.unit_name(unit)
        assert policy.registry.location_flags(unit) == file.registry.location_flags(unit)
    for guild in (CLUB, LAB):
        assert policy.music_channel_for("discord", guild) == file.music_channel_for(
            "discord", guild)
        ours, theirs = (one.voice_room("discord", guild) for one in (policy, file))
        assert (ours and ours.primary_id) == (theirs and theirs.primary_id)
    for row in OBSERVED:
        where = "discord", f"{row.guild_id}/{row.channel_id}"
        assert policy.registry.room_resource(*where) == file.registry.room_resource(*where)
    assert policy.registry.room_resource("telegram", "-4000001") == (
        file.registry.room_resource("telegram", "-1001000000001"))
    for held in file.registry.registered():
        for sender in (None, *map(Identity, PEOPLE)):
            for action in Action:
                asked = Question(sender, False, action, held.address)
                assert evaluate(asked, policy.statements, policy.registry) is evaluate(
                    asked, file.statements, file.registry)


def test_the_comparison_of_a_file_with_its_own_rows_finds_nothing(file, rows):
    assert compared(file, rows) == []


@pytest.mark.parametrize(("table", "key", "changes", "answer"), [
    ("rooms", DESK_KEY, {"label": "Info"}, f"group_room {DESK_KEY} label: differs"),
    ("rooms", DESK_KEY, {"location": True}, f"group_room {DESK_KEY} location: differs"),
    ("rooms", DESK_KEY, {"proactive": False}, f"group_room {DESK_KEY} proactive: differs"),
    ("rooms", DESK_KEY, {"note": "Ask here"}, f"group_room {DESK_KEY} description: differs"),
    ("rooms", DESK_KEY, {"state": "retired"}, None),
    ("rooms", DESK_KEY, {"state": "waiting"},
     f"id discord {CLUB}/{DESK} room: differs"),
    ("rooms", f"{CLUB_KEY}/{VOICE}", {"is_voice": False},
     f"server discord {CLUB} voice: differs"),
    ("rooms", f"{CLUB_KEY}/{TOPIC}", {"ambient": None},
     f"group_room {CLUB_KEY}/{TOPIC} ambient: differs"),
    ("rooms", "telegram/-1001000000002", {"is_home": False}, "unit club home: differs"),
    ("rooms", "telegram/-1001000000002", {"unit_key": "friends"},
     "group_room telegram/-1001000000002 parent: differs"),
    ("spaces", CLUB_KEY, {"location": False}, f"space {CLUB_KEY} location: differs"),
    ("spaces", CLUB_KEY, {"takes_new_channels": False},
     f"space {CLUB_KEY} parent: only in the file"),
    ("units", "club", {"name": "Klub"}, "unit club name: differs"),
    ("units", "friends", {"is_primary": False}, "primary unit: differs"),
    ("addresses", f"{CLUB}/{BOTS}", {"use": "music"}, f"id discord {CLUB}/{BOTS} room: differs"),
])
def test_the_comparison_finds_what_is_planted(file, rows, table, key, changes, answer):
    if changes.get("use") == "music":  # the old one goes, or a server had two
        rows = replace(rows, addresses=frozenset(
            row for row in rows.addresses if row.use != "music"))
        answer = f"server discord {CLUB} music: differs"
    found = compared(file, edited(rows, table, key, **changes))

    assert any(line.endswith("differs") and key.rpartition("/")[2] in line for line in found)
    assert answer is None or answer in found


def test_the_comparison_finds_what_is_missing_and_names_nothing(file, rows):
    missing = replace(
        rows,
        addresses=frozenset(row for row in rows.addresses
                            if row.native_id not in ("-4000001", f"{CLUB}/{BOTS}")),
        permits=frozenset(one for one in rows.permits if one.resource_kind != "room"),
        rooms=frozenset(room for room in rows.rooms if room.key != f"{CLUB_KEY}/{TOPIC}"),
    )
    found = compared(file, missing)

    assert "platform_address telegram -4000001: only in the file" in found
    assert "id telegram -4000001 room: differs" in found
    # A channel no longer kept out would become a room.
    assert f"group_room {CLUB_KEY}/{BOTS} parent: only in the rows" in found
    assert f"group_room {DESK_KEY} tools: differs" in found  # its server's would reach it
    assert f"room {CLUB_KEY}/{TOPIC}: only in the file" in found
    words = " ".join(found)
    assert not any(name in words for name in ("Help desk", "bots", "The Friends", "Ada", "ada"))


@pytest.mark.parametrize(("change", "reason"), [
    (("[units.club]\nworkspace = \"home\"", "[units.club]\nworkspace = \"away\""),
     "2 workspaces"),
    (('ignore = ["Bots", "log"]', 'ignore = ["Bots", "nowhere"]'),
     "1 of the channels under ignore"),
    (('"Topic 3", "old plans"', '"Topic 3", "nowhere"'), "1 of the channels under ambient"),
    (("Who cooks tonight", "x" * 201), "201 characters"),
    (('label = "Lab server"', 'label = "Lab server"\ndescription = "Ours"'),
     "a server's description"),
    (("lab-9", "lab 9"), "its key may hold only"),
    (('platform = "instagram"', 'platform = "matrix"'), "no chat platform"),
])
def test_the_import_refuses_what_the_rows_cannot_hold(tmp_path, change, reason):
    old, new = change
    assert old in POLICY
    text = POLICY.replace(old, new)
    text = text.replace("[units.lab 9]", '[units."lab 9"]')
    with pytest.raises(RegistryRefusedError) as refused:
        held = rows_from_policy(file_policy(tmp_path, text), OBSERVED)
        if reasons := refusals(held):
            raise RegistryRefusedError(*reasons)
    assert reason in str(refused.value)


def test_a_server_that_was_never_listed_refuses_the_import(tmp_path):
    text = POLICY.replace(LAB, "100000000000000300")
    with pytest.raises(RegistryRefusedError, match="100000000000000300: its channels were never"):
        rows_from_policy(file_policy(tmp_path, text), OBSERVED)


def _without_server(text, guild):
    parts = text.split("[[conversations]]")
    return "[[conversations]]".join(part for part in parts if f'guild = "{guild}"' not in part)


def test_a_server_the_file_does_not_name_takes_no_new_channel(tmp_path):
    file = file_policy(tmp_path, _without_server(POLICY, CLUB))
    rows = rows_from_policy(file, OBSERVED)

    [club] = [space for space in rows.spaces if space.key == CLUB_KEY]
    assert (club.takes_new_channels, club.label, club.unit_key) == (False, None, "club")
    assert not refusals(rows) and compared(file, rows) == []
    policy = built(rows, file)
    assert policy.voice_room("discord", CLUB) is not None
    assert policy.conversation("discord", f"{CLUB}/{TOPIC}") is None


def test_a_servers_rooms_in_two_units_refuse_the_import(tmp_path):
    text = _without_server(POLICY, CLUB)
    before, desk = text.split('label = "Help desk"')
    text = before + 'label = "Help desk"' + desk.replace('unit = "club"', 'unit = "friends"', 1)
    with pytest.raises(RegistryRefusedError, match="its rooms are in 2 units"):
        rows_from_policy(file_policy(tmp_path, text), OBSERVED)


def test_a_room_that_waits_is_not_registered_even_where_its_server_reports_it(file, rows):
    key = f"{CLUB_KEY}/{TOPIC}"
    where = "discord", f"{CLUB}/{TOPIC}"
    assert built(rows, file).conversation(*where) is not None

    policy = built(edited(rows, "rooms", key, state="waiting"), file)
    assert policy.conversation(*where) is None
    assert not policy.is_allowed(platform=where[0], conversation_id=where[1], person_id="ada")
    assert all(held.address.key != key for held in policy.registry.registered())


def test_a_server_that_waits_is_not_registered_and_neither_is_a_room_of_it(file, rows):
    policy = built(edited(rows, "spaces", CLUB_KEY, state="waiting"), file)

    assert policy.registry.space_unit("discord", CLUB) is None
    assert not [room for room in policy.rooms() if room.primary_id.startswith(CLUB)]
    assert policy.voice_room("discord", CLUB) is None
    assert policy.conversation("discord", f"{LAB}/{BENCH}") is not None


def test_an_excluded_channel_stays_out_when_it_is_renamed(file, rows):
    renamed = {guild: dict(directory().guild_channels(guild_id=guild)) for guild in (CLUB, LAB)}
    renamed[CLUB][BOTS] = "robots"
    policy = policy_from_rows(rows, file.statements, channels=type(directory())(renamed))

    assert policy.conversation("discord", f"{CLUB}/{BOTS}") is None
    assert policy.conversation("discord", f"{CLUB}/{TOPIC}") is not None


def test_a_removed_room_does_not_come_back_with_what_its_server_has(file, rows):
    desk, topic = ("discord", f"{CLUB}/{DESK}"), ("discord", f"{CLUB}/{TOPIC}")
    assert built(rows, file).conversation(*desk) is not None

    policy = built(edited(rows, "rooms", DESK_KEY, state="retired"), file)
    assert policy.conversation(*desk) is None
    assert not policy.is_allowed(platform="discord", conversation_id=desk[1], person_id="ada")
    # A channel nobody set anything on goes and comes with its server's listing.
    policy = built(edited(rows, "rooms", f"{CLUB_KEY}/{TOPIC}", state="retired"), file)
    assert policy.conversation(*topic) is not None


def test_the_file_goes_on_choosing_channels_by_name_alone(tmp_path):
    file = file_policy(tmp_path, POLICY.replace('"Topic 3"', f'"{TOPIC}"').replace(
        '"log"]', f'"log", "{DESK}", "100000000000001004"]'))

    assert not file.conversation("discord", f"{CLUB}/{TOPIC}").ambient
    assert file.conversation("discord", f"{CLUB}/100000000000001004") is not None


def test_no_rows_admit_nobody(file):
    policy = policy_from_rows(RegistryRows(), file.statements)
    assert policy.rooms() == () and policy.registry.primary_unit() is None
    assert not policy.may_direct("ada", suspended=False)


UNIT = UnitRow("u")
SERVER = SpaceRow("discord/1", "u", "discord", "1", label="Server", takes_new_channels=True)
CHANNEL = RoomRow("discord/1/2", "u", "discord", "discord/1", label="Talk")
CHANNEL_ID = AddressRow("discord", "1/2", "room", room_key="discord/1/2", is_main=True)
SMALL = RegistryRows(
    "home", frozenset({UNIT}), frozenset({SERVER}), frozenset({CHANNEL}), frozenset({CHANNEL_ID}))


@pytest.mark.parametrize(("rows", "reason"), [
    (replace(SMALL, instance=None), "no instance"),
    (replace(SMALL, rooms=frozenset({replace(CHANNEL, label=" server ")})),
     "room discord/1/2 and space discord/1: one name in unit u"),
    (replace(SMALL, rooms=frozenset({replace(CHANNEL, label="signal")})),
     "room discord/1/2: it is called as a network is"),
    (replace(SMALL, rooms=frozenset({replace(CHANNEL, unit_key="v")}),
             units=frozenset({UNIT, UnitRow("v")})), "its server is in another unit"),
    (replace(SMALL, units=frozenset({replace(UNIT, state="removed")})),
     "space discord/1: it lies in a unit that is gone"),
    (replace(SMALL, addresses=frozenset()), "one main id and has 0"),
    (replace(SMALL, addresses=frozenset({replace(CHANNEL_ID, native_id="1/3")})),
     "its key is not of its main id"),
    (replace(SMALL, addresses=SMALL.addresses | {
        AddressRow("discord", "9/3", "room", room_key="discord/1/2")}), "not the one its id lies"),
    (replace(SMALL, addresses=SMALL.addresses | {
        AddressRow("discord", "9/3", "excluded", space_key="discord/1")}), "not a channel of its"),
    (replace(SMALL, addresses=SMALL.addresses | {
        AddressRow("discord", "1/", "excluded", space_key="discord/1")}), "not a channel of its"),
    (replace(SMALL, addresses=SMALL.addresses | {
        AddressRow("discord", "1/ 3", "music", space_key="discord/1")}), "not a channel of its"),
    (RegistryRows("home", frozenset({UNIT}), frozenset({SERVER}), frozenset({
        RoomRow("discord/1/", "u", "discord", label="Talk", location=False, ambient=False)}),
        frozenset({AddressRow("discord", "1/", "room", room_key="discord/1/", is_main=True)})),
     "not the one its id lies"),
    (replace(SMALL, spaces=frozenset({replace(SERVER, native_id="7")})), "key is not of its id"),
])
def test_a_change_is_refused_for_what_no_constraint_sees(rows, reason):
    assert refusals(SMALL) == []
    found = refusals(rows)
    assert any(reason in line for line in found)
    assert not any(name in line for line in found for name in ("Server", "Talk"))


def test_two_channels_of_one_name_need_a_label_once_something_is_set_on_them():
    twin = RoomRow("discord/1/3", "u", "discord", "discord/1")
    first = replace(twin, key="discord/1/2")
    ids = frozenset({
        replace(CHANNEL_ID, name="Plans"),
        AddressRow("discord", "1/3", "room", room_key="discord/1/3", is_main=True, name=" plans")})

    def of(*rooms):
        return refusals(replace(SMALL, rooms=frozenset(rooms), addresses=ids))

    # Untouched ones are told apart by the registry, and so is one beside a room that is set.
    assert of(first, twin) == [] and of(replace(first, location=True), twin) == []
    assert of(replace(first, location=True), replace(twin, proactive=True)) == [
        "room discord/1/2 and room discord/1/3: one name in unit u"]
    assert of(replace(first, location=True), replace(twin, proactive=True, label="Old")) == []


def test_a_name_refuses_only_the_change_that_brings_it_twice():
    def called(name):
        return replace(CHANNEL_ID, native_id="1/3", room_key="discord/1/3", name=name)

    desk = RoomRow("discord/1/3", "u", "discord", "discord/1", location=True)
    before = replace(
        SMALL, rooms=SMALL.rooms | {desk}, addresses=SMALL.addresses | {called("Desk")})
    # The platform calls it otherwise now, as the room beside it is called.
    renamed = replace(before, addresses=SMALL.addresses | {called("talk")})
    double = "room discord/1/2 and room discord/1/3: one name in unit u"
    assert refusals(before) == [] and refusals(renamed, standing=before) == [double]

    other = replace(renamed, units=frozenset({replace(UNIT, name="Us")}))
    assert refusals(other, standing=renamed) == []
    third = replace(
        other, rooms=other.rooms | {RoomRow(
            "signal/a", "u", "signal", label="TALK", location=False, ambient=False)},
        addresses=other.addresses | {AddressRow(
            "signal", "a", "room", room_key="signal/a", is_main=True)})
    assert refusals(third, standing=renamed) == [
        "room discord/1/2 and room signal/a: one name in unit u",
        "room discord/1/3 and room signal/a: one name in unit u"]


@pytest.mark.parametrize("name", ["talk", "signal", None])
def test_a_room_that_waits_holds_no_name(name):
    waiting = RoomRow("discord/1/3", "u", "discord", "discord/1", location=True, state="waiting")
    rows = replace(
        SMALL, rooms=SMALL.rooms | {waiting}, addresses=SMALL.addresses | {replace(
            CHANNEL_ID, native_id="1/3", room_key="discord/1/3", name=name)})

    assert refusals(rows) == []
    registered = replace(rows, rooms=SMALL.rooms | {replace(waiting, state="active")})
    assert len(refusals(registered, standing=rows)) == 1


def test_a_room_that_nobody_and_nothing_named_is_refused():
    assert refusals(replace(SMALL, rooms=frozenset({replace(
        CHANNEL, label=None, location=True)}))) == ["room discord/1/2: it has no name"]
    # One that its server's listing gives is named by it.
    assert refusals(replace(SMALL, rooms=frozenset({replace(CHANNEL, label=None)}))) == []


def test_no_statement_stands_on_a_server_that_takes_no_new_channels():
    closed = replace(SMALL, spaces=frozenset({replace(SERVER, takes_new_channels=False)}))
    known = [NamedResource("membership", "space", "discord/1", raw=True),
             NamedResource("statement", "room", "discord/1/2")]
    on_it = NamedResource("statement", "space", "discord/1")

    assert refusals(SMALL, [*known, on_it]) == refusals(closed, known) == []
    assert refusals(closed, [*known, on_it]) == [
        "a statement names space discord/1, which takes no new channels: "
        "it did not count so far, and would from now on"]
    # Once it is registered, what stands on it counts for its rooms.
    assert refusals(closed, [*known, on_it], standing=SMALL) == []


def test_nobody_who_is_denied_private_chat_is_listed_for_it(file, rows):
    [allowed] = [one for one in file.statements
                 if one.action is Action.DIRECT and one.subject == Identity("bo")]
    [instance] = file.registry.workspaces()
    assert "bo" in built(rows, file).dm_persons
    for where in (allowed.resource, instance):
        denied = replace(allowed, resource=where, effect=Effect.DENY)
        policy = policy_from_rows(rows, file.statements | {denied})
        assert "bo" not in policy.dm_persons and not policy.may_direct("bo", suspended=False)


def test_the_comparison_counts_private_rooms_and_names_nobody(file, rows):
    found = compared(file, edited(rows, "units", "friends", is_primary=False))

    assert "direct rooms: differs" in found
    assert not any("direct_room" in line for line in found)


def test_what_names_a_resource_keeps_it_registered():
    known = [
        NamedResource("statement", "room", "discord/1/2"), NamedResource("statement", "unit", "u"),
        NamedResource("membership", "room", "discord/1/2", raw=True),
        NamedResource("membership", "space", "discord/1", raw=True),
        NamedResource("nickname", "instance", "home", raw=True),
    ]
    assert refusals(SMALL, known) == []
    gone = [NamedResource("statement", "space", "discord/8"),
            NamedResource("nickname", "room", "signal/abc", raw=True)]
    assert refusals(SMALL, [*known, *gone]) == [
        "a nickname names room signal/abc, which is not registered",
        "a statement names space discord/8, which is not registered",
    ]
    # Those that are there already keep nobody from another change; one it would bring about does.
    assert refusals(SMALL, [*known, *gone], standing=SMALL) == []
    without = replace(SMALL, rooms=frozenset(), addresses=frozenset(
        row for row in SMALL.addresses if row.room_key is None))
    lost = ["a membership names room discord/1/2, which is not registered",
            "a statement names room discord/1/2, which is not registered"]
    assert refusals(without, [*known, *gone], standing=SMALL) == lost
    # Also of a channel that only its server's listing gave until now.
    assert refusals(without, [*known, *gone], standing=without, before=SMALL) == lost
    assert refusals(without, [*known, *gone], standing=without) == []


def test_a_rooms_own_permit_wins_over_its_servers():
    permits = frozenset({
        PermitRow("space", "discord/1", "group", "maps", True),
        PermitRow("space", "discord/1", "group", "weather", True),
        PermitRow("room", "discord/1/2", "group", "maps", False),
    })
    policy = policy_from_rows(replace(SMALL, permits=permits), ())
    [room] = policy.rooms()
    assert room.tools == {"weather"}
    assert policy.registry.room_resource("discord", "1/2").kind is ResourceKind.GROUP_ROOM
