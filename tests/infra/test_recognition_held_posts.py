"""Naming the posts a unit already holds with what is known of its faces now, over as many learning
runs as it takes. Every face and picture is generated."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.composition_recognition import recognition_erasers
from nora.domain.faces import FaceResult
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import FACE_REFERENCE, FACE_WEIGHED
from nora.media.app.face_learning_run import LearningRun
from nora.memory import wire
from tests.builders import HONG_KONG
from tests.infra.recognition_world import FAMILY, FRIENDS, MEMBERS, World, policy_of, refuse

Change = Callable[[World], Awaitable[None]]


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield await World.agreed(engine)
    finally:
        await engine.dispose()


async def run(
    world: World, *, each: float = 0.0, unit: str = FRIENDS,
    first: Callable[[], Awaitable[None]] | None = None,
) -> list[str]:
    """The posts that one learning run compared, by a new process, when each takes `each` seconds;
    `first` happens as the first one begins."""
    learning: LearningRun = world.learning()
    now, compared = [0.0], []
    learning._clock = lambda: now[0]
    name = learning._naming.name

    async def _name(item: Any, **more: Any) -> Any:
        if first is not None and not compared:
            await first()
        compared.append(item.item_id)
        now[0] += each
        return await name(item, **more)

    learning._naming.name = _name  # type: ignore[method-assign]
    assert await learning.run(unit) == "complete"
    assert now[0] <= world.limits.naming_seconds
    return compared


async def backlog(world: World, count: int = 6) -> list[str]:
    """Posts of cy's that show ada, read before she was known, and ada's own; newest first."""
    for n in range(count):
        await world.post(f"held-{n}", "cy", world.picture("ada"), ago=timedelta(hours=n + 1))
    await world.history("ada")
    return [f"held-{n}" for n in range(count)] + [f"old-ada-{n}" for n in range(14)]


async def _nothing(world: World) -> None: ...


async def _something_every_day(world: World) -> None:
    """One person's refusal, of a picture nobody holds, is enough to change what is known."""
    async with world.engine.connect() as conn:
        n = await conn.scalar(sa.text("SELECT count(*) FROM face_refusal"))
    await refuse(world.references, "ada", f"{n:064x}")


@pytest.mark.parametrize("between", [_nothing, _something_every_day])
async def test_every_held_post_is_named_newest_first_over_as_many_runs_as_it_takes(
    world: World, between: Change, caplog: pytest.LogCaptureFixture,
) -> None:
    posts = await backlog(world)
    runs, waiting = [], []
    for _ in range(4):  # 600 seconds hold seven of 75 each, and none that could end later.
        with caplog.at_level(logging.INFO, logger="nora.media.recognition"):
            runs.append(await run(world, each=75.0))
        waiting += [re.fullmatch(r"recognition: held posts still waiting to be compared: (\d+)",
                                 message) for message in caplog.messages]
        caplog.clear()
        await between(world)
    assert [len(one) for one in runs[:2]] == [7, 7]
    compared = [item for one in runs for item in one]
    assert compared[:20] == posts, "each run goes on where the last one stopped"
    for item in posts:
        assert await world.sighted(item) == ["ada"]
    left = [int(line.group(1)) for line in waiting if line]
    if between is _nothing:
        assert (compared, left) == (posts, [13, 6])
    else:
        assert runs[2][-1:] + runs[3] == posts[:8], "then again, in the same order"
        assert left[0] == 13 and len(left) == len(waiting) == 4


async def test_nothing_is_named_again_until_something_changed(world: World) -> None:
    posts = await backlog(world)
    assert await run(world) == posts
    await world.post("new", "cy", world.picture("ada"))
    await world.perception().tick()
    assert await world.sighted("new") == ["ada"], "named as it arrived"
    assert await run(world) == []


async def test_what_the_run_measured_is_not_looked_at_again(world: World) -> None:
    await backlog(world)
    await world.post("video", "cy", world.video(world.picture("ada")))
    await world.post("mixed", "cy", world.picture("ada"), world.video(world.picture("cy")))
    find, looked = world.finder.find_faces, []

    async def _counted(data: bytes) -> Any:
        looked.append(data)
        return await find(data)

    world.finder.find_faces = _counted  # type: ignore[method-assign]
    await run(world)
    assert await world.sighted("video") == ["ada"] == await world.sighted("mixed")
    # 20 posts and the mixed one's picture; then the video's frame, and the mixed one whole.
    assert len(looked) == 21 + 1 + 2


