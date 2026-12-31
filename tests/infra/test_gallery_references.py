"""A person's own face references, through the public door on real Postgres: theirs and nobody
else's, and the picture each came from only while they may see it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest

from tests.infra.gallery_world import (
    FAMILY,
    FRIENDS,
    GalleryWorld,
    gallery_world,
    scopes,
    told,
)
from tests.infra.test_gallery_access import ENDS
from tests.infra.test_gallery_names import _left, _off, _off_with_the_sighting_left, _standings_down


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


def _items(body: Any) -> list[Any]:
    assert (body["outcome"], body["payload"]["complete"]) == ("ok", True), body
    return body["payload"]["items"]


async def test_a_person_reads_their_own_references_newest_first(world: GalleryWorld) -> None:
    sha = await world.post("dinner", "cy")
    await world.copies()
    await world.learn("cy", "c" * 64, sha)
    await world.learn("bea", "b" * 64)
    [picture] = await world.items()
    expired, held = _items(await world.references())
    assert set(held) == {"id", "unit", "learned_from_at", "confirmed", "small"}
    assert expired["learned_from_at"] > held["learned_from_at"]
    assert (expired["small"], held["small"]) == (None, picture["small"])
    assert (await world.bytes(held["small"]["key"]))[0] == 200
    assert {held["unit"], expired["unit"]} == {FRIENDS} and held["confirmed"] is False
    stored = {ref.id for ref in await world.world.references.held(FRIENDS)
              if ref.person_id == "cy"}
    assert {UUID(held["id"]), UUID(expired["id"])} == stored


async def test_nothing_says_that_another_has_references(world: GalleryWorld) -> None:
    nobody = told(await world.references())
    await world.learn("bea", "b" * 64)
    await world.learn("ada", "a" * 64, unit=FAMILY)
    assert told(await world.references()) == nobody
    assert _items(await world.references("ada")) == [], "learned in another unit"
    assert len(_items(await world.references("ada", FAMILY))) == 1
    unknown = await world.references("cy", "unknown-unit")
    assert unknown["outcome"] == "nothing_found"
    assert told(await world.references("cy", FAMILY)) == told(unknown)


@pytest.mark.parametrize("end", ENDS)
async def test_a_reference_shows_its_picture_only_while_that_may_be_seen(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    sha = await world.post("dinner", "ada")
    await world.copies()
    await world.learn("cy", sha)
    [before] = _items(await world.references())
    assert before["small"]
    await end(world)
    assert _items(await world.references()) == [{**before, "small": None}]


async def test_somebody_who_is_off_or_left_holds_none(world: GalleryWorld) -> None:
    nobody = told(await world.references("bea"))
    for ends in (_off, _off_with_the_sighting_left, _left):
        await world.world.choices.turn_on(("bea",), set_by="bea")
        await world.learn("bea", "b" * 64)
        assert _items(await world.references("bea"))
        await ends(world)
        assert told(await world.references("bea")) == nobody, ends.__name__


async def test_an_outage_is_never_no_references(
    world: GalleryWorld, caplog: pytest.LogCaptureFixture,
) -> None:
    sha = await world.post("dinner", "ada")
    await world.learn("cy", sha)
    world.bindings.choices_down = True
    assert (await world.references())["outcome"] == "unavailable"
    world.bindings.choices_down = False
    assert len(_items(await world.references())) == 1
    world.recognition = False
    await world.door()
    caplog.clear()
    assert (await world.references())["outcome"] == "unavailable"
    faults = [r for r in caplog.records if r.name.startswith("nora") and r.levelname == "ERROR"]
    assert not faults, "switched off is no fault"
    world.recognition = True
    _standings_down(world)
    await world.door()
    assert (await world.references())["outcome"] == "unavailable"


async def test_access_lost_while_they_are_read_releases_none(world: GalleryWorld) -> None:
    await world.learn("cy", "c" * 64)

    for last in (1, 2):  # Lost after the first answer about access, then after the second.
        async def _lose(asked: int, last: int = world.asked + last) -> None:
            world.scopes["cy"] = scopes(*([FRIENDS] if asked < last else []))

        world.on_ask = _lose
        assert (await world.references())["outcome"] != "ok", last
        world.on_ask, world.scopes["cy"] = None, scopes(FRIENDS)
    assert _items(await world.references())
