"""Who hears a name that Nora has from a face: nobody while the chat holds somebody she does not
know, or while its member list cannot be read. Every face is generated."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.domain.lineage import LiveRoom
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.engine import create_sql_engine
from nora.memory import wire
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.recognition_world import FAMILY, FRIENDS, World
from tests.infra.test_recognition_group_pictures import Rooms

NOT_HERE = "Whom Nora recognises in pictures is not told in this chat"
CHAT = f"room-{FRIENDS}"


def _a_stranger_is_there(world: World) -> None:
    world.lists.groups[CHAT] = (*world.lists.groups[CHAT], frozenset({"somebody-unregistered"}))


def _the_list_cannot_be_read(world: World) -> None:
    world.lists.fail = True


def _nobody_is_listed(world: World) -> None:
    world.lists.groups[CHAT] = ()


CASES = pytest.mark.parametrize(
    "case", [_a_stranger_is_there, _the_list_cannot_be_read, _nobody_is_listed])


@pytest.fixture
async def rooms(clean_pg_url: str) -> AsyncIterator[Rooms]:
    engine = create_sql_engine(clean_pg_url)
    try:
        world = await World.agreed(engine)
        world.access.names_in_rooms = True
        await world.learned("ada", "bea")
        yield Rooms(world)
    finally:
        await engine.dispose()


async def _dinner(world: World) -> str:
    """Ada's post showing Bea; its graph id."""
    await world.post("dinner", "ada", world.picture("bea"))
    await world.perception().tick()
    assert await world.sighted("dinner") == ["bea"]
    return await world.graph_id("dinner")


async def _post(world: World, item: str, room: ReadingRoom | None = None) -> tuple[object, object]:
    """Whom memory says a post shows, and what it says of the look, to whoever is in `room`."""
    found = await wire.retrieval(
        world.engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG,
    ).retrieve(room or world.reading(), RetrievalAnchors(graph_ids=(item,)),
               declaration("wake").bounds(await world.clock()))
    [content] = [row.content for row in found.rows if row.source == "social_item"]
    assert isinstance(content, dict)
    return content.get("sighted"), content.get("faces")


async def _searched(world: World) -> bool:
    """Whether a search for the words of a sighting finds one."""
    now = await world.clock()
    found = await wire.retrieval(
        world.engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG,
    ).search(world.reading(), RetrievalAnchors(exact_terms=("Nora recognised bea",)),
             declaration("wake").bounds(now), concerns=frozenset(), as_of=None,
             already_shown=frozenset(), now=now)
    async with world.engine.connect() as conn:
        sightings = set(await conn.scalars(
            sa.select(CLAIM.c.id).where(CLAIM.c.part == "sighting")))
    return bool(sightings & {row.graph_id for row in found.rows})


@CASES
async def test_a_picture_names_nobody_where_a_stranger_hears_it_or_nobody_knows_who_does(
    rooms: Rooms, case: Callable[[World], None],
) -> None:
    """In a closed group: whoever sent the photo of a member would read who that is."""
    world = rooms.world
    message = await rooms.send(world.picture("bea"), by="somebody-unregistered")
    empty = await rooms.send(world.picture("stranger"))
    await rooms.loop.tick()
    claim = await rooms.claim(message)
    assert "Nora recognised Bea" in await rooms.said(message)
    assert await _searched(world)

    case(world)

    for path in ("tag", "fire", "transcript_read"):
        assert await rooms.said(message, path) == f"look [image handle: {NOT_HERE}]"
    assert await rooms.said(empty) == await rooms.said(message), "it tells nothing of either"
    for one in (message, empty):
        opened = (await rooms.opened(one)) or {}
        assert (opened.get("sighted"), opened.get("faces")) == (None, "not_told")
    assert await rooms.told(claim) == ()
    assert not await _searched(world)


@CASES
async def test_a_post_names_nobody_where_a_stranger_hears_it_or_nobody_knows_who_does(
    rooms: Rooms, case: Callable[[World], None],
) -> None:
    world = rooms.world
    item = await _dinner(world)
    await world.post("empty", "ada", world.picture("stranger"))
    await world.perception().tick()
    assert (await _post(world, item))[0] == ("bea",)
    assert "Nora recognised bea" in await world.item_line("dinner")
    assert await _searched(world)

    case(world)

    assert await _post(world, item) == (None, "not_told")
    assert await _post(world, await world.graph_id("empty")) == (None, "not_told")
    line = await world.item_line("dinner")
    assert NOT_HERE in line and "bea" not in line and "could not" not in line
    assert not await _searched(world)


async def test_the_names_are_back_once_only_people_she_knows_are_there(rooms: Rooms) -> None:
    world = rooms.world
    known = world.lists.groups[CHAT]
    _a_stranger_is_there(world)
    message = await rooms.send(world.picture("bea"))
    await rooms.loop.tick()
    assert NOT_HERE in await rooms.said(message)
    world.lists.groups[CHAT] = known
    assert "Nora recognised Bea" in await rooms.said(message)


async def test_a_member_is_named_in_a_chat_of_their_unit_that_they_are_not_in(
    rooms: Rooms,
) -> None:
    """In one unit everybody knows each other."""
    world = rooms.world
    world.lists.groups[CHAT] = (frozenset({"ada"}), frozenset({"cy"}))
    message = await rooms.send(world.picture("bea"))
    await rooms.loop.tick()
    assert "Nora recognised Bea" in await rooms.said(message)
    assert ((await rooms.opened(message)) or {})["sighted"] == ("bea",)
    assert (await _post(world, await _dinner(world)))[0] == ("bea",)


async def test_who_hears_it_counts_and_not_the_room_that_a_message_is_read_from(
    rooms: Rooms,
) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    await rooms.loop.tick()
    _a_stranger_is_there(rooms.world)
    elsewhere = ("signal", f"room-{FAMILY}")
    assert "Nora recognised Bea" in await rooms.said(message, chat=elsewhere)
    assert NOT_HERE in await rooms.said(message, chat=("signal", CHAT))


async def test_a_pass_over_the_unit_reads_no_name_that_would_return_to_a_stranger(
    rooms: Rooms,
) -> None:
    """What it writes of a room's picture is told in that room; a post is from no room."""
    world = rooms.world
    unit = ReadingRoom("", "", expected_unit=FRIENDS, whole_unit=True)
    message, item = await rooms.send(world.picture("bea")), await _dinner(world)
    await rooms.loop.tick()
    assert ((await rooms.opened(message, unit)) or {})["sighted"] == ("bea",)
    _a_stranger_is_there(world)
    opened = (await rooms.opened(message, unit)) or {}
    assert (opened.get("sighted"), opened.get("faces")) == (None, "not_told")
    assert (await _post(world, item, unit))[0] == ("bea",)


async def test_a_list_read_at_the_start_of_a_turn_does_not_stand_for_who_is_there_now(
    rooms: Rooms,
) -> None:
    item = await _dinner(rooms.world)
    reading = replace(rooms.world.reading(), live=LiveRoom(frozenset({"ada", "bea", "cy"})))
    _a_stranger_is_there(rooms.world)
    assert await _post(rooms.world, item, reading) == (None, "not_told")
