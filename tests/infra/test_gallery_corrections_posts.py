"""A post with several pictures: a name belongs to the post and a refusal to one picture of it.
Through the public door on real Postgres; every face and picture is generated."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from nora.domain.changes import media_changed, media_lost
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.schema import FACE_REFERENCE
from nora.media.adapters.face_references import SqlFaceReferences
from nora.memory import wire
from nora.memory.adapters.sightings import SightingErasure
from tests.builders import HONG_KONG
from tests.infra.gallery_world import FRIENDS, GalleryWorld, gallery_world, names
from tests.infra.test_gallery_corrections import (
    CY,
    LEFT,
    STRANGER,
    dispute,
    done,
    marks,
    name_again,
    rows,
    sightings,
    thats_me,
)
from tests.infra.test_gallery_names import _Heard, _published, heard  # noqa: F401 - a fixture


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def album(world: GalleryWorld, *faces: Any) -> list[str]:
    """A post of ada's, "dinner", with a picture for each of `faces`; None is a scenery."""
    await world.post("dinner", "ada", *(
        world.pictured(*([] if face is None else [(LEFT, face)])) for face in faces))
    return [held["id"] for held in await world.items()]


async def shown_on(world: GalleryWorld, viewer: str = "ada") -> list[str]:
    """The pictures that every read agrees show cy to `viewer`."""
    found = {held["id"] for held in await world.items(viewer) if names(held)}
    assert found == {held["id"] for held in await world.items(viewer, person="cy")}
    for held in await world.items(viewer):
        item = (await world.one(held["id"], viewer))["payload"]
        assert bool(names(item)) is (held["id"] in found)
        for down in (False, True):  # With a place, and without one where she cannot look.
            world.world.finder.down = down
            who = [person for _, person in await marks(world, held["id"], viewer)]
            world.world.finder.down = False
            assert ("cy" in who) is (held["id"] in found)
    return sorted(found)


async def test_a_refused_picture_names_nobody_when_another_of_its_post_is_theirs(
    world: GalleryWorld,
) -> None:
    first, second = await album(world, CY, CY)
    await done(world.say("cy", "refuse_name", second))
    await done(thats_me(world, first))
    assert await shown_on(world) == [first] == await shown_on(world, "cy")
    assert await marks(world, second) == [("unnamed", None)], "nor is it offered to them"
    await done(thats_me(world, second, "bea"))  # Everybody is told that it is nobody's.
    assert await marks(world, second, "ada") == [("recognised", "bea")]


async def test_not_me_keeps_the_name_on_the_picture_they_confirmed(
    world: GalleryWorld, heard: _Heard,  # noqa: F811 - the fixture
) -> None:
    first, second = await album(world, CY, CY)
    await world.learn("cy", "c" * 64)
    await name_again(world)
    await done(thats_me(world, first))
    assert await shown_on(world) == sorted([first, second])
    await _published(world, heard)
    await done(world.say("cy", "refuse_name", second))
    assert await shown_on(world) == [first]
    assert await sightings(world) == ["told"]
    assert await _published(world, heard) == [media_lost(FRIENDS)]
    await done(thats_me(world, second))
    assert await shown_on(world) == sorted([first, second])
    assert await _published(world, heard) == [media_changed(FRIENDS)], "it is named again"


async def test_a_post_is_named_again_from_a_picture_nobody_refused(world: GalleryWorld) -> None:
    first, second = await album(world, CY, CY)
    await world.learn("cy", "c" * 64)
    await name_again(world)
    await done(world.say("cy", "refuse_name", second))
    assert await shown_on(world) == [], "nobody said that the other one shows them"
    await name_again(world)
    assert await shown_on(world) == [first]
    assert len(await rows(world, FACE_REFERENCE)) == 1, "the name may be right on that one"
    await done(world.say("cy", "refuse_name", first))
    assert await rows(world, FACE_REFERENCE) == [], "it was right on none"
    await world.learn("cy", "c" * 64)
    await name_again(world)
    assert await shown_on(world) == []


async def test_the_reference_goes_with_the_last_picture_though_the_name_went_with_the_first(
    world: GalleryWorld,
) -> None:
    first, second = await album(world, CY, None)
    await world.learn("cy", "c" * 64)
    await name_again(world)
    await done(world.say("cy", "refuse_name", second))
    assert await sightings(world) == []
    assert len(await rows(world, FACE_REFERENCE)) == 1, "a scenery costs no good reference"
    await done(world.say("cy", "refuse_name", first))
    assert await rows(world, FACE_REFERENCE) == []