async def test_a_video_without_a_face_is_not_looked_at_for_every_change(world: World) -> None:
    posts = await backlog(world)
    await world.post("scenery", "cy", world.video(world.still()))
    assert sorted(await run(world)) == sorted([*posts, "scenery"])
    await _something_every_day(world)
    assert await run(world) == posts


async def test_arriving_posts_go_before_the_ones_held(world: World) -> None:
    await backlog(world)
    waits, free = asyncio.Event(), world.turns.free
    with contextlib.ExitStack() as arriving:
        async def _one_arrives() -> None:
            arriving.enter_context(world.turns.naming())
            world.turns.free = _gives_way  # type: ignore[method-assign]

        async def _gives_way() -> None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(0):
                    return await free()
            waits.set()  # It didn't come back at once.
            await free()

        running = asyncio.create_task(run(world, first=_one_arrives))
        waiting = asyncio.create_task(waits.wait())
        # It ends without a wait if it doesn't give way.
        await asyncio.wait({running, waiting}, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        async with world.engine.connect() as conn:
            meanwhile = await conn.scalar(sa.select(sa.func.count()).select_from(FACE_WEIGHED))
    assert len(await running) == 20
    assert meanwhile == 1, "only the one already begun"


# -- whom it never names ----------------------------------------------------------------------


async def _off(world: World) -> None:
    await world.choices.turn_off(("ada",), set_by="ada", erasers=recognition_erasers())


async def _refused(world: World) -> None:
    item = await world.items.item("instagram", "held-0")
    assert item is not None
    await refuse(world.references, "ada", item.media[0].sha256)


async def _disputed(world: World) -> None:
    """She disputes the name it got, and what is known changes so that it is compared again."""
    c, e = CLAIM.c, EDGE.c
    async with world.engine.connect() as conn:
        [claim] = await conn.scalars(sa.select(c.id).join_from(CLAIM, EDGE, sa.and_(
            e.unit == c.unit, e.src_id == c.id, e.type == "cites",
        )).where(c.part == "sighting", c.state == "live", c.unit == FRIENDS,
                 e.dst_id == await world.graph_id("held-0")))
    await wire.memory_intake(world.engine, zone=HONG_KONG).dispute(
        unit=FRIENDS, author="ada", claim_id=claim, at=await world.clock())
    await _something_every_day(world)


@pytest.mark.parametrize("before", [_off, _refused])
async def test_who_is_off_or_refused_a_picture_is_not_named_on_a_held_post(
    world: World, before: Change,
) -> None:
    await backlog(world)
    await before(world)
    await world.history("bea")
    assert len(await run(world)) == 34
    assert await world.sighted("held-0") == []
    assert await world.sighted("held-1") == ([] if before is _off else ["ada"])


@pytest.mark.parametrize("after", [_off, _refused, _disputed])
async def test_a_name_taken_back_does_not_return_when_the_post_is_compared_again(
    world: World, after: Change,
) -> None:
    await backlog(world)
    await world.history("bea")
    await run(world)
    assert await world.sighted("held-0") == ["ada"]
    await after(world)
    assert "held-0" in await run(world)
    assert await world.sighted("held-0") == []


# -- what makes a post wait -------------------------------------------------------------------


async def _a_reference_goes(world: World) -> None:
    async with world.engine.begin() as conn:
        one = sa.select(FACE_REFERENCE.c.id).limit(1).scalar_subquery()
        await conn.execute(sa.delete(FACE_REFERENCE).where(FACE_REFERENCE.c.id == one))


async def _another_takes_its_place(world: World) -> None:
    async with world.engine.begin() as conn:
        one = sa.select(FACE_REFERENCE.c.id).limit(1).scalar_subquery()
        await conn.execute(sa.update(FACE_REFERENCE).where(
            FACE_REFERENCE.c.id == one).values(picture_sha256="f" * 64))


async def _another_matcher_made_them(world: World) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_REFERENCE).values(matcher="another"))


