"""The public door's `management` `connections` over the record in Postgres: who is told, how each
connection stands, and what is said of one whose credential the host's own files hold."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.connecting import Connecting, kept_at_host
from nora.app.connections_api import (
    Connections,
    connections_route,
    door_connections,
    manages_credentials,
    manages_everything,
)
from nora.app.known_services import known_services
from nora.app.management_routes import who_connects
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.config_models import ProviderConfig
from nora.domain.access_contract import MANAGEMENT_ACTIONS, Action, Effect
from nora.domain.api import Caller, CallerKind
from nora.domain.identity import PlatformIdentity
from nora.domain.resource_registry import INSTANCE
from nora.infra.sql.connections import ConnectionDesk, SqlConnections
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import DEPLOY_REVISION, MESSAGES, SOURCE_HEALTH
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.music.wire import person_names
from nora.testing.statement_record import FakeStatementRecord
from tests.builders import override_config
from tests.infra.test_health_history import MINUTE
from tests.web.test_management_reach_api import ADMINS, World, _allow, _h, _seeded

PATH = "/v1/management/connections"
NOW = datetime(2026, 5, 6, 7, 30, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


@dataclass
class Door:
    client: Any
    engine: Any
    world: World
    connections: Connections

    async def items(self, person: str = "unitadmin") -> dict[str, dict[str, Any]]:
        body = await (await self.client.get(PATH, headers=_h(person))).json()
        assert body["outcome"] == "ok", body
        return {item["id"]: item for item in body["payload"]["items"]}

    async def write(self, source: str, outcome: str, *minutes_ago: int) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [
                {"source": source, "scope": "", "event": "poll", "outcome": outcome,
                 "detail": "generated-detail", "at_ms": NOW_MS - ago * MINUTE}
                for ago in minutes_ago])

    async def say(self, room: str, ago: int, kind: str = "group") -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(MESSAGES).values(
                platform="signal", conversation_id=room, conversation_type=kind,
                sender_id="+15550100", ts=NOW_MS - ago * MINUTE, body="hello", is_nora=0))


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> AsyncIterator[Door]:
    world: World = await _seeded(tmp_path)
    await world.add(_allow("unitadmin", Action.MANAGE_CREDENTIALS, INSTANCE))
    engine = create_sql_engine(clean_pg_url)
    connections = Connections(
        lambda _: known_services(example_config), world.policy,
        RecordedHealth(recorded_parts(example_config), SqlHealthHistory(engine)),
        SqlSetupReads(engine), SqlConnections(engine), person_names(world.bindings.person),
        clock=lambda: NOW)
    client = await aiohttp_client(build_public_door(
        routes=(connections_route(connections, who=who_connects(world.topology, world.authority)),),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    try:
        yield Door(client, engine, world, connections)
    finally:
        await engine.dispose()


async def test_what_the_hosts_files_hold_is_told_as_it_stands_and_can_only_be_changed_there(
    door: Door, example_config: Any,
) -> None:
    held = {example_config.llm.api_key_env: "sk-held-at-the-host"}
    registry = SimpleNamespace(states={"signal": "live"}, identities={
        "signal": PlatformIdentity("signal", "+85291234567")})
    services = known_services(example_config)
    await Connecting(
        ConnectionDesk(door.engine), services,
        lambda _used: kept_at_host(services, held, registry)).once()
    await door.write("signal", "down", 40, 39)
    await door.write("signal", "up", *range(38, -1, -1))
    await door.say("sig-north", 20)
    await door.say("+15550100", 3, kind="dm")

    items = await door.items()

    signal = items["signal"]
    assert (signal["state"], signal["since"]) == ("connected", "2026-05-06T06:52:00Z")
    assert signal["last_written_at"] == "2026-05-06T07:10:00Z"
    assert (signal["account"], signal["bound"], signal["at_host"]) == ("… 4567", True, True)
    assert signal["credential"] == {"since": None, "by": None}
    [models] = [item for item in items.values() if item["kind"] == "models"]
    assert (models["id"], models["name"]) == ("models", "models")
    assert str(urlsplit(example_config.llm.base_url).hostname) not in json.dumps(items)
    # The example names no health reading of the model, and nobody tried the key at the host.
    assert (models["state"], models["at_host"]) == ("unknown", True)
    assert items["tavily"] == {
        "id": "tavily", "kind": "search", "name": "Tavily", "way": "paste", "asks": ["key"],
        "account": None, "bound": False, "state": "not_set_up", "since": None,
        "last_written_at": None, "credential": None, "used": False, "at_host": False,
        "offers": [],
        "being_tried": False, "trying": None, "revision": "none"}
    # Nothing is offered while no key seals what would be given.
    assert not any(item["offers"] for item in items.values())
    told = json.dumps(items)
    assert "sk-held" not in told and "8529123" not in told and "generated-detail" not in told


async def test_a_door_that_began_before_the_first_model_tells_what_nora_runs_with_since(
    door: Door, example_config: Any,
) -> None:
    providers = {name: ProviderConfig(base_url=f"http://{name}.invalid/v1", api_key_env="NOBODY")
                 for name in ("one", "other")}
    cfg = override_config(example_config, {"providers": providers, "model_routes": {},
        "llm": example_config.llm.model_copy(update={
            "provider": "", "model": "", "base_url": ""})})
    connections = door_connections(
        cfg, door.engine, door.world.policy, door.connections.health, door.connections.names)

    async def used() -> list[str]:
        return [item.id for item in await connections.items(NOW, person=None, everything=True)
                if item.kind == "models" and item.used]

    for ago, provider, model in ((3, "", ""), (2, "other", "talker")):
        async with door.engine.begin() as conn:
            await conn.execute(sa.insert(DEPLOY_REVISION).values(
                started_at=NOW - timedelta(minutes=ago), manifest_status="ok",
                settings={"llm.provider": provider, "llm.model": model}))
        assert await used() == ([f"models.{provider}"] if provider else [])
    assert next(s.part for s in await connections.known() if s.id == "models.other") == "model"


async def test_what_left_the_host_is_told_so_and_a_waiting_bridge_holds_nothing(
    door: Door, example_config: Any,
) -> None:
    services, held = known_services(example_config), {example_config.llm.api_key_env: "sk"}
    registry = SimpleNamespace(states={"signal": "live"}, identities={})
    main = Connecting(
        ConnectionDesk(door.engine), services,
        lambda _used: kept_at_host(services, held, registry))
    await main.once()
    assert (await door.items())["signal"]["at_host"] is True

    registry.states["signal"] = "not_set_up"
    held.clear()
    await main.once()

    assert not any(item["at_host"] for item in (await door.items()).values())


async def test_the_door_as_it_is_built_opens_to_manage_credentials_and_to_nothing_else(
    door: Door, aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)  # everything else somebody may manage, and not this
    await world.add(_allow("members", Action.MANAGE_SETTINGS, INSTANCE))
    given = {"bindings": world.bindings, "sessions": world.sessions, "topology": world.topology,
             "authority": world.authority, "connections": door.connections}
    client = await aiohttp_client(build_public_door(
        routes=public_routes(**given),
        operations=public_operations(
            **given, statements=FakeStatementRecord(), fresh_proof_seconds=300,
            documents=SimpleNamespace()),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))

    async def _told(person: str) -> tuple[str, str]:
        read = await (await client.get(PATH, headers=_h(person))).json()
        asked = await (await client.post("/v1/management/operations", headers=_h(person), json={
            "id": str(uuid4()), "kind": "pause_connection", "subject": "tavily",
            "revision": "none"})).json()
        return read["outcome"], asked["outcome"]

    for person in (*ADMINS, "members", "viewer", "bob"):
        assert await _told(person) == ("nothing_found", "denied"), person
    await world.add(_allow("viewer", Action.MANAGE_CREDENTIALS, INSTANCE))
    read, asked = await _told("viewer")
    assert read == "ok" and asked != "denied"


async def test_a_record_that_cannot_be_read_is_unavailable_and_never_not_set_up(
    door: Door,
) -> None:
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE host_connection"))
    body = await (await door.client.get(PATH, headers=_h("unitadmin"))).json()
    assert (body["outcome"], body["payload"]) == ("unavailable", None)


def test_only_the_instance_gives_the_right_and_a_first_account_takes_every_action() -> None:
    def reach(kind: str, *actions: Action) -> Any:
        return SimpleNamespace(resources=(SimpleNamespace(kind=kind, actions=actions),))

    assert manages_credentials(reach("instance", Action.MANAGE_CREDENTIALS))
    assert not manages_credentials(reach("unit", Action.MANAGE_CREDENTIALS))
    assert not manages_credentials(reach("instance", Action.MANAGE_SETTINGS))
    assert manages_everything(reach("instance", *MANAGEMENT_ACTIONS), MANAGEMENT_ACTIONS)
    for missing in MANAGEMENT_ACTIONS:
        assert not manages_everything(
            reach("instance", *(MANAGEMENT_ACTIONS - {missing})), MANAGEMENT_ACTIONS), missing


@pytest.mark.parametrize(("on_record", "denied", "held"), [
    (False, False, "everything"), (True, True, "credentials"), (True, False, "everything")])
async def test_a_first_account_takes_the_rooms_too_once_her_record_holds_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_record: bool, denied: bool, held: str,
) -> None:
    """While a file holds them nobody can be given them, so they are not asked for."""
    world: World = await _seeded(tmp_path)
    monkeypatch.setattr(type(world.topology), "record", object() if on_record else None)
    given = MANAGEMENT_ACTIONS if on_record else MANAGEMENT_ACTIONS - {Action.MANAGE_ROOMS}
    await world.add(*(_allow("carol", action, INSTANCE) for action in given))
    if denied:
        await world.add(replace(
            _allow("carol", Action.MANAGE_ROOMS, INSTANCE), effect=Effect.DENY))
    told: list[object] = []

    async def read(what: object) -> tuple[()]:
        told.append(what)
        return ()
    await who_connects(world.topology, world.authority)(Caller(CallerKind.PERSON, "carol"), read)
    assert told == [held]
