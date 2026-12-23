"""Who is named in the gallery on real Postgres: only a live sighting of somebody who may be named
now, gone from the next read with what ends it, and who is told when recognition is turned off."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest

from nora.app.composition_recognition import recognition_erasers
from nora.domain.changes import Change, SharedAudience, media_changed, media_lost
from nora.domain.managed import PersonLifecycle
from nora.infra.sql.changes import ChangeListener, publish
from nora.infra.sql.engine import listen_dsn
from nora.memory import HoldingChangeAudience, posts_view, wire
from tests.infra.gallery_world import (
    FAMILY,
    FRIENDS,
    GalleryWorld,
    gallery_world,
    names,
    scopes,
    told,
)
from tests.infra.recognition_world import MEMBERS, policy_of


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def _off(world: GalleryWorld, person: str = "bea") -> None:
    await world.world.choices.turn_off((person,), set_by=person, erasers=recognition_erasers())


async def _off_with_the_sighting_left(world: GalleryWorld) -> None:
    await world.world.choices.turn_off(("bea",), set_by="bea", erasers=())


async def _left(world: GalleryWorld) -> None:
    rest = {unit: [p for p in people if p != "bea"] for unit, people in MEMBERS.items()}
    world.world.access = type(world.world.access)(
        file_persons=world.world.persons, file_policy=policy_of(rest))


async def _disputed(world: GalleryWorld) -> None:
    await wire.memory_intake(world.engine).dispute(
        unit=FRIENDS, author="bea", claim_id=await world.sighting(),
        at=await world.world.clock())


async def _sighting_forgotten(world: GalleryWorld) -> None:
    await wire.memory_intake(world.engine).forget(
        unit=FRIENDS, author="bea", targets=(await world.sighting(),),
        at=await world.world.clock())


async def _suspended(world: GalleryWorld) -> None:
    world.bindings.people["bea"] = replace(
        world.bindings.people["bea"], lifecycle=PersonLifecycle.SUSPENDED)


async def _recognition_stopped(world: GalleryWorld) -> None:
    world.recognition = False
    await world.door()


@pytest.mark.parametrize("end", [
    _off, _off_with_the_sighting_left, _left, _disputed, _sighting_forgotten, _suspended,
    _recognition_stopped,
])
async def test_a_name_is_gone_from_the_next_read_and_the_picture_stays(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    # Who posted it is still told, so they are known to the page when their name must not be.
    await world.post("dinner", "bea", shows=["bea"])
    [item] = await world.items()
    assert names(item) == ["Name of bea"]
    assert names((await world.one(item["id"]))["payload"]) == ["Name of bea"]
    assert await world.items(person="bea") == [item]
    nobody = told(await world.list(person="cy"))
    await end(world)
    assert [(i["id"], names(i)) for i in await world.items()] == [(item["id"], [])]
    assert names((await world.one(item["id"]))["payload"]) == []
    assert told(await world.list(person="bea")) == nobody, "like somebody who is in no picture"


async def test_filtering_by_somebody_who_is_off_or_unknown_answers_alike_whatever_the_page(
    world: GalleryWorld,
) -> None:
    for n in range(3):
        await world.post(f"post-{n}", shows=["bea"])
    assert (await world.list(person="bea", limit=1))["payload"]["next_cursor"]
    nobody = told(await world.list(person="cy", limit=1))
    await _off_with_the_sighting_left(world)
    for person in ("bea", "nobody-known", "dee"):
        assert told(await world.list(person=person, limit=1)) == nobody


async def test_the_person_filter_pages_over_only_their_pictures(world: GalleryWorld) -> None:
    for n in range(4):
        await world.post(f"post-{n}", ago=n + 1, shows=["bea"] if n % 2 else ["cy"])
    every = await world.items()
    first = (await world.list(person="bea", limit=1))["payload"]
    second = (await world.list(person="bea", limit=1, cursor=first["next_cursor"]))["payload"]
    assert [*first["items"], *second["items"]] == [every[1], every[3]]
    assert second["next_cursor"] is None


async def test_a_name_is_told_in_the_unit_that_recognised_it_only(world: GalleryWorld) -> None:
    await world.post("shared", "ada", shows=["ada"], unit=FAMILY)
    assert [names(i) for i in await world.items("ada", FAMILY)] == [["Name of ada"]]
    assert [names(i) for i in await world.items("ada", FRIENDS)] == [[]]


async def test_a_person_nobody_can_answer_for_is_not_named_and_the_page_says_so(
    world: GalleryWorld,
) -> None:
    await world.post("dinner", shows=["bea", "cy"])
    known = world.world.references

    class _Unreadable:
        async def standings(self, unit: str, people: Any) -> Any:
            found = await known.standings(unit, people)
            return {p: replace(s, standing="unreadable") if p == "bea" else s
                    for p, s in found.items()}

    world._standings = _Unreadable().standings
    await world.door()
    page = (await world.list())["payload"]
    assert [names(i) for i in page["items"]] == [["Name of cy"]]
    assert page["complete"] is False
    assert (await world.list(person="bea"))["outcome"] == "unavailable"


# -- who is told ------------------------------------------------------------------------------


class _Heard:
    def __init__(self) -> None:
        self.changes: asyncio.Queue[Change] = asyncio.Queue()

    def received(self, change: Change) -> None:
        self.changes.put_nowait(change)

    def missed(self) -> None:
        raise AssertionError("every notice of the feed can be read")

    def listening(self, on: bool) -> None: ...


@pytest.fixture
async def heard(clean_pg_url: str) -> AsyncIterator[_Heard]:
    receiver = _Heard()
    listener = ChangeListener(listen_dsn(clean_pg_url), receiver, health_interval=5,
                              health_timeout=15, backoff=(0.05,))
    await listener.start()
    yield receiver
    await listener.close()


async def _published(world: GalleryWorld, heard: _Heard) -> list[Change]:
    """What the gallery's feed published up to now; Postgres keeps commit order."""
    marker = media_lost("marker")
    async with world.engine.begin() as conn:
        await publish(conn, marker)
    seen = []
    while (change := await asyncio.wait_for(heard.changes.get(), 15)) != marker:
        seen.append(change)
    return [change for change in seen if change.collections == ("media",)]


