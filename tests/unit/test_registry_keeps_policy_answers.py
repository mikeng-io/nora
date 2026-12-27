"""Characterise the installed policy's shape using synthetic rooms and people."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from nora._file_access import check_file_scope
from nora.domain.managed import Verdict, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import INSTANCE_SCOPE
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Conversation, Policy, load_policy

FIRST_GUILD = "100000000000000101"
SECOND_GUILD = "100000000000000201"
DECLARED = "100000000000000001"
DISCOVERED = "100000000000000002"
MUSIC = "100000000000000003"
PEOPLE = ("person-a", "person-b", "person-c")
#: An older file sorts its units into workspaces. They are accepted and make no level.
UNIT_WORKSPACES = {"first": "shared", "second": "shared", "third": "separate"}


def _room(platform, room_id, unit, label, *, persons=PEOPLE[:2], also_ids=(), **settings):
    return Conversation(
        platform=platform,
        ids=frozenset((room_id, *also_ids)),
        persons=frozenset(persons),
        primary_id=room_id,
        unit=unit,
        label=label,
        **settings,
    )


DECLARED_ROOMS = (
    _room("signal", "test-signal-a", "first", "Workshop", also_ids=("test-signal-old",),
          location=True, home_room=True, proactive=True, tools=frozenset({"demo"})),
    _room("whatsapp", "test-whatsapp-a", "second", "Garden", persons=PEOPLE[1:2]),
    _room("telegram", "test-telegram-a", "third", "Lab", persons=PEOPLE[2:]),
    _room("signal", "test-signal-b", "second", "Studio", persons=PEOPLE[:1]),
    _room("whatsapp", "test-whatsapp-b", "first", "Lounge"),
    _room("telegram", "test-telegram-b", "third", "Gallery"),
    _room("signal", "test-signal-c", "second", "Library"),
    _room("telegram", "test-telegram-c", "third", "Kitchen"),
    _room("discord", f"{FIRST_GUILD}/{DECLARED}", "first", "Voice desk",
          voice=True, music_channel=MUSIC),
    _room("discord", f"{SECOND_GUILD}/{DECLARED}", "third", "Help desk",
          location=True, description="Where the group asks for help"),
)
LIVE_ROOMS = (
    _room("discord", f"{FIRST_GUILD}/{DISCOVERED}", "first", "Projects",
          tools=frozenset({"demo"}), location=True, ambient=True, discovered=True),
    _room("discord", f"{SECOND_GUILD}/{DISCOVERED}", "third", "Sketches", discovered=True),
)


def _declared_entry(room: Conversation) -> str:
    fields = (
        f'platform = "{room.platform}"',
        f'id = "{room.primary_id}"',
        f'label = "{room.label}"',
        f'unit = "{room.unit}"',
        f'persons = {sorted(room.persons or ())!r}',
        f'also_ids = {sorted(room.ids - {room.primary_id})!r}',
        f'tools = {sorted(room.tools)!r}',
        f'location = {str(room.location).lower()}',
        f'home_room = {str(room.home_room).lower()}',
        f'proactive = {str(room.proactive).lower()}',
        f'voice = {str(room.voice).lower()}',
    )
    optional = (
        f'{key} = "{value}"'
        for key, value in (("description", room.description), ("music_channel", room.music_channel))
        if value is not None
    )
    return "\n".join(("[[conversations]]", *fields, *optional, ""))


def write_policy_shape(
    path: Path, *, primary: tuple[str, ...] = ("first",), dm: bool = True,
    workspaces: Mapping[str, str] = UNIT_WORKSPACES,
) -> None:
    units = ""
    for unit, workspace in workspaces.items():
        units += f'[units.{unit}]\nworkspace = "{workspace}"\n'
        if unit in primary:
            units += "primary = true\n"
    path.write_text(
        ('[dm]\npersons = ["person-c"]\n' if dm else "") + units
        + "".join(_declared_entry(room) for room in DECLARED_ROOMS)
        + f"""
[[conversations]]
platform = "discord"
guild = "{FIRST_GUILD}"
label = "First server"
unit = "first"
persons = ["person-a", "person-b"]
tools = ["demo"]
location = true
ambient = ["Projects"]
ignore = ["Now playing"]

