"""A generated `policy.toml` and `identity.toml` of an install's shape: three units, two servers,
ten declared rooms and thirty discovered channels. Every id and name is invented."""

from pathlib import Path

from nora.config_reload import ReloadFiles
from nora.domain.registry_rows import RegistryRows
from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms
from nora.obs.metrics import Metrics
from nora.people import registry_differences
from nora.people.app.registry_policy import policy_from_rows
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy

CLUB, LAB = "100000000000000100", "100000000000000200"
MUSIC, BOTS, VOICE, DESK, BENCH = (str(100000000000000900 + n) for n in range(5))
PEOPLE = ("ada", "bo", "cy", "di")

IDENTITY = "".join(f"""
[persons.{person}]
name = "{person.title()}"
[[persons.{person}.telegram]]
user_id = "{7000 + n}"
""" for n, person in enumerate(PEOPLE))

POLICY = f"""
[dm]
persons = ["bo"]
[admin]
persons = ["ada"]
[units.friends]
workspace = "home"
primary = true
name = "The Friends"
direct_tools = ["weather", "maps"]
[units.club]
workspace = "home"
[units.lab-9]
workspace = "home"
name = "Lab"

[[conversations]]
platform = "signal"
id = "c2lnbmFsLWdyb3VwLW9uZQ+/=="
label = "Friends"
persons = ["ada", "bo", "cy"]
unit = "friends"
location = true
home_room = true
proactive = true
tools = ["weather", "maps"]
[[conversations]]
platform = "signal"
id = "c2lnbmFsLWdyb3VwLXR3bw=="
label = "Kitchen"
persons = "*"
unit = "friends"
description = "Who cooks tonight"
[[conversations]]
platform = "telegram"
id = "-1001000000001"
also_ids = ["-4000001"]
label = "Travel"
persons = ["ada", "bo"]
unit = "friends"
ambient = true
[[conversations]]
platform = "telegram"
id = "-1001000000002"
label = "Board"
persons = ["cy", "di"]
unit = "club"
home_room = true
[[conversations]]
platform = "whatsapp"
id = "120360000000000001@g.us"
label = "Match day"
persons = ["cy"]
unit = "club"
[[conversations]]
platform = "whatsapp"
id = "120360000000000002@g.us"
label = "Bench talk"
persons = ["di"]
unit = "lab-9"
location = true
[[conversations]]
platform = "instagram"
id = "17800000000000001"
label = "Pictures"
persons = ["di"]
unit = "lab-9"
[[conversations]]
platform = "discord"
id = "{CLUB}/{VOICE}"
label = "Voice desk"
persons = ["ada", "bo", "cy"]
unit = "club"
voice = true
music_channel = "{MUSIC}"
tools = ["maps"]
location = true
[[conversations]]
platform = "discord"
id = "{CLUB}/{DESK}"
label = "Help desk"
persons = "*"
unit = "club"
proactive = true
[[conversations]]
platform = "discord"
id = "{LAB}/{BENCH}"
label = "Bench"
persons = ["di"]
unit = "lab-9"
ambient = true
[[conversations]]
platform = "discord"
guild = "{CLUB}"
label = "Club server"
persons = ["ada", "bo"]
unit = "club"
tools = ["weather"]
location = true
ambient = ["Topic 3", "old plans"]
ignore = ["Bots", "log"]
[[conversations]]
platform = "discord"
guild = "{LAB}"
label = "Lab server"
persons = ["di"]
unit = "lab-9"
ambient = true
"""


def _channels() -> tuple[ChannelObservation, ...]:
    kept = [(CLUB, MUSIC, "now-playing", None), (CLUB, BOTS, "bots", "Admin"),
            (CLUB, str(int(BENCH) + 1), "Log", ""), (CLUB, VOICE, "voice-text", "Voice"),
            (CLUB, DESK, "help", "Voice"), (LAB, BENCH, "bench", "")]
    found = [(CLUB, str(100000000000001000 + n), f"topic {n}", "Talk") for n in range(16)]
    found += [(LAB, str(100000000000002000 + n), f"run {n}", "") for n in range(10)]
    # Four that need more than their name: two alike in two categories, one called as a declared
    # room is, and one that is gone.
    found += [(CLUB, "100000000000003001", "plans", "Summer"),
              (CLUB, "100000000000003002", "plans", "Winter"),
              (LAB, "100000000000003003", "Pictures", None)]
    gone = ChannelObservation(CLUB, "100000000000003004", "old plans", True, True, "Winter")
    assert len(found) + 1 == 30
    return (*(ChannelObservation(guild, channel, name, registered=False, category=category)
              for guild, channel, name, category in kept),
            *(ChannelObservation(guild, channel, name, registered=True, category=category)
              for guild, channel, name, category in found), gone)


OBSERVED = _channels()


def directory() -> StaticChannelDirectory:
    return StaticChannelDirectory({
        guild: {row.channel_id: row.name for row in OBSERVED
                if row.guild_id == guild and not row.retired}
        for guild in (CLUB, LAB)})


def discovery() -> DiscoveredRooms:
    held = DiscoveredRooms()
    held.restore(OBSERVED)
    return held


def write_pair(folder: Path, policy: str = POLICY) -> Path:
    (folder / "identity.toml").write_text(IDENTITY)
    path = folder / "policy.toml"
    path.write_text(policy)
    return path


def file_policy(folder: Path, policy: str = POLICY) -> Policy:
    """The pair as a running Nora loads it."""
    path = write_pair(folder, policy)
    return ReloadFiles(
        policy_path=path, identity_path=folder / "identity.toml", ai_peer="nora",
        metrics=Metrics(), policy_channels=directory(), discovered_rooms=discovery(),
    ).policy.current


def built(rows: RegistryRows, file: Policy) -> Policy:
    return policy_from_rows(
        rows, file.statements, channels=directory(), discovery=discovery())


def compared(file: Policy, rows: RegistryRows) -> list[str]:
    return registry_differences(file, rows, OBSERVED, directory())
