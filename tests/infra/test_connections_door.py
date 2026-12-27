"""The public door's `management` `connections` over the record in Postgres: who is told, how each
connection stands, and what is said of one whose credential the host's own files hold."""

from __future__ import annotations

import functools
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_routes
from nora.app.connecting import Connecting, kept_at_host
from nora.app.connections_api import (
    Connections,
    WhoConnects,
    connections_route,
    manages_credentials,
    manages_everything,
)
from nora.app.known_services import known_services
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.domain.access_contract import MANAGEMENT_ACTIONS
from nora.domain.identity import PlatformIdentity
from nora.infra.sql.connections import ConnectionDesk, SqlConnections
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import MESSAGES, SOURCE_HEALTH
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.music.wire import person_names
from nora.people import looks_after_primary, read_by_management
from tests.infra.test_health_history import MINUTE
from tests.web.test_management_reach_api import World, _h, _seeded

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
    """The route for whoever looks after the primary unit, as if that were the action."""
    world: World = await _seeded(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    connections = Connections(
        known_services(example_config), world.policy,
        RecordedHealth(recorded_parts(example_config), SqlHealthHistory(engine)),
        SqlSetupReads(engine), SqlConnections(engine), person_names(world.bindings.person),
        clock=lambda: NOW)
    theirs = functools.partial(
        read_by_management, topology=world.topology, authority=world.authority,
        manages=looks_after_primary)
    client = await aiohttp_client(build_public_door(
        routes=(connections_route(connections, who=WhoConnects(theirs, theirs)),),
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
    # The example names no health reading of the model, and nobody tried the key at the host.
    assert (models["state"], models["at_host"]) == ("unknown", True)
    assert items["tavily"] == {
        "id": "tavily", "kind": "search", "name": "Tavily", "way": "paste", "asks": ["key"],
        "account": None, "bound": False, "state": "not_set_up", "since": None,
        "last_written_at": None, "credential": None, "used": False, "at_host": False,
        "offers": [],
        "trying": None, "revision": "none"}
    # Nothing is offered while no key seals what would be given.
    assert not any(item["offers"] for item in items.values())
    told = json.dumps(items)
    assert "sk-held" not in told and "8529123" not in told and "generated-detail" not in told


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


async def test_nobody_else_is_told_and_until_the_action_exists_nobody_is(
    door: Door, aiohttp_client: Any,
) -> None:
    for person in ("spaceadmin", "viewer", "bob"):
        body = await (await door.client.get(PATH, headers=_h(person))).json()
        assert (body["outcome"], body["payload"]) == ("nothing_found", None), person
    world = door.world
    real = await aiohttp_client(build_public_door(
        routes=public_routes(
            bindings=world.bindings, sessions=world.sessions, topology=world.topology,
            authority=world.authority, connections=door.connections),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    body = await (await real.get(PATH, headers=_h("wsadmin"))).json()
    assert (body["outcome"], body["payload"]) == ("nothing_found", None)


async def test_a_record_that_cannot_be_read_is_unavailable_and_never_not_set_up(
    door: Door,
) -> None:
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE host_connection"))
    body = await (await door.client.get(PATH, headers=_h("unitadmin"))).json()
    assert (body["outcome"], body["payload"]) == ("unavailable", None)


def test_only_the_instance_gives_the_right_and_a_first_account_takes_every_action() -> None:
    def reach(kind: str, *actions: str) -> Any:
        return SimpleNamespace(resources=(SimpleNamespace(
            kind=kind, actions=[SimpleNamespace(value=action) for action in actions]),))

    every = ({action.value for action in MANAGEMENT_ACTIONS}
             | {"manage_credentials", "manage_settings"})
    assert manages_credentials(reach("instance", "manage_credentials"))
    assert not manages_credentials(reach("unit", "manage_credentials"))
    assert not manages_credentials(reach("instance", "manage_settings"))
    assert manages_everything(reach("instance", *every))
    for missing in every:
        assert not manages_everything(reach("instance", *(every - {missing}))), missing