[[conversations]]
platform = "discord"
guild = "{SECOND_GUILD}"
label = "Second server"
unit = "third"
persons = ["person-a", "person-b"]
"""
    )


def live_channels() -> dict[str, dict[str, str]]:
    return {
        FIRST_GUILD: {DECLARED: "voice", DISCOVERED: "Projects", MUSIC: "Now playing"},
        SECOND_GUILD: {DECLARED: "help", DISCOVERED: "Sketches"},
    }


async def assert_policy_answers(
    policy: Policy, *, dm: bool = True, listed: bool = True,
) -> None:
    """`listed=False`: a space's listing is down, so every registered room still answers but
    the enumeration is unavailable — an unseen channel may be missing from it."""
    expected_rooms = (*DECLARED_ROOMS, *LIVE_ROOMS)
    assert policy.rooms() == expected_rooms
    assert policy.home_rooms() == {"first": DECLARED_ROOMS[0]}
    assert policy.voice_room("discord", FIRST_GUILD) == DECLARED_ROOMS[8]
    assert policy.voice_room("discord", SECOND_GUILD) is None
    assert policy.music_channel_for("discord", FIRST_GUILD) == MUSIC
    assert policy.music_channel_for("discord", SECOND_GUILD) is None
    assert policy.units() == tuple(sorted(UNIT_WORKSPACES))
    assert policy.workspaces == {"shared", "separate"}
    assert policy.shows_self_to_unit("first") is False
    assert policy.shows_self_to_unit("second") is True
    assert policy.shows_self_to_unit("third") is False
    assert policy.shows_self_to_unit("missing") is False

    topology = FileTopologySource(policy)
    expected_topology: dict[Scope, Scope | None] = {INSTANCE_SCOPE: None}
    for unit in UNIT_WORKSPACES:
        expected_topology[Scope(ScopeKind.UNIT, unit)] = INSTANCE_SCOPE
    expected_topology[Scope(ScopeKind.SPACE, room_scope_id("discord", FIRST_GUILD))] = (
        Scope(ScopeKind.UNIT, "first")
    )
    expected_topology[Scope(ScopeKind.SPACE, room_scope_id("discord", SECOND_GUILD))] = (
        Scope(ScopeKind.UNIT, "third")
    )
    assert await topology.parent_of(Scope(ScopeKind.UNIT, "missing")) is None
    assert policy.dm_persons == ({"person-c"} if dm else set())

    for room in expected_rooms:
        for room_id in room.ids:
            assert policy.conversation(room.platform, room_id) == room
            assert policy.proactive_allowed(platform=room.platform, conversation_id=room_id) is (
                room.primary_id == "test-signal-a"
            )
            assert policy.shows_self_in(room.platform, room_id) is (
                room.location or room.unit == "second"
            )
            for person in (*PEOPLE, "missing", None):
                assert policy.is_allowed(
                    platform=room.platform, conversation_id=room_id, person_id=person,
                ) is (person in (room.persons or ()))
            expected_topology[Scope(ScopeKind.ROOM, room_scope_id(room.platform, room_id))] = (
                Scope(ScopeKind.UNIT, room.unit)
            )

    if listed:
        assert set(await topology.scopes()) == set(expected_topology)
    else:
        with pytest.raises(RuntimeError):
            await topology.scopes()
    for scope, parent in expected_topology.items():
        assert await topology.scope_exists(scope)
        assert await topology.parent_of(scope) == parent
    unknown = Scope(ScopeKind.ROOM, room_scope_id("discord", f"{FIRST_GUILD}/{MUSIC}"))
    assert policy.conversation("discord", f"{FIRST_GUILD}/{MUSIC}") is None
    assert not policy.is_allowed(
        platform="discord", conversation_id=f"{FIRST_GUILD}/{MUSIC}", person_id=PEOPLE[0],
    )
    assert not await topology.scope_exists(unknown)
    assert await topology.parent_of(unknown) is None


async def test_registry_keeps_the_installed_policy_shape_answers(tmp_path):
    path = tmp_path / "policy.toml"
    write_policy_shape(path)

    policy = load_policy(path, channels=StaticChannelDirectory(live_channels(), threads={}))

    await assert_policy_answers(policy)


async def test_a_registered_channel_stays_available_when_the_directory_cannot_look(tmp_path):
    path = tmp_path / "policy.toml"
    write_policy_shape(path)
    channels = live_channels()
    policy = load_policy(path, channels=StaticChannelDirectory(channels, threads={}))
    await assert_policy_answers(policy)

    channels.clear()

    await assert_policy_answers(policy, listed=False)


def test_a_file_that_leaves_a_workspace_out_says_that_it_does(tmp_path: Path) -> None:
    """The one move of what stood on a workspace may not take such a file for one that names it."""
    path = tmp_path / "policy.toml"
    write_policy_shape(path)
    path.write_text(path.read_text().replace('workspace = "separate"\n', ""))
    assert load_policy(path).workspaces == {"shared", ""}


@pytest.mark.parametrize(("person", "allowed"), [("person-a", True), ("stranger", False)])
def test_a_server_is_answered_for_as_its_rooms_are(
    tmp_path: Path, person: str, allowed: bool,
) -> None:
    """The file says who may speak in a whole server, and the evaluator reads that as Keto does."""
    path = tmp_path / "policy.toml"
    write_policy_shape(path)
    policy = load_policy(path)
    for scope, known in ((SECOND_GUILD, True), ("unknown", False)):
        answer = check_file_scope(
            policy, Scope(ScopeKind.SPACE, room_scope_id("discord", scope)), person, "speak")
        assert answer.allowed is (allowed and known)
        assert (answer.verdict is Verdict.UNKNOWN_SCOPE) is not known, answer
