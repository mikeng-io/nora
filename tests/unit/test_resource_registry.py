"""The registry's topology and complete-read discovery rules."""

import pytest

from nora.config_reload import ReloadFiles
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    Statement,
    Verdict,
    evaluate,
)
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import (
    ChannelObservation,
    DiscoveredRooms,
    room_address,
    space_address,
)
from nora.obs.metrics import Metrics
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Conversation, Policy, PolicyError, load_policy
from tests.unit.test_registry_keeps_policy_answers import (
    DECLARED,
    DISCOVERED,
    FIRST_GUILD,
    PEOPLE,
    SECOND_GUILD,
    assert_policy_answers,
    live_channels,
    write_policy_shape,
)

SPACE = space_address("discord", FIRST_GUILD)
CID = f"{FIRST_GUILD}/{DISCOVERED}"
CHANNEL = room_address("discord", CID)
UNIT = ResourceAddress(ResourceKind.UNIT, "first")
WORKSPACE = ResourceAddress(ResourceKind.WORKSPACE, "shared")


@pytest.fixture
def shape(tmp_path):
    path = tmp_path / "policy.toml"
    write_policy_shape(path)
    channels = live_channels()
    return path, channels, StaticChannelDirectory(channels, threads={})


def test_declared_resources_have_one_parent(shape):
    path, _, directory = shape
    registry = load_policy(path, channels=directory).registry

    assert registry.workspaces() == {
        WORKSPACE, ResourceAddress(ResourceKind.WORKSPACE, "separate"),
    }
    ordinary = room_address("signal", "test-signal-a")
    assert registry.lookup(ordinary) == RegisteredResource(ordinary, UNIT)
    assert registry.lookup(room_address("signal", "test-signal-old")) is None
    assert registry.lookup(UNIT) == RegisteredResource(UNIT, WORKSPACE)
    assert registry.lookup(WORKSPACE) == RegisteredResource(WORKSPACE, None)
    assert registry.lookup(SPACE) == RegisteredResource(SPACE, UNIT)

    room = Conversation("signal", frozenset({"generated"}), frozenset(PEOPLE), unit="implicit")
    policy = Policy((room,))
    registry = policy.registry
    default = ResourceAddress(ResourceKind.WORKSPACE, "default")
    implicit = ResourceAddress(ResourceKind.UNIT, "implicit")
    address = room_address("signal", "generated")
    assert registry.workspaces() == {default}
    assert registry.lookup(implicit) == RegisteredResource(implicit, default)
    assert registry.lookup(address) == RegisteredResource(address, implicit)
    assert policy.conversation("signal", "generated") is room


def test_a_declared_channel_of_a_space_is_one_resource(shape):
    path, _, directory = shape
    policy = load_policy(path, channels=directory)
    cid = f"{FIRST_GUILD}/{DECLARED}"
    address = room_address("discord", cid)
    assert policy.registry.lookup(address) == RegisteredResource(address, SPACE)
    room = policy.conversation("discord", cid)
    assert room is not None and not room.discovered
    assert [item for item in policy.rooms() if cid in item.ids] == [room]

    identity = Identity(PEOPLE[0])
    question = Question(identity, False, Action.SPEAK, address)
    assert evaluate(question, (), policy.registry) is Verdict.DENIED
    grants = (Statement(identity, Action.SPEAK, SPACE, Effect.ALLOW),)
    assert evaluate(question, grants, policy.registry) is Verdict.ALLOWED


def test_a_declared_room_uses_its_alternate_ids_space(shape):
    path, _, directory = shape
    path.write_text(path.read_text() + f"""
[[conversations]]
platform = "discord"
id = "unqualified"
also_ids = ["{FIRST_GUILD}/alternate"]
label = "Alternate channel"
unit = "first"
persons = ["person-a", "person-b"]
""")
    policy = load_policy(path, channels=directory)

    address = room_address("discord", "unqualified")
    assert policy.registry.lookup(address) == RegisteredResource(address, SPACE)


def test_a_declared_channel_in_another_unit_fails_to_load(shape):
    path, _, directory = shape
    path.write_text(path.read_text().replace(
        'label = "Voice desk"\nunit = "first"', 'label = "Voice desk"\nunit = "second"',
    ))
    with pytest.raises(PolicyError, match=f"{FIRST_GUILD}/{DECLARED}.*second.*first"):
        load_policy(path, channels=directory)