async def test_a_name_seen_only_on_a_picture_refused_meanwhile_is_not_written(
    world: GalleryWorld,
) -> None:
    _, second = await album(world, STRANGER, CY)
    await world.learn("cy", "c" * 64)
    naming = world.world.naming
    record = naming._sightings.record

    async def _refused_first(unit: str, found: Any) -> int:
        if unit == FRIENDS:
            assert [(seen.person_id, len(seen.seen_in)) for seen in found] == [("cy", 1)]
            await done(world.say("cy", "refuse_name", second))
        return await record(unit, found)

    naming._sightings.record = _refused_first
    held = await world.world.items.item("instagram", "dinner")
    assert held is not None
    assert (await naming.name(held)).result == "found"
    assert await sightings(world) == [] == await shown_on(world)


async def test_a_dispute_stands_for_each_picture_they_have_not_confirmed_since(
    world: GalleryWorld,
) -> None:
    first, second = await album(world, CY, CY)
    await world.name("dinner", "cy")
    await dispute(world, "cy")
    await done(thats_me(world, first))
    assert await shown_on(world) == [first]
    assert await marks(world, second) == [("unnamed", None)]


async def test_a_confirmation_taken_back_keeps_no_name_on_another_post_of_that_picture(
    world: GalleryWorld,
) -> None:
    shared, other = (world.pictured((LEFT, CY)) for _ in range(2))
    await world.post("alone", "ada", shared)
    [alone] = await world.items()
    await world.post("dinner", "ada", shared, other)
    await done(thats_me(world, alone["id"]))
    await name_again(world)  # From the face they confirmed, which this post shows too.
    [told] = await rows(world, CLAIM, CLAIM.c.reasoning == "told")
    await wire.memory_intake(world.engine, zone=HONG_KONG).dispute(
        unit=FRIENDS, author="cy", claim_id=told["id"], at=await world.world.clock())
    # The post keeps its name, on the picture beside the one they took back.
    [refused] = [held["id"] for held in await world.items() if names(held)]
    await done(world.say("cy", "refuse_name", refused))
    assert await sightings(world) == [], "Nora no longer holds that the post shows them"


async def test_a_refused_video_is_not_named_from_its_frames(world: GalleryWorld) -> None:
    world.world.frames.frames[b"generated video"] = (world.pictured((LEFT, CY)),)
    await world.post("dinner", "ada", b"generated video", world.pictured((LEFT, STRANGER)))
    await world.learn("cy", "c" * 64)
    video = (await world.items())[0]["id"]
    await done(world.say("cy", "refuse_name", video))
    await name_again(world)
    assert await sightings(world) == []


@pytest.mark.parametrize("broken", [
    (SightingErasure, "taken_back"), (SqlFaceReferences, "_refused_by")])
async def test_when_refusals_cannot_be_read_nobody_is_named(
    world: GalleryWorld, broken: tuple[type, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    [first] = await album(world, CY)
    await done(thats_me(world, first))

    async def _unread(*_: Any, **__: Any) -> Any:
        raise RuntimeError("generated")

    monkeypatch.setattr(*broken, _unread)
    for viewer in ("ada", "cy"):
        listed = (await world.list(viewer))
        assert [names(held) for held in listed["payload"]["items"]] == [[]]
        body = await world.marks(first, viewer)
        assert [mark["person"] for mark in body["payload"]["items"]] in ([], [None])
        assert (listed["from"]["complete"], body["from"]["complete"]) == (False, False)


async def test_a_dispute_that_comes_while_thats_me_is_written_is_the_later_word(
    world: GalleryWorld,
) -> None:
    [key] = await album(world, CY)
    await world.name("dinner", "cy")
    references = world.gallery.own._operations._references
    since: Callable[..., Any] = references.said_since
    late: list[asyncio.Task[None]] = []

    async def _disputed_then(*asked: Any) -> bool:
        said = await since(*asked)
        late.append(asyncio.create_task(dispute(world, "cy")))
        await asyncio.sleep(1)  # Long enough for one that need not wait.
        assert not late[0].done()
        return bool(said)

    references.said_since = _disputed_then
    async with asyncio.timeout(20):
        await done(thats_me(world, key))
        await late[0]
    assert await shown_on(world) == []
