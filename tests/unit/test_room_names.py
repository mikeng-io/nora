"""What the web app calls a room, and how the names it rests on are read and kept."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from nora.app.room_names import NamingRoster, RoomNames, RoomRounds
from nora.domain.ports import Roster
from nora.obs.tracing import poll_span
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy, PolicyError, load_policy
from nora.testing.fakes import FakeRosterSource

GUILD = "900000000000000001"
POLICY = f"""
default = "deny"
[[conversations]]
platform = "signal"
id = "sig-hikers"
also_ids = ["sig-hikers-old"]
label = "Friends"
persons = ["mei"]
unit = "circle"
[[conversations]]
platform = "discord"
guild = "{GUILD}"
label = "games"
persons = ["mei"]
unit = "circle"
"""


def _channels(
    channels: dict[str, str], categories: dict[str, str] | None = None,
) -> StaticChannelDirectory:
    return StaticChannelDirectory({GUILD: channels}, categories={GUILD: categories or {}})


def _policy(tmp_path: Any, channels: StaticChannelDirectory) -> Policy:
    path = tmp_path / "policy.toml"
    path.write_text(POLICY, encoding="utf-8")
    return load_policy(path, channels=channels)


class _Names:
    def __init__(self, seen: dict[tuple[str, str], str]) -> None:
        self.seen, self.fails = seen, False

    async def last_seen(self) -> dict[tuple[str, str], str]:
        if self.fails:
            raise RuntimeError("down")
        return dict(self.seen)


async def test_a_room_has_its_label_until_its_own_name_was_seen_and_follows_a_new_one(
    tmp_path: Any,
) -> None:
    now = [0.0]
    read = _Names({})
    names = RoomNames(_policy(tmp_path, _channels({})), read, clock=lambda: now[0])
    await names.refresh()
    assert names("signal", "sig-hikers") == "Friends"
    for seen in ("Weekend hikers", "Ridge walkers"):
        read.seen["signal", "sig-hikers"] = seen
        now[0] += 60
        await names.refresh()
        assert names("signal", "sig-hikers") == names("signal", "sig-hikers-old") == seen
    read.fails = True
    now[0] += 60
    await names.refresh()
    assert names("signal", "sig-hikers") == "Ridge walkers"


async def test_a_room_that_policy_does_not_admit_has_no_name_though_one_was_seen(
    tmp_path: Any,
) -> None:
    names = RoomNames(_policy(tmp_path, _channels({})), _Names({("signal", "other"): "Secret"}))
    await names.refresh()
    assert names("signal", "other") == ""
    assert names("signal", "sig-hikers") == "Friends"


def test_a_unit_is_shown_by_the_name_its_table_gives_it_else_by_its_key(tmp_path: Any) -> None:
    def named(key: str, line: str = "") -> str:
        path = tmp_path / "policy.toml"
        path.write_text(POLICY.replace('"circle"', f'"{key}"') + (
            f'[units.{key}]\nworkspace = "home"\n{line}\n'), encoding="utf-8")
        return load_policy(path, channels=_channels({})).unit_name(key)

    assert named("board-games") == "Board games"
    assert named("circle", 'name = "Friends 朋友"') == "Friends 朋友"
    for bad in ('""', '"two\\nlines"', f'"{"x" * 61}"'):
        with pytest.raises(PolicyError):
            named("circle", f"name = {bad}")


async def test_a_discord_room_is_its_channel_with_its_server_beside_it(tmp_path: Any) -> None:
    channels = _channels({"1": "general", "2": "rules"})
    names = RoomNames(_policy(tmp_path, channels), _Names({}))
    assert names("discord", f"{GUILD}/1") == "#general"
    assert names.server("discord", f"{GUILD}/1") == "games"
    names = RoomNames(_policy(tmp_path, channels), _Names({("discord", GUILD): "Harbour Games"}))
    await names.refresh()
    assert names.server("discord", f"{GUILD}/1") == names.server("discord", GUILD)
    assert names.server("discord", GUILD) == "Harbour Games"
    assert names.server("signal", "sig-hikers") == ""


async def test_two_channels_of_one_name_in_a_server_keep_what_tells_them_apart(
    tmp_path: Any,
) -> None:
    channels = _channels({"1": "notes", "2": "notes"}, {"1": "Red", "2": "Blue"})
    names = RoomNames(_policy(tmp_path, channels), _Names({}))
    assert names("discord", f"{GUILD}/1") == "#notes (Red)"
    assert names("discord", f"{GUILD}/2") == "#notes (Blue)"


class _Store:
    def __init__(self) -> None:
        self.kept: list[tuple[str, dict[str, str]]] = []
        self.fails = False

    async def record(self, platform: str, names: Mapping[str, str]) -> None:
        if self.fails:
            raise RuntimeError("down")
        if names:
            self.kept.append((platform, dict(names)))


async def test_a_read_keeps_the_names_once_and_is_never_changed_by_a_failure_to() -> None:
    store: Any = _Store()
    source = NamingRoster(FakeRosterSource(
        platform="discord", groups={"9/1": (frozenset({"7"}),)},
        room_name="general", server_name="Harbour\n Games "), store=store)
    for store.fails in (True, False, False):
        read = await source.roster(conversation_id="9/1")
        assert read == Roster(True, (frozenset({"7"}),))
    assert store.kept == [("discord", {"9/1": "general", "9": "Harbour Games"})]


async def test_a_round_reads_each_room_and_a_server_once_though_one_of_them_fails(
    tmp_path: Any, exported_spans: Any,
) -> None:
    class _Broken(FakeRosterSource):
        async def roster(self, *, conversation_id: str) -> Roster:
            raise RuntimeError("down")

    async def _no_wait(_seconds: float) -> None: ...

    server = FakeRosterSource(platform="discord")
    policy = _policy(tmp_path, _channels({"1": "general", "2": "rules"}))
    with poll_span("rooms.read"):
        await RoomRounds(
            policy, {"signal": _Broken(), "discord": server}, sleep=_no_wait).once()
    (round_,) = exported_spans.get_finished_spans()
    assert (round_.status.is_ok, round_.attributes["error.type"]) == (False, "roster_unread")
    assert len(server.calls) == 1
    assert server.calls[0].startswith(f"{GUILD}/")


def test_the_label_that_nora_herself_uses_is_untouched(tmp_path: Any) -> None:
    from nora.app.documents_service import room_label

    assert room_label(_policy(tmp_path, _channels({})), "signal", "sig-hikers") == "Friends"