@pytest.mark.parametrize(("primary", "alternate", "unit", "reason"), [
    ("unqualified", f"{SECOND_GUILD}/{DECLARED}", "second", "names unit 'second'"),
    (f"{SECOND_GUILD}/{DECLARED}", f"{FIRST_GUILD}/alternate", "third", "multiple servers"),
    (f"{SECOND_GUILD}/{DECLARED}", "undeclared/alternate", "third", "multiple servers"),
])
def test_a_declared_room_other_ids_stay_in_one_space_and_unit(
    shape, primary, alternate, unit, reason,
):
    path, _, directory = shape
    original = f'id = "{SECOND_GUILD}/{DECLARED}"\nlabel = "Help desk"\nunit = "third"'
    prefix, room = path.read_text().split(original, 1)
    settings, suffix = room.split("also_ids = []", 1)
    entry = f'id = "{primary}"\nlabel = "Help desk"\nunit = "{unit}"'
    path.write_text(f'{prefix}{entry}{settings}also_ids = ["{alternate}"]{suffix}')
    with pytest.raises(PolicyError, match=f"Help desk.*{reason}"):
        load_policy(path, channels=directory)


def test_discovery_changes_only_on_a_complete_read(shape):
    path, channels, directory = shape
    policy = load_policy(path, channels=directory)
    live = RegisteredResource(CHANNEL, SPACE)
    assert policy.registry.lookup(CHANNEL) == live

    del channels[FIRST_GUILD]

    assert policy.registry.lookup(CHANNEL) == live
    assert policy.is_allowed(platform="discord", conversation_id=CID, person_id=PEOPLE[0])


@pytest.mark.parametrize("unavailable", [FIRST_GUILD, SECOND_GUILD])
def test_a_directory_exception_keeps_known_rooms_and_other_servers_refresh(
    shape, unavailable, caplog,
):
    path, channels, _ = shape
    failing = set()

    class FaultyDirectory(StaticChannelDirectory):
        def guild_channels(self, *, guild_id):
            if guild_id in failing:
                raise OSError("directory unavailable")
            return super().guild_channels(guild_id=guild_id)

    policy = load_policy(path, channels=FaultyDirectory(channels))
    healthy = SECOND_GUILD if unavailable == FIRST_GUILD else FIRST_GUILD
    registered = policy.conversation("discord", f"{unavailable}/{DISCOVERED}")
    assert registered is not None

    failing.add(unavailable)
    channels[unavailable].clear()
    channels[healthy][DISCOVERED] = "Renamed"

    rooms = {room.primary_id: room for room in policy.rooms()}
    assert rooms.get(f"{unavailable}/{DISCOVERED}") == registered
    assert rooms[f"{healthy}/{DISCOVERED}"].label == "Renamed"
    assert "channel directory read unavailable (OSError)" in caplog.text
    assert unavailable not in caplog.text


def test_discovery_never_registers_an_empty_id_or_blank_name(shape):
    path, channels, directory = shape
    channels[FIRST_GUILD].update({"": "Missing id", " \t ": "Blank id", "blank": " \t "})
    policy = load_policy(path, channels=directory)

    assert {room.primary_id for room in policy.rooms() if room.discovered} == {
        CID, f"{SECOND_GUILD}/{DISCOVERED}",
    }
    assert policy.registry.lookup(room_address("discord", f"{FIRST_GUILD}/blank")) is None
    assert policy.registry.lookup(room_address("discord", f"{FIRST_GUILD}/ \t ")) is None


def test_a_complete_read_retires_and_revives(shape):
    path, channels, directory = shape
    policy = load_policy(path, channels=directory)
    question = Question(Identity(PEOPLE[0]), False, Action.VIEW, CHANNEL)
    grants = (Statement(Identity(PEOPLE[0]), Action.VIEW, CHANNEL, Effect.ALLOW),)
    assert evaluate(question, grants, policy.registry) is Verdict.ALLOWED

    channels[FIRST_GUILD].clear()

    assert policy.registry.lookup(CHANNEL) == RegisteredResource(CHANNEL, SPACE, retired=True)
    assert policy.conversation("discord", CID) is None
    assert evaluate(question, grants, policy.registry) is Verdict.DENIED

    channels[FIRST_GUILD][DISCOVERED] = "Projects renamed"
    assert policy.registry.lookup(CHANNEL) == RegisteredResource(CHANNEL, SPACE)
    assert evaluate(question, grants, policy.registry) is Verdict.ALLOWED
    assert policy.conversation("discord", CID).label == "Projects renamed"