async def _one_reaches_less(world: World) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_REFERENCE).values(learned=False))


async def _another_id_is_theirs(world: World) -> None:
    world.access = type(world.access)(
        file_persons=replace(world.persons, _subject_aliases={"ada-old": "ada"}),
        file_policy=world.policy)


async def _off_and_not_erased_yet(world: World) -> None:
    await world.choices.turn_off(("ada",), set_by="ada", erasers=())


@pytest.mark.parametrize("change", [
    _something_every_day, _a_reference_goes, _another_takes_its_place,
    _another_matcher_made_them, _one_reaches_less, _another_id_is_theirs, _off_and_not_erased_yet])
async def test_whatever_a_face_is_compared_with_is_noticed_when_it_changes(
    world: World, change: Change,
) -> None:
    await world.learned("ada")
    before = await world.naming.known(FRIENDS)
    assert before == await world.naming.known(FRIENDS)
    await change(world)
    assert await world.naming.known(FRIENDS) != before
    assert "ada" not in before


async def test_a_change_during_a_run_makes_what_came_before_it_wait_again(world: World) -> None:
    posts = await backlog(world)
    await run(world, each=75.0)

    async def _changes() -> None:
        await _something_every_day(world)

    assert await run(world, each=75.0, first=_changes) == posts[7:14]
    assert await run(world, each=75.0) == posts[14:] + posts[:1], "all of the second is known"


async def test_each_unit_goes_on_by_itself(world: World) -> None:
    await world.history("ada")
    assert len(await run(world)) == 14
    assert await world.sighted("old-ada-0", FAMILY) == []
    assert len(await run(world, unit=FAMILY)) == 14
    assert await world.sighted("old-ada-0", FAMILY) == ["ada"]


async def test_a_unit_that_knows_nobody_compares_nothing(world: World) -> None:
    await world.post("one", "cy", world.video(world.picture("cy")))
    assert await run(world) == []


# -- a post that fails ------------------------------------------------------------------------