async def test_turning_off_tells_only_the_units_whose_pictures_showed_the_name(
    world: GalleryWorld, heard: _Heard,
) -> None:
    await world.post("dinner", "bea", shows=["bea"])
    await world.post("home", "ada", shows=["ada"], unit=FAMILY)
    await _published(world, heard)
    await _off(world)
    assert await _published(world, heard) == [media_lost(FRIENDS)]
    await _off(world)
    assert await _published(world, heard) == [], "nothing was left to lose"
    await _off(world, "cy")
    assert await _published(world, heard) == [], "nobody ever saw that name"


async def test_turning_off_tells_nobody_when_the_picture_was_no_longer_shown(
    world: GalleryWorld, heard: _Heard,
) -> None:
    await world.post("dinner", "bea", shows=["bea"])
    await world.world.store.record_state(network="instagram", item_id="dinner", state="gone")
    await _published(world, heard)
    await _off(world)
    assert await _published(world, heard) == []


async def test_copies_made_together_are_told_once_to_each_unit_that_shows_them(
    world: GalleryWorld, heard: _Heard,
) -> None:
    for n in range(3):
        await world.post(f"post-{n}", "bea")  # Held in one unit.
    await _published(world, heard)
    await world.copies()
    assert await _published(world, heard) == [media_changed(FRIENDS)]
    await world.copies()
    assert await _published(world, heard) == [], "nothing new was made"
    await world.post("home", "ada")  # Held in two.
    await _published(world, heard)
    await world.copies()
    assert await _published(world, heard) == [media_changed(FAMILY), media_changed(FRIENDS)]


async def test_only_those_who_may_see_the_units_posts_are_told(world: GalleryWorld) -> None:
    audience = SharedAudience(HoldingChangeAudience(world.graph, world.ask), posts_view)
    for viewer, sees in (("cy", True), ("ada", True), ("dee", False), ("eve", False)):
        view = await audience.reach(viewer)
        assert view is not None and view.sees(media_lost(FRIENDS)) is sees
    before = await audience.reach("cy")
    world.scopes["cy"] = scopes()
    after = await audience.reach("cy")
    assert before is not None and after is not None
    assert after.lost_since(before) and not after.gained_since(before)