def test_an_unchanged_directory_is_read_into_rooms_once_for_many_look_ups(shape):
    path, channels, directory = shape
    applied = []

    class Sightings(DiscoveredRooms):
        def apply_listing(self, guild_id, listing, categories=None):
            applied.append(guild_id)
            super().apply_listing(guild_id, listing, categories)

    channels[FIRST_GUILD].update({f"chan-{n}": f"Room {n}" for n in range(40)})
    policy = load_policy(path, channels=directory, discovery=Sightings())
    policy.rooms()
    applied.clear()

    for n in range(40):
        assert policy.conversation("discord", f"{FIRST_GUILD}/chan-{n}").label == f"Room {n}"
    assert applied == []

    channels[FIRST_GUILD]["chan-40"] = "Room 40"
    assert policy.conversation("discord", f"{FIRST_GUILD}/chan-40") is not None
    assert sorted(applied) == sorted([FIRST_GUILD, SECOND_GUILD])


def test_a_look_up_sees_what_another_registry_recorded_during_an_outage(shape):
    path, _, directory = shape
    sightings = DiscoveredRooms()
    down = load_policy(path, channels=StaticChannelDirectory({}), discovery=sightings)
    assert down.conversation("discord", CID) is None

    load_policy(path, channels=directory, discovery=sightings).rooms()

    assert down.conversation("discord", CID) is not None
    assert not down.registry.discovery_complete


def test_a_look_up_sees_the_rooms_restored_after_the_first_reading(shape):
    path, _, _ = shape
    sightings = DiscoveredRooms()
    policy = load_policy(path, channels=StaticChannelDirectory({}), discovery=sightings)
    assert policy.conversation("discord", CID) is None

    sightings.restore([ChannelObservation(FIRST_GUILD, DISCOVERED, "Projects", registered=True)])

    assert policy.conversation("discord", CID) is not None


async def test_a_follower_refuses_a_room_of_a_server_it_cannot_list_and_only_that(shape):
    path, channels, directory = shape
    policy = load_policy(path, channels=directory, discovery=DiscoveredRooms(live_only=True))
    topology = FileTopologySource(policy)
    room, declared, elsewhere = (
        Scope(ScopeKind.ROOM, room_scope_id("discord", cid))
        for cid in (CID, f"{FIRST_GUILD}/{DECLARED}", f"{SECOND_GUILD}/{DISCOVERED}"))
    assert await topology.address_of(room) == CHANNEL

    del channels[FIRST_GUILD]

    for asked in (topology.address_of, topology.scope_exists, topology.parent_of):
        with pytest.raises(RuntimeError, match="discovery is incomplete"):
            await asked(room)
        assert await asked(declared)
        assert await asked(elsewhere)


def _reload_files(path, directory):
    identity = path.with_name("identity.toml")
    identity.write_text('[persons.person-a]\nname = "Test Person"\n')
    return ReloadFiles(
        policy_path=path, identity_path=identity, ai_peer="nora",
        metrics=Metrics(), policy_channels=directory,
    )


def test_the_current_file_filters_registered_rooms_during_an_outage(shape):
    path, channels, directory = shape
    files = _reload_files(path, directory)
    sketch = room_address("discord", f"{SECOND_GUILD}/{DISCOVERED}")
    assert files.policy.registry.lookup(CHANNEL) == RegisteredResource(CHANNEL, SPACE)
    assert files.policy.registry.lookup(sketch) is not None

    channels.clear()
    path.write_text(path.read_text().replace(
        'ignore = ["Now playing"]', 'ignore = ["Now playing", " Projects "]',
    ).replace('label = "Gallery"', 'label = "Sketches"'))
    files.poll()

    assert files.policy.registry.lookup(CHANNEL) is None
    gave_way = files.policy.conversation("discord", f"{SECOND_GUILD}/{DISCOVERED}")
    assert files.policy.registry.lookup(sketch) is not None
    assert gave_way is not None and gave_way.label == "Sketches (0002)"
    assert files.policy.conversation("discord", CID) is None
    assert files.policy.conversation("signal", "test-signal-a") is not None


