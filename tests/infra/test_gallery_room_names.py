"""Who is in a picture that somebody sent in a group room, as the gallery tells it where the
picture is opened, and *not me* said there. Every face is generated."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.access_contract import ANYONE, Action, Effect, Statement
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import unit_address
from nora.infra.sql.cognitive_graph_schema import EDGE, MEDIA_ITEM
from nora.infra.sql.schema import FACE_REFUSAL, SOCIAL_ITEM
from nora.media.adapters.room_pictures import SqlRoomPictures
from nora.media.app.room_naming import RoomNaming
from nora.memory import wire
from nora.people import AuthorityService
from nora.testing.grant_store import FakeGrantStore
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.gallery_rooms_world import DIRECT, ROOM, RoomsWorld
from tests.infra.gallery_world import FAMILY, FRIENDS, gallery_world, names, scopes
from tests.infra.recognition_world import MEMBERS
from tests.infra.test_gallery_names import _Heard
from tests.infra.test_gallery_names import heard as heard
from tests.infra.test_gallery_rooms import _published
from tests.infra.test_gallery_rooms import _told as _change
from tests.unit.test_portal_room import allow


def managed_rooms(world: RoomsWorld) -> Any:
    """The world's managed access, which now answers for the unit's rooms too: closed ones."""
    access = world.access
    access._topology.rooms.update(
        {room_scope_id("signal", f"room-{unit}"): unit for unit in (FRIENDS, FAMILY)})
    access._topology.units.update({FRIENDS, FAMILY})
    access._topology.primary_unit = FRIENDS
    access._authority = AuthorityService(
        world.bindings, FakeStatementRecord(), FakeGrantStore(), access._topology)
    access.names_in_rooms = world.world.access.names_in_rooms = True
    return access


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[RoomsWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client, RoomsWorld) as found:
        async def _unused(person: str) -> None:
            raise AssertionError("the gallery names people by its own rule")

        access = managed_rooms(found)
        for operation, statements in enumerate((
            [allow(who, Action.VIEW, await access._topology.address_of(Scope(
                ScopeKind.ROOM, room_scope_id("signal", f"room-{unit}"))))
             for unit, people in MEMBERS.items() for who in people],
            [allow(who, Action.DIRECT, unit_address(FRIENDS)) for who in DIRECT],
        )):
            await access._authority._statements.change(
                operation_id=f"fixture-{operation}", add=statements)
        await access._authority.publish()
        found.faces = wire.SqlRoomPictureNames(
            found.engine, _unused, rooms=access.rooms_naming, social_off=access.social_off_ids,
            tells=access.tells_faces)
        await found.door()
        await found.world.learned("ada", "bea")
        yield found


async def _look(world: RoomsWorld) -> None:
    w = world.world
    await RoomNaming(
        units=w.items.units, pictures=SqlRoomPictures(w.engine, world.access.rooms_naming),
        naming=w.naming, turns=w.turns, metrics=w.metrics, clock=lambda: w.now).tick()


async def _sent(world: RoomsWorld, *who: str, **how: Any) -> str:
    """The key of a picture that shows `who`, sent just now."""
    before = {item["id"] for item in await world.items(limit=50)}
    await world.send(world.world.picture(*who), by="cy", **{"ago": 0.01, **how})
    [key] = {item["id"] for item in await world.items(limit=50)} - before
    return key


async def _told(world: RoomsWorld, key: str, viewer: str = "cy") -> tuple[Any, ...]:
    """The names on the opened picture, whether faces are sought, its marks, whether all are."""
    detail = (await world.one(key, viewer))["payload"]
    marks = (await world.marks(key, viewer))["payload"]
    assert all(mark["box"] is None and mark["state"] == "recognised" for mark in marks["items"])
    return (names(detail), detail["faces_sought"],
            [mark["person"]["name"] for mark in marks["items"]], marks["complete"])


async def test_an_opened_picture_names_whom_she_recognised_and_says_when_she_has_not_looked(
    world: RoomsWorld,
) -> None:
    key = await _sent(world, "ada", "bea", "stranger")
    assert await _told(world, key) == ([], True, [], False), "she still has to look"
    await _look(world)
    both = ["Name of ada", "Name of bea"]
    assert await _told(world, key) == (both, True, both, True)
    [item, *_] = await world.items()
    assert (item["id"], item["people"]) == (key, []), "a list does not say"
    world.scopes["dee"] = scopes(FAMILY)
    assert (await world.one(key, "dee"))["outcome"] == "nothing_found"
    assert (await world.marks(key, "dee"))["outcome"] == "nothing_found"


async def test_faces_are_not_said_to_be_sought_where_she_never_looks(world: RoomsWorld) -> None:
    direct = await _sent(world, "bea", room=DIRECT["cy"])
    before = await _sent(world, "bea", ago=24 * 4)
    await _look(world)
    for key in (direct, before):
        assert await _told(world, key) == ([], False, [], False)


async def test_a_look_that_failed_is_not_nobody(world: RoomsWorld) -> None:
    world.world.finder.down = True
    key = await _sent(world, "bea")
    await _look(world)
    assert await _told(world, key) == ([], True, [], False)


@pytest.mark.parametrize("action", [Action.VIEW, Action.SPEAK])
async def test_the_picture_of_a_room_that_was_opened_to_anyone_is_on_no_page_any_more(
    world: RoomsWorld, action: Action,
) -> None:
    key = await _sent(world, "bea")
    await _look(world)
    assert (await _told(world, key))[0] == ["Name of bea"]
    topology = world.access._topology
    address = await topology.address_of(Scope(ScopeKind.ROOM, room_scope_id(*ROOM)))
    await world.access._authority._grants.rebuild(
        await topology.registry(), [Statement(ANYONE, action, address, Effect.ALLOW)])
    assert (await world.one(key))["outcome"] == "nothing_found"
    assert (await world.marks(key))["outcome"] == "nothing_found"


async def test_not_me_takes_the_name_off_a_rooms_picture_and_tells_the_room(
    world: RoomsWorld, heard: _Heard,
) -> None:
    key = await _sent(world, "ada", "bea")
    await _look(world)
    await _published(world, heard)
    said = await world.say("bea", "refuse_name", key)
    assert (said["outcome"], said["payload"]["reason"]) == ("complete", None)
    assert await _told(world, key) == (["Name of ada"], True, ["Name of ada"], True)
    assert _change(FRIENDS, *ROOM, lost=True) in await _published(world, heard)


async def test_a_name_forgotten_in_memory_tells_the_room_also_where_no_post_is_held(
    world: RoomsWorld, heard: _Heard,
) -> None:
    key = await _sent(world, "bea")
    await _look(world)
    async with world.engine.begin() as conn:
        [claim] = await conn.scalars(sa.select(EDGE.c.src_id).where(
            EDGE.c.type == "cites", EDGE.c.dst_id.in_(sa.select(MEDIA_ITEM.c.graph_id))))
        await conn.execute(sa.delete(SOCIAL_ITEM))
    await _published(world, heard)
    await wire.memory_intake(world.engine).forget(
        unit=FRIENDS, author="bea", targets=(claim,), at=await world.world.clock())
    assert (await _told(world, key))[0] == []
    assert _change(FRIENDS, *ROOM, lost=True) in await _published(world, heard)


async def test_not_me_is_refused_for_a_picture_the_person_may_not_see(world: RoomsWorld) -> None:
    key = await _sent(world, "bea")
    world.scopes["dee"] = scopes(FAMILY)
    said = await world.say("dee", "refuse_name", key)
    assert (said["outcome"], said["payload"]["reason"]) == ("rejected", "no_such_medium")
    async with world.engine.connect() as conn:
        assert (await conn.execute(sa.select(FACE_REFUSAL))).all() == []