async def test_a_post_that_cannot_be_compared_lets_the_others_go_on(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posts = await backlog(world)
    broken = await world.graph_id("held-0")
    record = type(world.sightings).record

    async def _fails(self: Any, unit: str, found: Any) -> int:
        if any(seen.item == broken for seen in found):
            raise RuntimeError("generated")
        return int(await record(self, unit, found))

    monkeypatch.setattr(type(world.sightings), "record", _fails)
    assert await run(world) == posts, "one post never ends a run"
    assert [await world.sighted(item) for item in posts[:2]] == [[], ["ada"]]
    monkeypatch.undo()
    assert "held-0" in await run(world), "it still waits"
    assert await world.sighted("held-0") == ["ada"]


async def test_a_video_nobody_can_open_is_tried_once_for_each_change(world: World) -> None:
    posts = await backlog(world)
    video = world.video()
    world.frames.frames[video] = None
    await world.post("video", "cy", video)
    assert sorted(await run(world)) == sorted([*posts, "video"])
    assert await run(world) == []
    await _something_every_day(world)
    assert "video" in await run(world)


async def _outlasts_its_look(world: World, video: bytes) -> None:
    """The video is still being cut into frames when the look's time is over."""
    world.find_seconds = 0.2
    sample = world.frames.sample

    async def _slow(data: bytes) -> Any:
        if data == video:
            await asyncio.sleep(5)
        return await sample(data)

    world.frames.sample = _slow  # type: ignore[method-assign]


async def _is_answered_badly(world: World, video: bytes) -> None:
    """The service finds ada in its first frame and answers nonsense for the second."""
    find, bad = world.finder.find_faces, world.frames.frames[video][1]  # type: ignore[index]

    async def _find(data: bytes) -> FaceResult:
        return FaceResult("unavailable", reason="bad_response") if data == bad else await find(data)

    world.finder.find_faces = _find  # type: ignore[method-assign]


@pytest.mark.parametrize("fails", [_outlasts_its_look, _is_answered_badly])
async def test_one_video_that_always_fails_stops_nothing_older(
    world: World, fails: Callable[[World, bytes], Awaitable[None]],
) -> None:
    posts = await backlog(world)
    video = world.video(world.picture("ada"), world.picture("ada"))
    await world.post("video", "cy", video, ago=timedelta(minutes=90))
    await fails(world, video)
    runs = [await run(world, each=75.0) for _ in range(4)]
    assert runs[0] == [posts[0], "video", *posts[1:6]]
    assert runs[1] + runs[2] == posts[6:], "it went behind them"
    assert runs[3] == ["video"], "and still waits"
    for item in posts:
        assert await world.sighted(item) == ["ada"]


async def test_a_run_ends_after_several_failures_in_a_row_and_the_next_goes_on(
    world: World,
) -> None:
    posts = await backlog(world)
    for n in range(4):  # Two newer than held-0 and two after it.
        await world.post(f"video-{n}", "cy", world.video(world.picture("ada")),
                         ago=timedelta(minutes=50 + 7 * n))
    sample, down = world.frames.sample, [True]

    async def _sample(data: bytes) -> Any:
        if down[0]:
            raise RuntimeError("generated")
        return await sample(data)

    world.frames.sample = _sample  # type: ignore[method-assign]
    order = ["video-0", "video-1", posts[0], "video-2", "video-3", *posts[1:]]
    assert await run(world) == order, "never three in a row"
    for n in range(4, 8):
        await world.post(f"video-{n}", "cy", world.video(world.picture("ada")),
                         ago=timedelta(minutes=n))
    assert await run(world) == ["video-4", "video-5", "video-6"]
    down[0] = False
    assert await run(world) == [
        "video-7", *(f"video-{n}" for n in range(7))]
    assert await world.sighted("video-0") == ["ada"]


# -- names Nora took away herself -------------------------------------------------------------


async def _off_and_on(world: World) -> None:
    await _off(world)
    await world.choices.turn_on(("ada",), set_by="ada")


async def _leaves_and_returns(world: World) -> None:
    whole = world.access
    world.access = type(whole)(file_persons=world.persons, file_policy=policy_of(
        {**MEMBERS, FRIENDS: ("bea", "cy")}))
    await world.learning().forget(FRIENDS)
    world.access = whole


async def _a_run_retires_them_and_the_references_return(world: World) -> None:
    held = [ref.face for ref in await world.references.held(FRIENDS)]
    await world.sightings.retire_unsupported(FRIENDS, "ada", still=())
    await world.references.replace(FRIENDS, "ada", [])
    await world.references.replace(FRIENDS, "ada", held)


@pytest.mark.parametrize("lost", [
    _off_and_on, _leaves_and_returns, _a_run_retires_them_and_the_references_return])
async def test_a_name_nora_took_away_returns_with_what_she_knows(
    world: World, lost: Change,
) -> None:
    posts = await backlog(world)
    await run(world)
    known = await world.references.held(FRIENDS)
    await lost(world)
    assert [await world.sighted(item) for item in posts] == [[]] * 20
    assert await run(world) == posts
    again = await world.references.held(FRIENDS)
    assert {ref.face.picture_sha256 for ref in again} == {
        ref.face.picture_sha256 for ref in known}, "she knows the same as before"
    assert [await world.sighted(item) for item in posts] == [["ada"]] * 20
    assert await run(world) == []


@pytest.mark.parametrize("word", [_refused, _disputed])
async def test_what_a_person_said_of_a_post_outlasts_off_and_on(
    world: World, word: Change,
) -> None:
    await backlog(world)
    await run(world)
    await word(world)
    await _off_and_on(world)
    assert "held-0" in await run(world)
    assert await world.sighted("held-0") == []


async def test_a_name_taken_away_while_its_post_is_compared_returns_too(world: World) -> None:
    """The post was compared with references that were gone when its name was to be written."""
    posts = await backlog(world)
    await run(world)
    await world.post("new", "cy", world.picture("ada"), ago=timedelta(0))
    naming, item = world.naming, await world.items.item("instagram", "new")
    held = naming._references.held

    async def _then_off(unit: str) -> Any:
        found = await held(unit)
        await _off_and_on(world)
        return found

    naming._references.held = _then_off  # type: ignore[method-assign]
    assert item is not None
    await naming.name(item)
    assert await world.sighted("new") == []
    assert sorted(await run(world)) == sorted(["new", *posts])
    assert await world.sighted("new") == ["ada"]
