"""A `guild = "<id>"` `[[conversations]]` entry: one whole Discord server,
every room-channel a room of the entry's unit, threads never rooms.

The directory the rooms are discovered through is
`StaticChannelDirectory`, the same port `ClientChannelDirectory` answers in
production — channel ids and names here are generated, like every fixture.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from nora.access import IdentityAccess
from nora.app.composition_wake_history import WakeHistoryRooms
from nora.domain.lineage import room_key
from nora.memory.domain.wake import WakeClaim, WakeGroup
from nora.persons import Persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import PolicyError, load_policy

GUILD = "100000000000000042"
CHANNEL_A = "100000000000000101"
CHANNEL_B = "100000000000000102"
CHANNEL_C = "100000000000000103"
THREAD = "100000000000000201"
VOICE = "100000000000000301"


def _write(tmp_path, body):
    p = tmp_path / "policy.toml"
    p.write_text(body)
    return p


def _entry(*, label="Zone 9", unit="", extra="", fields="", persons='"*"'):
    return (
        '[[conversations]]\nplatform = "discord"\n'
        f'guild = "{GUILD}"\nlabel = "{label}"\n'
        f"{unit}{fields}persons = {persons}\n{extra}"
    )


def _policy(tmp_path, body, channels=None):
    return load_policy(
        _write(tmp_path, body),
        channels=StaticChannelDirectory(channels or {}, threads={}),
    )


DISCOVERED = {GUILD: {CHANNEL_A: "general", CHANNEL_B: "discussion",
                      CHANNEL_C: "admin-log"}}


@pytest.mark.parametrize(("old", "new", "grants"), [
    ("", "", (False, False)),
    ("relevance_gate = false", "ambient = false", (False, False)),
    ("relevance_gate = true", "ambient = true", (True, True)),
    ('ambient = ["DISCUSSION"]', 'ambient = ["DISCUSSION"]', (False, True)),
    ('relevance_gate = false\nambient = ["discussion"]',
     'ambient = ["discussion"]', (False, True)),
    ('relevance_gate = true\nambient = ["discussion"]', 'ambient = true', (True, True)),
])
def test_guild_ambient_preserves_legacy_grants(tmp_path, old, new, grants):
    def load(fields):
        return _policy(tmp_path, 'default = "deny"\n' + _entry(
            extra=f'ignore = ["admin-log"]\n{fields}\n',
        ), DISCOVERED)

    policy = load(new)
    rooms = [policy.conversation("discord", f"{GUILD}/{cid}")
             for cid in (CHANNEL_A, CHANNEL_B)]
    assert all(room is not None for room in rooms)
    assert tuple((room.ambient, room.absorbed) for room in rooms) == tuple(
        (grant, grant) for grant in grants
    )
    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_C}") is None

    if old != new:
        with pytest.raises(PolicyError, match=r"relevance_gate.*use ambient"):
            load(old)


@pytest.mark.parametrize(("old", "new", "grant"), [
    ("", "", False),
    ("relevance_gate = false", "ambient = false", False),
    ("relevance_gate = true", "ambient = true", True),
])
def test_static_room_ambient_preserves_legacy_grants(tmp_path, old, new, grant):
    def load(fields):
        return _policy(tmp_path, 'default = "deny"\n'
                       '[[conversations]]\nplatform = "signal"\n'
                       'id = "g1"\nlabel = "Listed"\npersons = "*"\n'
                       f"{fields}\n")

    room = load(new).conversation("signal", "g1")
    assert room is not None and room.ambient is grant and room.absorbed
    if old:
        with pytest.raises(PolicyError, match=r"relevance_gate.*use ambient"):
            load(old)


async def test_wake_history_uses_the_guild_ambient_grant(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(
        extra='ambient = ["general"]\n',
    ), DISCOVERED)
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), policy)
    rooms = WakeHistoryRooms(policy, access, "Nora")
    ambient = f"{GUILD}/{CHANNEL_A}"
    mention_only = f"{GUILD}/{CHANNEL_B}"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    group = WakeGroup("nora", None)

    scope, direct = await rooms.scope(WakeClaim(
        group, room_key("discord", ambient), (), now, "settled",
    ))
    assert scope.room.conversation_id == ambient
    assert not direct
    with pytest.raises(LookupError, match="reading room unavailable"):
        await rooms.scope(WakeClaim(
            group, room_key("discord", mention_only), (), now, "settled",
        ))


def test_a_server_entry_admits_a_discovered_channel_by_guild_id(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), DISCOVERED)

    room = policy.conversation("discord", f"{GUILD}/{CHANNEL_A}")

    assert room is not None
    assert room.discovered
    assert room.unit == "nora"
    assert room.label == "general"
    assert room.ids == {f"{GUILD}/{CHANNEL_A}"}


def test_a_discovered_channel_is_mention_only_by_default(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), DISCOVERED)

    room = policy.conversation("discord", f"{GUILD}/{CHANNEL_A}")

    assert room is not None
    assert not room.ambient
    assert not room.absorbed
    # …but still admitted and still gated on persons the entry names.
    assert policy.is_allowed(
        platform="discord", conversation_id=f"{GUILD}/{CHANNEL_A}", person_id="miles"
    )


def test_an_ambient_named_channel_is_a_full_ambient_room(tmp_path):
    policy = _policy(
        tmp_path, 'default = "deny"\n' + _entry(extra='ambient = ["discussion"]\n'),
        DISCOVERED,
    )

    room = policy.conversation("discord", f"{GUILD}/{CHANNEL_B}")

    assert room is not None
    assert room.ambient
    assert room.absorbed
    # `rooms()` — the enumeration lineage, the Honcho router and the fold
    # scopes all read — sees it too.
    assert f"{GUILD}/{CHANNEL_B}" in {
        cid for c in policy.rooms() for cid in c.ids
    }


def test_an_ignored_named_channel_is_never_admitted(tmp_path):
    policy = _policy(
        tmp_path, 'default = "deny"\n' + _entry(extra='ignore = ["admin-log"]\n'),
        DISCOVERED,
    )

    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_C}") is None
    assert f"{GUILD}/{CHANNEL_C}" not in {
        cid for c in policy.rooms() for cid in c.ids
    }


@pytest.mark.parametrize("server_persons", ['"*"', '["ada", "miles"]'])
def test_a_declared_channel_cannot_narrow_its_server(tmp_path, server_persons):
    body = (
        _entry(persons=server_persons)
        + '[[conversations]]\nplatform = "discord"\n'
        f'id = "{GUILD}/{CHANNEL_A}"\nlabel = "Front Porch"\n'
        'persons = ["miles"]\n'
    )
    with pytest.raises(PolicyError, match=r"Front Porch.*narrower persons listing"):
        _policy(tmp_path, body, DISCOVERED)


def test_an_explicit_per_channel_entry_supplies_its_own_label_and_settings(tmp_path):
    body = (
        _entry(persons='["miles"]')
        + '[[conversations]]\nplatform = "discord"\n'
        f'id = "{GUILD}/{CHANNEL_A}"\nlabel = "Front Porch"\n'
        'persons = ["miles", "ada"]\ntools = ["demo"]\n'
    )
    policy = _policy(tmp_path, body, DISCOVERED)

    room = policy.conversation("discord", f"{GUILD}/{CHANNEL_A}")

    assert room is not None
    assert not room.discovered
    assert room.label == "Front Porch"
    assert room.persons == {"miles", "ada"}
    assert room.tools == {"demo"}
    # `rooms()` must yield the channel exactly once, as the explicit room —
    # a second, synthesized room under the same id would shadow it.
    matching = [
        c for c in policy.rooms() if f"{GUILD}/{CHANNEL_A}" in c.ids
    ]
    assert matching == [room]


def test_two_channels_with_the_same_name_fail_closed(tmp_path):
    channels = {GUILD: {CHANNEL_A: "general", CHANNEL_B: "General"}}
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), channels)

    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_A}") is None
    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_B}") is None


def test_a_channel_name_clashing_with_a_room_label_fails_closed(tmp_path):
    body = (
        'default = "deny"\n' + _entry()
        + '[[conversations]]\nplatform = "signal"\n'
        'id = "sig-room-1"\nlabel = "General"\npersons = "*"\n'
    )
    policy = _policy(tmp_path, body, DISCOVERED)

    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_A}") is None
    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_B}") is not None


def test_a_channel_named_for_a_network_is_refused(tmp_path):
    channels = {GUILD: {CHANNEL_A: "discord", CHANNEL_B: "general"}}
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), channels)

    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_A}") is None
    assert policy.conversation("discord", f"{GUILD}/{CHANNEL_B}") is not None


def test_an_unguilded_channel_or_a_guild_the_bot_cannot_see_is_denied(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), DISCOVERED)

    # A channel id the directory does not know — the bot is not in this guild,
    # or the channel is a voice/stage type the entry never expands into.
    assert policy.conversation("discord", f"{GUILD}/{VOICE}") is None
    # Another guild entirely.
    assert policy.conversation("discord", f"999999999999999999/{CHANNEL_A}") is None
    # A bare id that is not "<guild>/<channel>" at all.
    assert policy.conversation("discord", GUILD) is None


def test_a_thread_id_is_never_itself_a_room(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), DISCOVERED)

    # The parser already maps a thread's message to its parent; anything
    # asking about the thread's own id gets no room.
    assert policy.conversation("discord", f"{GUILD}/{THREAD}") is None


def test_entry_fields_apply_to_every_discovered_channel(tmp_path):
    body = 'default = "deny"\n' + _entry(
        unit='unit = "friends"\n',
        fields='tools = ["demo"]\nlocation = true\n'
               'description = "the server"\n',
    )
    policy = _policy(tmp_path, body, DISCOVERED)

    room = policy.conversation("discord", f"{GUILD}/{CHANNEL_B}")

    assert room is not None
    assert room.unit == "friends"
    assert room.tools == {"demo"}
    assert room.location
    assert room.description == "the server"
    # The unit scopes an existing static room sees must include it.
    assert policy.is_allowed(
        platform="discord", conversation_id=f"{GUILD}/{CHANNEL_B}", person_id="miles"
    )


def test_a_voice_room_still_resolves_beside_a_server_entry(tmp_path):
    body = (
        'default = "deny"\n' + _entry()
        + '[[conversations]]\nplatform = "discord"\n'
        f'id = "{GUILD}/{CHANNEL_A}"\nlabel = "Voice Room"\n'
        'persons = "*"\nvoice = true\n'
    )
    policy = _policy(tmp_path, body, DISCOVERED)

    assert policy.voice_room("discord", GUILD) is not None


@pytest.mark.parametrize("toml, frag", [
    ('id = "100000000000000101/100000000000000102"\n', "both guild and"),
    ('voice = true\n', "voice"),
    ('music_channel = "100000000000000999"\n', "music_channel"),
    ('home_room = true\n', "home_room"),
    ('proactive = true\n', "proactive"),
    ('also_ids = ["100000000000000105"]\n', "both guild and"),
])
def test_a_server_entry_refuses_per_channel_keys(tmp_path, toml, frag):
    body = (
        'default = "deny"\n[[conversations]]\nplatform = "discord"\n'
        f'guild = "{GUILD}"\nlabel = "Zone 9"\npersons = "*"\n{toml}'
    )
    with pytest.raises(PolicyError, match=frag):
        load_policy(_write(tmp_path, body))


@pytest.mark.parametrize("key", ["ignore", "ambient"])
def test_a_channel_list_on_a_per_channel_entry_is_refused(tmp_path, key):
    body = (
        'default = "deny"\n[[conversations]]\nplatform = "discord"\n'
        f'id = "{GUILD}/{CHANNEL_A}"\nlabel = "Zone 9"\npersons = "*"\n'
        f'{key} = ["general"]\n'
    )
    with pytest.raises(PolicyError, match="ignore/ambient"):
        load_policy(_write(tmp_path, body))


def test_a_guild_entry_on_another_platform_is_refused(tmp_path):
    body = (
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        f'guild = "{GUILD}"\nlabel = "Zone 9"\npersons = "*"\n'
    )
    with pytest.raises(PolicyError, match="platform"):
        load_policy(_write(tmp_path, body))


def test_a_malformed_guild_id_is_refused(tmp_path):
    body = (
        'default = "deny"\n[[conversations]]\nplatform = "discord"\n'
        'guild = "not-a-guild"\nlabel = "Zone 9"\npersons = "*"\n'
    )
    with pytest.raises(PolicyError, match="guild id"):
        load_policy(_write(tmp_path, body))


def test_two_entries_covering_one_guild_are_refused(tmp_path):
    body = (
        'default = "deny"\n'
        + _entry(label="Zone 9") + _entry(label="Zone 9B")
    )
    with pytest.raises(PolicyError, match="two server entries"):
        load_policy(_write(tmp_path, body))


def test_an_entry_with_neither_id_nor_guild_is_refused(tmp_path):
    body = (
        'default = "deny"\n[[conversations]]\nplatform = "discord"\n'
        'label = "Zone 9"\npersons = "*"\n'
    )
    with pytest.raises(PolicyError, match="id or guild"):
        load_policy(_write(tmp_path, body))


# ── the absorb boundary in the live pipeline ─────────────────────────────

from nora.domain.models import NormalizedMessage, PersonRef  # noqa: E402


def _pipeline_policy(tmp_path, extra=""):
    body = 'default = "deny"\n' + _entry(extra=extra)
    return load_policy(
        _write(tmp_path, body),
        channels=StaticChannelDirectory(DISCOVERED, threads={}),
    )


def _discord_msg(channel_id, body="hello"):
    return NormalizedMessage(
        platform="discord", conversation_id=f"{GUILD}/{channel_id}",
        conversation_type="group", sender_id="424242424242424242",
        sender_name="Miles", timestamp=1, body=body, raw={},
    )


def _persons():
    return Persons(
        by_person={"miles": PersonRef(
            person_id="miles", name="Miles",
        )},
        index={("discord", "424242424242424242"): "miles"},
    )








# ── `rooms()` is the enumeration every room consumer reads ─────────────


from nora.app.composition_readers import scope_home_rooms, social_unit_rooms  # noqa: E402
from nora.app.documents_service import room_label, rooms_named  # noqa: E402
from nora.engagement.self_presence import PresenceReader  # noqa: E402


def _friends_entry(persons='"*"'):
    return _entry(unit='unit = "friends"\n', persons=persons)


async def test_discovered_channels_are_unit_rooms_in_presence(tmp_path):
    """`<presence>`/`room_list` enumerate `rooms()`: a channel the file never
    names is still a sibling room of the unit, named by its channel name."""
    policy = _policy(tmp_path, 'default = "deny"\n' + _friends_entry(), DISCOVERED)
    unit_rooms = await PresenceReader(policy=policy, adapters={}).rooms(
        platform="discord", conversation_id=f"{GUILD}/{CHANNEL_A}",
    )
    assert unit_rooms.rooms is not None
    assert len(unit_rooms.rooms) == 3     # the room itself is not a sibling
    assert {r.label for r in unit_rooms.rooms} == {
        "general", "discussion", "admin-log",
    }


def test_rooms_named_and_room_label_reach_a_discovered_channel(tmp_path):
    policy = _policy(
        tmp_path, 'default = "deny"\n' + _friends_entry(persons='["miles"]'),
        DISCOVERED,
    )
    assert ("discord", f"{GUILD}/{CHANNEL_B}") in rooms_named(policy, "miles")
    assert room_label(policy, "discord", f"{GUILD}/{CHANNEL_B}") == "discussion"


def test_social_unit_rooms_include_discovered_channels(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _friends_entry(), DISCOVERED)
    assert ("discord", f"{GUILD}/{CHANNEL_B}") in social_unit_rooms(policy)["friends"]


def test_scope_home_rooms_map_a_discovered_channel(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _friends_entry(), DISCOVERED)
    assert scope_home_rooms(policy)[f"{GUILD}/{CHANNEL_A}"].platform == "discord"


# ── the absorb read fails closed on the hot-reload race ─────────────────


def _denying_policy(tmp_path):
    """A file that no longer lists the guild's channels — the post-swap
    snapshot the race drops the room under."""
    p = tmp_path / "later.toml"
    p.write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        'id = "sig-room-1"\nlabel = "Elsewhere"\npersons = "*"\n'
    )
    return load_policy(p)








# ── `nora groups` ────────────────────────────────────────────────────────

from nora.app.report import render_discord_guilds  # noqa: E402
from nora.platform.discord.directory import DiscordChannel, DiscordGuild  # noqa: E402


def test_groups_lists_the_guild_and_each_channel_with_its_mode(tmp_path):
    policy = _policy(
        tmp_path,
        'default = "deny"\n' + _entry(
            extra='ignore = ["admin-log"]\nambient = ["discussion"]\n',
        ),
        DISCOVERED,
    )
    lines = render_discord_guilds(
        guilds=[DiscordGuild(id=GUILD, name="Zone 9")],
        channels={GUILD: [
            DiscordChannel(id=CHANNEL_A, name="general", type=0),
            DiscordChannel(id=CHANNEL_B, name="discussion", type=0),
            DiscordChannel(id=CHANNEL_C, name="admin-log", type=0),
        ]},
        policy=policy,
    )
    text = "\n".join(lines)

    assert "COVERED" in text and GUILD in text
    assert "mention-only" in text and "#general" in text
    assert "ambient" in text and "#discussion" in text
    assert "ignored" in text and "#admin-log" in text


def test_groups_marks_a_guild_no_entry_covers(tmp_path):
    policy = _policy(tmp_path, 'default = "deny"\n' + _entry(), DISCOVERED)
    lines = render_discord_guilds(
        guilds=[DiscordGuild(id=GUILD, name="Zone 9"),
                DiscordGuild(id="999999999999999999", name="Elsewhere")],
        channels={GUILD: [DiscordChannel(id=CHANNEL_A, name="general", type=0)]},
        policy=policy,
    )
    text = "\n".join(lines)

    assert "not listed" in text
