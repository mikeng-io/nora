"""Which private messages a bridge takes from an account that may otherwise not write to Nora:
«she answers strangers only while somebody waits» of `docs/design/identity/linking.md`."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.domain.admitted_senders import AdmittedSenders
from nora.domain.models import EditTarget, NormalizedMessage, Quote, Touch
from nora.obs.metrics import Metrics
from nora.platform.bridge.projection import projected_room_unit
from nora.platform.bridge.service import admits_command
from nora.platform.signal.parser import parse_link_command
from tests.unit.test_bridge_projection import _publisher, _read, _sources
from tests.unit.test_bridge_unknown_access import _Discord, _Signal

NOW = 1_700_000_000_000
SAID = NormalizedMessage("signal", "+15550100001", "dm", "+15550100001", "Ash", NOW, "!!!link", {})
OPEN = {"enabled": True, "rooms": ["a-room"], "dm_allowed_senders": [],
        "first_account": {"link_until_ms": NOW + 60_000, "unlink_senders": ["+15550100002"]}}
IMAGE = SimpleNamespace(media_type="image/png")


@pytest.mark.parametrize("body, taken", [
    ("!!!link", True), (" !!!Link \n", True), ("!!!link approve x y", False),
    ("hi !!!link", False), ("!!!links", False), ("!!!member", False), ("", False),
    ("!!!unlink", False)])
def test_a_stranger_may_send_the_one_command_whole_and_nothing_else(body: str, taken: bool) -> None:
    assert admits_command(OPEN, replace(SAID, body=body), now_ms=NOW) is taken


@pytest.mark.parametrize("carries", [
    {"conversation_type": "group"}, {"media": (IMAGE,)}, {"quote": Quote("x", "y", 1)},
    {"edit_of": EditTarget(message_id="1")},
    {"touch": Touch(kind="reaction", target=EditTarget(message_id="1"), emoji="x")}])
def test_a_command_that_brings_anything_else_is_none(carries: dict[str, Any]) -> None:
    assert not admits_command(OPEN, replace(SAID, **carries), now_ms=NOW)


def test_only_while_somebody_waits_and_the_list_is_in_force() -> None:
    assert not admits_command(OPEN, SAID, now_ms=NOW + 60_000)
    assert not admits_command({**OPEN, "enabled": False}, SAID, now_ms=NOW)
    assert not admits_command({k: v for k, v in OPEN.items() if k != "first_account"}, SAID,
                              now_ms=NOW)


def test_only_a_claimed_account_may_undo_and_at_any_time() -> None:
    undo = replace(SAID, body="!!!unlink")
    assert not admits_command(OPEN, undo, now_ms=NOW)
    assert admits_command(OPEN, replace(undo, sender_id="+15550100002"), now_ms=NOW + 9**12)


def _private(ts: int, **said: Any) -> dict[str, Any]:
    return {"account": "+00000000001", "envelope": {
        "source": "+15550100001", "sourceNumber": "+15550100001",
        "sourceUuid": "generated-uuid", "sourceName": "Ash", "timestamp": ts,
        "dataMessage": {"timestamp": ts, "message": "!!!link", **said}}}


def test_signal_reads_a_private_message_only_when_it_is_a_command() -> None:
    found = parse_link_command(_private(5), "+00000000001")
    assert found is not None
    assert (found.conversation_type, found.conversation_id, found.sender_id, found.sender_name) == (
        "dm", "+15550100001", "+15550100001", "Ash")
    for other in ({"message": "good morning"}, {"groupInfo": {"groupId": "g"}},
                  {"attachments": [{"id": "1", "contentType": "image/png"}]},
                  {"message": None}, {"quote": {"id": 1, "author": "x", "text": "y"}}):
        assert parse_link_command(_private(5, **other), "+00000000001") is None, other
    assert parse_link_command(_private(5), "+15550100001") is None, "her own message"


def _raw_discord(content: str, *, bot: bool = False) -> Any:
    return SimpleNamespace(
        id=1_200_000_000_000_000_001, guild=None, content=content, attachments=[], stickers=[],
        author=SimpleNamespace(id=4004, bot=bot, display_name="Ash"), reference=None, mentions=[],
        channel=SimpleNamespace(id=5005, type=1), type=0)


async def _signal_arrives(bridge: Any, body: str) -> None:
    bridge._ts += 1
    await bridge._bridge._handle(_private(bridge._ts, message=body))


async def _discord_arrives(bridge: Any, body: str) -> None:
    await bridge._bridge._capture_message(_raw_discord(body))
    await bridge._bridge._capture_message(_raw_discord(body, bot=True))


@pytest.mark.parametrize("world, arrives, room", [
    (_Signal, _signal_arrives, "+15550100001"), (_Discord, _discord_arrives, "@me/5005")])
async def test_a_bridge_journals_the_command_of_a_stranger_only_while_somebody_waits(
        world: Any, arrives: Any, room: str, tmp_path: Path) -> None:
    bridge = world(tmp_path, Metrics())
    shut = {"revision": 1, "enabled": True, "rooms": [bridge.room], "dm_allowed_senders": []}
    bridge.publish(shut)
    await arrives(bridge, "!!!link")
    assert bridge.journal.recover() == []
    bridge.publish({**shut, "revision": 2, "first_account": {
        "link_until_ms": int(time.time() * 1000) + 60_000, "unlink_senders": []}})
    await arrives(bridge, "good morning")
    assert bridge.journal.recover() == []
    await arrives(bridge, "!!!link")
    [kept] = bridge.journal.recover()
    said = kept["envelope"]
    said = json.loads(said["e"]) if "e" in said else said
    assert room in json.dumps(said) and not said.get("receipt")


async def test_the_list_says_nothing_of_it_while_nobody_waits(example_config_path: Path) -> None:
    _sources(example_config_path.parent)
    pub = _publisher(example_config_path.parent)
    await pub.tick()
    assert "first_account" not in _read(pub)
    before = pub.target.read_bytes()

    until = datetime.now(UTC) + timedelta(minutes=5)
    said = await pub._senders()
    assert said is not None

    async def waits() -> AdmittedSenders:
        return replace(said, link_until=until, unlink=("a", "b"))

    shut, pub._senders = pub._senders, waits  # type: ignore[method-assign]
    await pub.tick()
    held = _read(pub)
    assert held["first_account"] == {
        "link_until_ms": int(until.timestamp() * 1000), "unlink_senders": ["a", "b"]}
    # The other readers of the file go on: who is placed where is still known.
    assert projected_room_unit(pub.target, held, held["rooms"][0])
    pub._senders = shut  # type: ignore[method-assign]
    await pub.tick()
    after = {k: v for k, v in _read(pub).items() if k != "generated_ms"}
    assert after == {k: v for k, v in json.loads(before).items() if k != "generated_ms"}
