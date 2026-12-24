"""Rooms' names and member lists as Postgres keeps them, and who the web app says is there."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door
from nora.domain.ports import Roster
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.room_names import SqlRoomNames
from nora.infra.sql.room_roster import ROOM_ROSTER, SqlRoomRosterStore
from nora.infra.sql.schema_managed import MANAGED_ACCOUNT, MANAGED_IDENTIFIER, MANAGED_PERSON
from nora.people.adapters.management_people_api import people_route
from nora.people.adapters.member_lists import SqlMemberLists
from tests.web.test_management_people_api import _account, _people, _world
from tests.web.test_management_reach_api import (
    CHANNEL,
    FAMILY,
    GUILD,
    HALL,
    NORTH,
    SIBLING,
    _getter,
    ids_of,
)

T0 = datetime(2026, 1, 2, 3, tzinfo=UTC)
BOB, STRANGER = "+15550111", "+15550199"


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _seen(
    engine: Any, platform: str, chat: str, minute: int, *members: str, readable: bool = True,
) -> None:
    await SqlRoomRosterStore(engine).record(
        platform=platform, conversation_id=chat, observed_at=T0 + timedelta(minutes=minute),
        roster=Roster(readable, tuple(frozenset({m}) for m in members) if readable else ()))


async def _bound(engine: Any, person: str, platform: str, kind: str, value: str) -> None:
    async with engine.begin() as conn:
        account = uuid4()
        await conn.execute(sa.insert(MANAGED_PERSON).values(
            person_id=person, display_name=person.title()))
        await conn.execute(sa.insert(MANAGED_ACCOUNT).values(
            account_id=account, person_id=person, platform=platform, state="bound"))
        await conn.execute(sa.insert(MANAGED_IDENTIFIER).values(
            account_id=account, platform=platform, kind=kind, value=value))


async def test_the_newest_name_of_a_room_is_kept_and_of_each_alone(engine: Any) -> None:
    names = SqlRoomNames(engine)
    await names.record("signal", {})
    await names.record("signal", {"a": "Hikers", "b": "Family"})
    await names.record("signal", {"a": "Ridge walkers"})
    assert await names.last_seen() == {
        ("signal", "a"): "Ridge walkers", ("signal", "b"): "Family"}


async def test_a_list_is_the_last_one_read_whole_and_none_while_the_last_read_failed(
    engine: Any,
) -> None:
    await _bound(engine, "bob", "signal", "phone", BOB)
    lists = SqlMemberLists(engine)
    asked = [("signal", "north"), ("signal", "never-read")]
    await _seen(engine, "signal", "north", 1, BOB, STRANGER)
    found = await lists.newest(asked)
    assert set(found) == {("signal", "north")}
    assert found["signal", "north"].people == {"bob"}
    assert found["signal", "north"].strangers == (frozenset({STRANGER}),)
    await _seen(engine, "signal", "north", 2, STRANGER)
    assert (await lists.newest(asked))["signal", "north"].people == frozenset()
    await _seen(engine, "signal", "north", 3, readable=False)
    assert await lists.newest(asked) == {}


async def test_a_list_worked_out_from_messages_is_not_taken_for_one(engine: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(ROOM_ROSTER).values(
            platform="signal", conversation_id="north", status="ok", members=[[BOB]],
            observed_at=T0, rebuilt=True))
    assert await SqlMemberLists(engine).newest([("signal", "north")]) == {}


async def test_a_server_has_one_list_whichever_channel_it_was_read_for(engine: Any) -> None:
    await _seen(engine, "discord", f"{GUILD}/{CHANNEL}", 1, "1")
    await _seen(engine, "discord", f"{GUILD}/{SIBLING}", 2, "1", "2")
    await _seen(engine, "discord", f"{GUILD}/{CHANNEL}", 3, readable=False)
    found = await SqlMemberLists(engine).newest([("discord", GUILD)])
    assert len(found["discord", GUILD].strangers) == 2


async def test_whoever_manages_reads_who_is_there_and_who_is_only_let_in(
    engine: Any, aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _world(tmp_path)
    await _account(world, "bob", "signal", "phone", BOB)
    await _bound(engine, "bob", "signal", "phone", BOB)
    lists = SqlMemberLists(engine)

    def door(reads: Any) -> Any:
        return build_public_door(metrics=world.metrics, bindings=world.bindings,
                                 sessions=world.sessions, routes=(people_route(
                                     topology=world.topology, authority=world.authority,
                                     reads=world.reads, sessions=world.sessions,
                                     member_lists=reads),))

    rid = await ids_of(_getter(await aiohttp_client(world.door())))
    get = _getter(await aiohttp_client(door(lists)))

    async def states() -> dict[str, str]:
        items = (await get(_people(rid[FAMILY]), "unitadmin"))["payload"]["items"]
        held = next(item for item in items if item["id"] == "bob")["member_lists"]
        return {entry["resource"]: entry["state"] for entry in held}

    assert set((await states()).values()) == {"unknown"}
    # Read under another id the room answers to.
    await _seen(engine, "signal", "sig-north-other", 1, BOB, STRANGER)
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id="sig-south", observed_at=T0,
        roster=Roster(True, (frozenset({STRANGER, "0e1d2c3b-0000-4000-8000-000000000009"}),)))
    await _seen(engine, "discord", f"{GUILD}/{CHANNEL}", 1, "300000000000000003")
    found = await states()
    assert found[rid[NORTH]] == "there"
    assert set(found.values()) == {"there", "not_there", "unknown"}
    # A channel of a server that is shown itself has no list of its own.
    assert rid[HALL] not in found

    class _Down:
        async def newest(self, asked: Any) -> Any:
            raise RuntimeError("down")

    down = await _getter(await aiohttp_client(door(_Down())))(_people(rid[FAMILY]), "unitadmin")
    assert "people.member_lists" in down["from"]["failed"]
    assert {entry["state"] for item in down["payload"]["items"]
            for entry in item["member_lists"]} == {"unknown"}
