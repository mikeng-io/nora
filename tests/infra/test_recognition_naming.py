"""The dinner story: a held picture is looked at beside its reading, each unit names the members
its own references know, and the pass that looks at the item reads the names."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Sequence

import pytest

from nora.infra.sql.engine import create_sql_engine
from nora.media.domain.recognition import HeldItem
from tests.infra.recognition_world import FAMILY, FRIENDS, World, matched, policy_of
from tests.unit.face_fixtures import axis, unit


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield await World.agreed(engine)
    finally:
        await engine.dispose()


async def test_the_pass_that_looks_at_a_dinner_story_reads_who_is_in_it(world: World) -> None:
    await world.learned("ada", "bea", "cy")
    await world.post("dinner", "ada", world.picture("bea", "cy", "stranger"), kind="story_frame")

    await world.perception().tick()

    assert await world.looks("dinner") == ["found"]
    line = await world.item_line("dinner")
    assert "four people around a hotpot. Nora recognised bea and cy in this picture. At" in line


async def test_the_names_are_kept_before_the_reading_is_recorded_and_raised(
    world: World,
) -> None:
    await world.learned("ada")
    await world.post("p1", "ada", world.picture("ada"))
    perception, held = world.perception(), []
    record = perception._store.record_perception

    async def watched(**attempt: object) -> None:
        held.append((await world.sighted("p1"), len(await world.stimuli())))
        await record(**attempt)  # type: ignore[arg-type]

    perception._store.record_perception = watched  # type: ignore[method-assign]
    before = len(await world.stimuli())
    await perception.tick()
    assert held == [(["ada"], before)]
    assert len(await world.stimuli()) == before + 1


def _less(vector: Sequence[float], other: Sequence[float]) -> list[float]:
    """The vector without what it shares with a unit vector."""
    shared = math.sumprod(vector, other)
    return [a - shared * b for a, b in zip(vector, other, strict=True)]


async def test_a_possible_match_claims_nothing_and_shows_nothing(world: World) -> None:
    await world.learned("ada", "bea")
    known = [ref.face.vector for ref in await world.references.held(FRIENDS)]
    [near, *_] = [ref.face.vector for ref in await world.references.held(FRIENDS)
                  if ref.person_id == "bea"]
    # Unlike every reference, so none is nearer to the face than the one it is made from.
    aside, basis = list(axis(0)), []
    for vector in known:
        rest = list(vector)
        for held in basis:
            rest = _less(rest, held)
        basis.append(unit(rest))
        aside = _less(aside, basis[-1])
    likeness = 0.44  # Between possible (0.40) and sure (0.52).
    face = unit([likeness * a + math.sqrt(1 - likeness**2) * b
                 for a, b in zip(near, unit(aside), strict=True)])
    assert max(math.sumprod(face, vector) for vector in known) == pytest.approx(likeness)
    await world.post("p1", "cy", world.still(face))  # Only the friends hold what cy posts.
    before = world.metrics.get("nora_recognition_faces_total", answer="not_named")
    await world.perception().tick()
    assert await world.looks("p1") == ["found"]
    assert await world.sighted("p1") == []
    assert "Nora" not in await world.item_line("p1")
    after = world.metrics.get("nora_recognition_faces_total", answer="not_named")
    assert after - before == 1


async def test_two_units_name_the_same_post_from_their_own_references(world: World) -> None:
    await world.learned("ada", "bea", units=(FRIENDS,))
    await world.post("both", "ada", world.picture("ada", "bea"))
    await world.perception().tick()
    assert await world.sighted("both", FRIENDS) == ["ada", "bea"]
    assert await world.sighted("both", FAMILY) == []

    assert await world.learning().run(FAMILY) == "complete"
    assert await world.sighted("both", FAMILY) == ["ada"]


async def test_the_three_results_of_a_look_stay_apart(world: World) -> None:
    await world.learned("ada")
    await world.post("scenery", "ada", world.picture())
    await world.post("stranger", "ada", world.picture("stranger"))
    await world.perception().tick()
    world.finder.down = True
    await world.post("outage", "ada", world.picture("ada"))
    await world.perception().tick()

    assert await world.looks("scenery") == ["nothing_found"]
    assert await world.looks("stranger") == ["found"]
    assert await world.sighted("stranger") == []
    assert await world.looks("outage") == ["unavailable"]
    assert "could not check all of it for people she knows" in await world.item_line("outage")
    assert "Nora" not in await world.item_line("scenery")


async def test_an_unavailable_face_service_neither_fails_nor_repeats_the_reading(
    world: World,
) -> None:
    await world.learned("ada")
    world.finder.down = True
    await world.post("p1", "ada", world.picture("ada"))
    for _ in range(2):
        await world.perception().tick()
    assert world.metrics.get("nora_perception_total", source="social", outcome="ok") == 1
    assert await world.looks("p1") == ["unavailable"]


async def test_an_item_waits_for_its_names_and_no_longer_than_its_bounded_time(
    world: World,
) -> None:
    await world.learned("ada")
    first, slow = world.picture("ada"), world.picture("bea")
    find = world.finder.find_faces

    async def stuck(data: bytes):
        if data == slow:
            await asyncio.Event().wait()
        return await find(data)

    world.finder.find_faces = stuck  # type: ignore[method-assign]
    world.find_seconds = 0.5
    await world.post("carousel", "ada", first, slow)
    await asyncio.wait_for(world.perception().tick(), 20)

    # What was measured in time is kept; the whole is still "could not look at all of it".
    assert await world.sighted("carousel") == ["ada"]
    assert await world.looks("carousel") == ["unavailable"]
    assert "Nora recognised ada in this picture." in await world.item_line("carousel")


async def test_one_person_across_a_videos_frames_is_one_sighting(world: World) -> None:
    await world.learned("ada", "bea")
    clip = world.video(world.picture("bea"), world.picture(), world.picture("bea", "ada"))
    await world.post("clip", "ada", clip, kind="reel")
    await world.post("broken", "ada", world.video(), kind="reel")
    await world.perception().tick()
    assert await world.sighted("clip") == ["ada", "bea"]
    assert await world.looks("clip") == ["found"]
    assert await world.looks("broken") == ["unavailable"]


async def test_naming_an_item_again_writes_nothing_more(world: World) -> None:
    await world.learned("ada")
    await world.post("p1", "ada", world.picture("ada"))
    await world.perception().tick()
    item = await world.items.item("instagram", "p1")
    assert isinstance(item, HeldItem)
    await asyncio.gather(*(world.naming.name(item) for _ in range(3)))
    assert await world.sighted("p1") == ["ada"]


async def test_nothing_is_looked_at_while_recognition_is_off(world: World) -> None:
    await world.post("p1", "ada", world.picture("ada"))
    await world.perception(naming=False).tick()
    assert await world.looks("p1") == [None]
    assert world.finder.calls == []
    assert "Nora" not in await world.item_line("p1")


async def test_who_left_or_turned_it_off_is_not_matched_at_once(world: World) -> None:
    await world.learned("ada", "bea", "cy")
    await world.choices.turn_off(("cy",), set_by="cy", erasers=())  # Their references stay.
    left = world.access
    world.access = type(left)(
        file_persons=left.persons_view(),
        file_policy=policy_of({FRIENDS: ("ada", "cy"), FAMILY: ("ada", "dee")}))
    # Neither face reaches the comparison, whatever the later check would refuse.
    compared = await matched(world.references, FRIENDS)
    assert {reference.person_id for reference in compared} == {"ada"}
    await world.post("p1", "ada", world.picture("ada", "bea", "cy"))
    await world.perception().tick()
    assert await world.sighted("p1") == ["ada"]
    # Compared, somebody off who looks just like her would leave her unnamed.
    first = next(ref.face for ref in await world.references.held(FRIENDS)
                 if ref.person_id == "ada")
    await world.choices.turn_on(("cy",), set_by="cy")
    await world.references.replace(FRIENDS, "cy", [first])
    await world.choices.turn_off(("cy",), set_by="cy", erasers=())
    await world.post("p2", "ada", world.still(first.vector))
    await world.perception().tick()
    assert await world.sighted("p2") == ["ada"]
