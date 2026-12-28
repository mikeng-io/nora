"""The public door's `system` `setups` over the record in Postgres: who is told how this Nora is
connected, what they are told, and what never leaves."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_routes
from nora.app.installation_api import installation_item
from nora.app.setup_api import Setup, _switches
from nora.app.source_health import state_of
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.config import PresenceConfig
from nora.domain.access_contract import Action
from nora.domain.ports import AdapterHealth
from nora.domain.resource_registry import INSTANCE
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.features import SqlFeatures
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import DEPLOY_REVISION, MESSAGES, SOURCE_HEALTH
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.music.wire import person_names
from tests.builders import override_config
from tests.infra.test_health_history import MINUTE
from tests.web.test_management_reach_api import World, _allow, _h, _seeded

PATH = "/v1/system/setups"
NOW = datetime(2026, 5, 6, 7, 30, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
SECRETS = ("sig-north", "generated-detail", "+1555", "omniroute", "http", "API_KEY", "circle-1")


@dataclass
class Door:
    client: Any
    world: World
    engine: Any

    async def get(self, person: str) -> dict[str, Any]:
        response = await self.client.get(PATH, headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body

    async def write(self, source: str, scope: str, outcome: str, *minutes_ago: int) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [
                {"source": source, "scope": scope, "event": "poll", "outcome": outcome,
                 "detail": "generated-detail", "at_ms": NOW_MS - ago * MINUTE}
                for ago in minutes_ago])

    async def say(self, room: str, ago: int, *, nora: int = 0) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(MESSAGES).values(
                platform="signal", conversation_id=room, conversation_type="group",
                sender_id="+15550100", ts=NOW_MS - ago * MINUTE, body="hello", is_nora=nora))


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> AsyncIterator[Door]:
    world: World = await _seeded(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    whatsapp = example_config.platforms.whatsapp.model_copy(update={"enabled": True})
    cfg = override_config(example_config, {
        "platforms": example_config.platforms.model_copy(update={"whatsapp": whatsapp}),
        "presence": PresenceConfig(enabled=True, managed_circle_ids=("circle-1",))})
    health = RecordedHealth(recorded_parts(cfg), SqlHealthHistory(engine))
    routes = public_routes(
        bindings=world.bindings, sessions=world.sessions, topology=world.topology,
        authority=world.authority,
        setup=Setup.from_config(cfg, world.policy, health, SqlSetupReads(engine),
                                features=SqlFeatures(engine),
                                names=person_names(world.bindings.person), clock=lambda: NOW))
    app = build_public_door(routes=routes, metrics=world.metrics, bindings=world.bindings,
                            sessions=world.sessions)
    try:
        yield Door(await aiohttp_client(app), world, engine)
    finally:
        await engine.dispose()


async def test_whoever_looks_after_the_primary_unit_is_told_and_nobody_else(door: Door) -> None:
    for person in ("unitadmin", "wsadmin", "unitdelegate", "members"):
        assert (await door.get(person))["outcome"] == "ok", person
    # They manage a server and a room of it, or nothing at all.
    for person in ("spaceadmin", "roomadmin", "viewer", "bob"):
        found = await door.get(person)
        assert (found["outcome"], found["payload"]) == ("nothing_found", None), person


async def test_whoever_manages_the_instance_alone_is_told_too(door: Door) -> None:
    assert (await door.get("bob"))["outcome"] == "nothing_found"
    # An action that is held at the top and reaches no unit.
    await door.world.add(_allow("bob", Action.MANAGE_SETTINGS, INSTANCE))
    assert (await door.get("bob"))["outcome"] == "ok"


async def test_it_tells_how_each_way_in_is_since_when_and_when_somebody_last_wrote(
    door: Door,
) -> None:
    await door.write("signal", "", "down", 40, 39)
    await door.write("signal", "", "up", *range(38, -1, -1))
    await door.write("whatsapp", "", "up", *range(30, 12, -1))
    await door.write("whatsapp", "", "signed_out", *range(12, -1, -1))
    await door.write("presence", "circle-1", "challenge", 2)
    await door.say("sig-north", 20)
    await door.say("sig-north", 3, nora=1)
    await door.say("a-room-not-hers", 1)
    async with door.engine.begin() as conn:
        for version, ago in (("7.9.0", 900), ("8.0.2", 60)):
            await conn.execute(sa.insert(DEPLOY_REVISION).values(
                started_at=datetime.fromtimestamp((NOW_MS - ago * MINUTE) / 1000, UTC),
                manifest_status="ok", version=version))
    found = await door.get("unitadmin")
    [item] = found["payload"]["items"]
    ways = {way.pop("id"): way for way in item["connections"]}

    def at(ago: int) -> str:
        stamp = datetime.fromtimestamp((NOW_MS - ago * MINUTE) / 1000, UTC)
        return stamp.isoformat().replace("+00:00", "Z")

    assert ways["signal"] == {"state": "connected", "since": at(38), "last_message_at": at(20)}
    assert ways["whatsapp"] == {"state": "needs_you", "since": at(12), "last_message_at": None}
    assert ways["life360"]["state"] == "not_working"
    assert ways["telegram"] == {"state": "off", "since": None, "last_message_at": None}
    assert (item["version"], item["started_at"]) == ("8.0.2", at(60))
    jobs = {model["job"]: model["name"] for model in item["models"]}
    assert jobs["talking"] and "remembering" in jobs
    assert {part["id"]: part["on"] for part in item["parts"]}["map"] is True
    for secret in SECRETS:
        assert secret not in json.dumps(found), secret


@pytest.mark.parametrize(("media", "kept", "on"), [
    (True, True, True), (True, False, False), (False, True, False)])
def test_files_are_on_where_people_can_send_them(
    example_config: Any, media: bool, kept: bool, on: bool,
) -> None:
    held = example_config.media
    cfg = override_config(example_config, {"media": held.model_copy(update={
        "enabled": media, "rustfs": held.rustfs.model_copy(update={"enabled": kept})})})
    assert {part.id: part.on for part in _switches(cfg)}["files"] is on
    assert (installation_item(cfg).uploads is not None) is on


async def test_the_main_model_is_the_one_nora_started_with_and_not_the_doors(door: Door) -> None:
    for ago, model in ((60, ""), (30, "taken-up-since")):
        async with door.engine.begin() as conn:
            await conn.execute(sa.insert(DEPLOY_REVISION).values(
                started_at=NOW - timedelta(minutes=ago), manifest_status="ok", version="8.1.0",
                settings={"llm.model": model}))
        [item] = (await door.get("unitadmin"))["payload"]["items"]
        told = {one["job"]: one["name"] for one in item["models"]}
        assert told.get("talking", "") == model


async def test_a_way_in_that_was_never_given_its_account_is_off(door: Door) -> None:
    await door.write("whatsapp", STATUS_SCOPE, "not_set_up", 0)
    [item] = (await door.get("unitadmin"))["payload"]["items"]
    ways = {way["id"]: way for way in item["connections"]}
    assert (ways["whatsapp"]["state"], ways["whatsapp"]["since"]) == ("off", None)
    assert ways["signal"]["state"] == "unknown", "one with no record is still not known"


async def test_the_newest_message_of_a_platform_is_found_over_all_its_rooms(door: Door) -> None:
    async def write(platform: str, room: str, ago: int, **more: Any) -> None:
        async with door.engine.begin() as conn:
            await conn.execute(sa.insert(MESSAGES).values(**{
                "platform": platform, "conversation_id": room, "conversation_type": "group",
                "sender_id": "+15550100", "ts": NOW_MS - ago * MINUTE, "body": "hello",
                "is_nora": 0, **more}))

    await write("signal", "one", 30)
    await write("signal", "one", 25)
    await write("signal", "two", 20)
    await write("signal", "two", 15, is_nora=1)
    await write("signal", "two", 14, hidden_at=NOW_MS)
    await write("signal", "elsewhere", 5)
    # Another platform may name a room of its own alike.
    await write("discord", "two", 10)
    reads = SqlSetupReads(door.engine)
    rooms = {"signal": {"one", "two"}, "discord": {"two"}, "whatsapp": {"one"}}
    assert await reads.last_messages(rooms) == {
        "signal": NOW_MS - 20 * MINUTE, "discord": NOW_MS - 10 * MINUTE}
    assert await reads.last_messages({"signal": frozenset()}) == {}


async def test_a_record_that_cannot_be_read_is_unavailable_and_never_off(door: Door) -> None:
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE source_health_stretch CASCADE"))
    found = await door.get("unitadmin")
    assert (found["outcome"], found["payload"]) == ("unavailable", None)


def test_an_account_that_was_signed_out_is_told_from_one_that_is_only_away() -> None:
    assert state_of(AdapterHealth("whatsapp", connected=False)) == "down"
    assert state_of(AdapterHealth("whatsapp", connected=False, signed_out=True)) == "signed_out"