def test_removing_an_exclusion_during_an_outage_registers_nothing(shape):
    path, channels, directory = shape
    policy_text = path.read_text()
    path.write_text(policy_text.replace(
        'ignore = ["Now playing"]', 'ignore = ["Now playing", "Projects"]'))
    files = _reload_files(path, directory)
    assert files.policy.registry.lookup(CHANNEL) is None

    first_listing = channels.pop(FIRST_GUILD)
    path.write_text(policy_text)
    files.poll()

    assert files.policy.registry.lookup(CHANNEL) is None
    assert files.policy.conversation("discord", CID) is None
    assert files.policy.conversation("discord", f"{SECOND_GUILD}/{DISCOVERED}") is not None

    channels[FIRST_GUILD] = first_listing
    assert files.policy.registry.lookup(CHANNEL) == RegisteredResource(CHANNEL, SPACE)


def test_a_reload_keeps_discovered_rooms(shape):
    path, channels, directory = shape
    files = _reload_files(path, directory)
    assert files.policy.conversation("discord", CID).ambient
    old_policy = files.policy.current

    channels.clear()
    path.write_text(path.read_text().replace('ambient = ["Projects"]', "ambient = []"))
    files.poll()

    assert files.policy.current is not old_policy
    room = files.policy.conversation("discord", CID)
    assert room is not None and room.discovered and not room.ambient
    assert old_policy.conversation("discord", CID).ambient


async def test_settings_are_read_from_the_registry(shape):
    path, _, directory = shape
    policy = load_policy(path, channels=directory)

    await assert_policy_answers(policy)
    discovered = policy.registry.conversation("discord", CID)
    assert discovered is not None
    assert discovered.tools == {"demo"}
    assert discovered.ambient and discovered.location
    assert policy.conversation("discord", CID) == discovered


async def test_the_primary_key_loads_and_changes_no_answer(shape):
    path, _, directory = shape
    write_policy_shape(path, primary=(), dm=False)
    policy = load_policy(path, channels=directory)
    assert policy.registry.primary_unit() is None
    await assert_policy_answers(policy, dm=False)

    write_policy_shape(path, primary=("first",))
    policy = load_policy(path, channels=directory)
    assert policy.registry.primary_unit() == UNIT
    await assert_policy_answers(policy)

    write_policy_shape(path, primary=("first", "third"))
    with pytest.raises(PolicyError, match=r"first.*third"):
        load_policy(path, channels=directory)


def test_every_identitys_direct_room_answers_but_only_those_allowed_direct_are_registered(shape):
    path, _, directory = shape
    registry = load_policy(path, channels=directory).registry
    listed = ResourceAddress(ResourceKind.DIRECT_ROOM, "person-c")
    other = ResourceAddress(ResourceKind.DIRECT_ROOM, "person-a")
    for address, holder in ((listed, "person-c"), (other, "person-a")):
        assert registry.lookup(address) == RegisteredResource(address, UNIT)
        assert registry.direct_room_identity(address) == Identity(holder)
    registered = {held.address for held in registry.registered()}
    assert listed in registered and other not in registered

    write_policy_shape(path, primary=(), dm=False)
    registry = load_policy(path, channels=directory).registry
    assert registry.primary_unit() is None
    assert registry.lookup(listed) is None
    assert registry.direct_room_identity(listed) is None


def test_a_channel_is_unsettled_only_while_a_blank_name_or_its_server_keeps_it_out():
    """Not when it shares a name, when the entry excludes it, or once it is deleted: those are
    answers. A channel without an id speaks for no other of its server."""
    guild, other = "100000000000000001", "100000000000000002"
    channels = {guild: {"a": " ", "b": "\t", "c": "Quiet", "d": "Workshop", "e": "workshop", "": "Lost",
                        " ": " "}}
    spaces = {
        ("discord", id_): Conversation(
            "discord", frozenset(), frozenset(PEOPLE), unit="unit", guild=id_,
            ignore=frozenset({"quiet"}))
        for id_ in (guild, other)
    }
    registry = Policy(tuple(spaces.values()), _by_guild=spaces,
                      _channels=StaticChannelDirectory(channels)).registry

    assert registry.unsettled("unit") == {f"{guild}/a", f"{guild}/b", f"{other}/"}
    assert registry.unsettled("another") == frozenset()

    channels[other] = {}
    channels[guild]["a"] = "Lounge"
    del channels[guild]["b"]
    assert registry.unsettled("unit") == frozenset()
    assert registry.conversation("discord", f"{guild}/a") is not None
