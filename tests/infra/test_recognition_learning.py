"""Learning runs: what a complete run learns and sets right, and what a partial one leaves."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Collection
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.composition_recognition import recognition_erasers
from nora.domain.faces import FaceResult
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import (
    FACE_REFERENCE,
    FACE_WEIGHED,
    SOCIAL_ITEM,
    SOCIAL_PERCEPTION,
)
from nora.media.adapters.held_items import SqlHeldItems
from nora.media.adapters.learning_lock import LearningLock
from nora.media.adapters.learning_process import LearnApart, LearningFailedError
from nora.media.app.face_learning_run import LearningRun, RunLimits
from nora.media.app.face_naming import Named
from nora.media.app.recognition_loop import GIVE_UP_AFTER, SECOND_LOOKS, RecognitionLoop
from nora.memory import wire
from tests.builders import HONG_KONG
from tests.infra.recognition_world import (
    FAMILY,
    FRIENDS,
    World,
    learn_here,
    policy_of,
    remove,
)
from tests.unit.face_fixtures import SETTINGS, Album


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        yield await World.agreed(engine)
    finally:
        await engine.dispose()


def _people(world: World, outcome: str) -> float:
    return world.metrics.get("nora_recognition_people_total", outcome=outcome)


async def test_a_run_learns_members_and_keeps_nothing_of_anyone_else(world: World) -> None:
    await world.history("ada", "bea")
    await world.post("party", "ada", world.picture("ada", "stranger"))
    await world.history("cy", posts=3)
    await world.choices.turn_off(("bea",), set_by="bea", erasers=())
    assert await world.learning().run(FRIENDS) == "complete"

    assert await world.held() == {"ada": 15}
    assert (_people(world, "learned"), _people(world, "too_few_posts")) == (1, 1)


async def test_who_posts_many_pictures_of_no_face_is_learned_from_the_earlier_ones(
    world: World,
) -> None:
    await world.history("ada")
    await world.post("places", "ada", *(world.picture() for _ in range(80)))
    assert await world.learning().run(FRIENDS) == "complete"
    assert await world.held() == {"ada": 14}


async def test_a_reference_outlives_its_picture_and_still_counts(world: World) -> None:
    await world.learned("ada")
    for sha in list(world.blobs.blobs)[:5]:
        del world.blobs.blobs[sha]
        deleted = await world.store.now()
        await world.store.record_tombstone(sha256=sha, reason="hard_limit", deleted_at=deleted)
    assert await world.learning().run(FRIENDS) == "complete"
    assert await world.held() == {"ada": 14}


@pytest.mark.parametrize("trouble", ["service", "time", "bytes", "learning"])
async def test_a_partial_run_unlearns_nobody(world: World, trouble: str) -> None:
    await world.learned("ada", "bea")
    await world.post("both", "ada", world.picture("ada", "bea"))
    await world.perception().tick()
    before = await world.held()
    learner: Any = learn_here
    # Without her own posts a complete run would unlearn bea; here most cannot be seen.
    async with world.engine.begin() as conn:
        await conn.execute(sa.delete(FACE_REFERENCE).where(
            FACE_REFERENCE.c.person_id == "bea", FACE_REFERENCE.c.picture_sha256.not_in(
                sa.select(FACE_REFERENCE.c.picture_sha256).where(
                    FACE_REFERENCE.c.person_id == "bea").order_by(
                    FACE_REFERENCE.c.picture_sha256).limit(3))))
    before["bea"] = 3
    if trouble == "service":
        find, calls = world.finder.find_faces, iter(range(10_000))

        async def failing(data: bytes) -> FaceResult:
            if next(calls) >= 5:
                return FaceResult("unavailable", reason="failed")
            return await find(data)

        world.finder.find_faces = failing  # type: ignore[method-assign]
    elif trouble == "time":
        world.limits = RunLimits(seconds=0.0)
    elif trouble == "bytes":
        held = {ref.face.picture_sha256 for ref in await world.references.held(FRIENDS)}
        shown = {sha for item in await world.items.pictures(FRIENDS, {"bea"}, limit=500)
                 for sha in (medium.sha256 for medium in item.media)}
        for sha in shown - held:
            del world.blobs.blobs[sha]
    else:
        async def failing_learner(*_: Any, **__: Any) -> Any:
            raise LearningFailedError("generated")

        learner = failing_learner

    outcome = await world.learning(learner).run(FRIENDS)

    assert outcome == {"service": "unavailable", "time": "stopped_early", "bytes": "complete",
                       "learning": "failed"}[trouble]
    held = await world.held()
    assert held["bea"] == 3
    assert held["ada"] >= before["ada"]
    assert await world.sighted("both") == ["ada", "bea"]
    assert world.metrics.get("nora_recognition_runs_total", outcome=outcome) >= 1


async def test_a_wrong_name_is_retired_by_the_run_that_gives_the_face_to_someone_else(
    world: World,
) -> None:
    # Bea posts only pictures of a flatmate, so the flatmate's face is learned as hers.
    for n in range(14):
        await world.post(f"flat-{n}", "bea", world.picture("cy"), ago=timedelta(days=30 + n))
    await world.learning().run(FRIENDS)
    await world.post("dinner", "ada", world.picture("cy"))
    await world.perception().tick()
    assert await world.sighted("dinner") == ["bea"]

    # The flatmate begins to post, far more often, and the face is theirs.
    await world.history("cy", posts=40)
    await world.learning().run(FRIENDS)
    assert (await world.held()).keys() == {"cy"}
    assert await world.sighted("dinner") == ["cy"]
    assert "Nora recognised cy in this picture." in await world.item_line("dinner")


async def test_a_better_reference_taking_a_place_retires_nothing(world: World) -> None:
    await world.learned("ada")
    await world.post("p1", "ada", world.picture("ada"))
    await world.perception().tick()
    for n in range(30):
        await world.post(f"new-{n}", "ada", world.picture("ada"), ago=timedelta(hours=7 * n + 7))
    assert await world.learning().run(FRIENDS) == "complete"
    assert await world.held() == {"ada": 20}
    assert await world.sighted("p1") == ["ada"]
    assert await world.sighted("p1", state="retired") == []


async def test_new_references_reach_the_newest_held_items(world: World) -> None:
    await world.post("early", "ada", world.picture("bea"))
    await world.perception().tick()
    assert await world.sighted("early") == []
    await world.learned("bea")
    assert await world.sighted("early") == ["bea"]


def _loop(world: World, learning: Any = None, *, lock: Any = None) -> RecognitionLoop:
    return RecognitionLoop(
        items=world.items, naming=world.naming, learning=learning or world.learning(),
        lock=lock or LearningLock(world.engine), last_learned=world.references.last_learned,
        metrics=world.metrics, turns=world.turns, clock=lambda: world.now,
    )


async def test_leaving_deletes_a_persons_references_and_hides_their_sightings_there(
    world: World,
) -> None:
    await world.learned("ada", "bea", units=(FRIENDS, FAMILY))
    await world.post("both", "ada", world.picture("ada", "bea"))
    await world.perception().tick()
    world.access = type(world.access)(
        file_persons=world.persons,
        file_policy=policy_of({FRIENDS: ("bea", "cy"), FAMILY: ("ada", "dee")}))
    await _loop(world).tick()
    assert "ada" not in await world.held(FRIENDS)
    assert (await world.held(FAMILY))["ada"] == 14
    assert await world.sighted("both", FRIENDS) == ["bea"]
    assert await world.sighted("both", FAMILY) == ["ada"]


def _family_is_off(world: World) -> Callable[[], None]:
    """Have the policy name `FAMILY` no more; the answer puts it back."""
    policy = policy_of({FRIENDS: ("ada", "bea", "cy")})
    scope = world.engine.get_execution_options()["item_registration"].scope
    before = scope._policy, world.access
    scope._policy = policy
    world.access = type(world.access)(file_persons=world.persons, file_policy=policy)

    def _put_back() -> None:
        scope._policy, world.access = before

    return _put_back


async def test_whoever_removes_the_last_face_they_can_see_is_off_and_nothing_is_kept(
    world: World,
) -> None:
    await world.learned("ada", units=(FRIENDS, FAMILY))
    r = FACE_REFERENCE.c
    async with world.engine.begin() as conn:  # `FAMILY` has some that `FRIENDS` has not.
        [last, *others] = (await conn.scalars(sa.select(r.id).where(r.unit == FRIENDS))).all()
        await conn.execute(sa.delete(FACE_REFERENCE).where(r.id.in_(others)))
    _family_is_off(world)
    removed = await remove(world.references, "ada", last)
    assert removed is not None and removed.turned_off
    assert (await world.held(FRIENDS), await world.held(FAMILY)) == ({}, {})


async def test_a_post_that_two_units_hold_is_looked_at_only_for_the_one_that_is_on(
    world: World,
) -> None:
    await world.learned("ada", units=(FRIENDS, FAMILY))
    world.finder.down = True
    await world.post("missed", "ada", world.picture("ada"))
    await world.post("nobody", "ada", world.picture())
    await world.perception().tick()
    world.finder.down = False
    _family_is_off(world)

    async def of_family() -> list[Any]:
        async with world.engine.connect() as conn:
            weighed = await conn.execute(sa.select(FACE_WEIGHED).where(
                FACE_WEIGHED.c.unit == FAMILY).order_by(FACE_WEIGHED.c.graph_id))
            looks = await conn.execute(sa.select(SOCIAL_PERCEPTION).where(
                SOCIAL_PERCEPTION.c.units.contains([FAMILY])).order_by(SOCIAL_PERCEPTION.c.id))
            return [*weighed.tuples(), *looks.tuples()]

    before = await of_family()
    item = await world.items.item("instagram", "missed")
    assert item is not None and set(item.copies) == {FRIENDS}
    assert await world.naming.beside_reading("instagram", "nobody") == "nothing_found"
    await _loop(world, _NoLearning())._look_again()
    assert await world.sighted("missed", FRIENDS) == ["ada"]
    assert await of_family() == before


async def test_a_unit_that_is_off_keeps_what_was_learned_and_loses_only_a_post_taken_back(
    world: World,
) -> None:
    await world.learned("ada", units=(FRIENDS, FAMILY))
    await world.post("both", "ada", world.picture("ada"))
    await world.perception().tick()
    world.finder.down = True
    await world.post("missed", "ada", world.picture("ada"))
    await world.perception().tick()
    world.finder.down = False
    put_back = _family_is_off(world)
    assert (await world.items.units(), await world.items.current_units()) == (
        (FAMILY, FRIENDS), (FRIENDS,))
    runs: list[str] = []

    class Counted(LearningRun):
        async def run(self, unit: str) -> Any:
            runs.append(unit)

    learning = world.learning()
    learning.__class__ = Counted
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FAMILY, author="ada", targets=(await world.graph_id("old-ada-3", FAMILY),),
        at=await world.clock())
    world.now += timedelta(days=2)
    await _loop(world, learning).tick()

    assert runs == [FRIENDS]
    assert await world.held(FAMILY) == {"ada": 13}, "only the one from the post taken back"
    assert await world.sighted("missed") == ["ada"]
    assert await world.sighted("missed", FAMILY) == []
    assert not await world.naming.known(FAMILY), "nobody is compared with them"

    put_back()
    assert await world.naming.known(FAMILY)
    assert await world.held(FAMILY) == {"ada": 13}
    await _loop(world).tick()
    assert "ada" in await world.held(FAMILY)
    assert await world.sighted("both", FAMILY) == ["ada"]


async def test_linking_someone_who_is_off_to_an_id_already_learned_forgets_both(
    world: World,
) -> None:
    await world.learned("ada", "bea")
    await world.post("both", "ada", world.picture("ada", "bea"))
    await world.perception().tick()
    await world.choices.turn_off(("bea-old",), set_by="bea-old", erasers=recognition_erasers())
    world.access = type(world.access)(
        file_persons=replace(world.persons, _subject_aliases={"bea-old": "bea"}),
        file_policy=world.policy)

    await _loop(world).tick()

    assert "bea" not in await world.held()
    assert await world.sighted("both") == ["ada"]


async def test_a_unit_that_fails_does_not_keep_the_next_one_from_erasing(world: World) -> None:
    await world.learned("ada", units=(FRIENDS, FAMILY))
    first, last = await world.items.units()
    world.access = type(world.access)(
        file_persons=world.persons, file_policy=policy_of({FRIENDS: ("bea",), FAMILY: ("bea",)}))

    class _FirstFails(_NoLearning):
        async def forget(self, unit: str) -> None:
            if unit == first:
                raise ConnectionError
            await world.learning().forget(unit)

    await _loop(world, _FirstFails()).tick()
    assert (await world.held(first), await world.held(last)) == ({"ada": 14}, {})


async def _forgotten(world: World, item_id: str) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="ada", targets=(await world.graph_id(item_id),),
        at=await world.clock())


async def _removed(world: World, item_id: str) -> None:
    await world.store.record_state(network="instagram", item_id=item_id, state="gone")


async def _expired(world: World, item_id: str) -> None:
    async with world.engine.begin() as conn:
        await tombstone_items(conn, SOCIAL_ITEM, SOCIAL_ITEM.c.item_id == item_id)


@pytest.mark.parametrize(("end", "kept"), [(_forgotten, 13), (_removed, 13), (_expired, 14)])
async def test_a_reference_goes_with_a_post_taken_back_and_outlives_one_that_expired(
    world: World, end: Any, kept: int,
) -> None:
    await world.learned("ada")
    await end(world, "old-ada-3")
    await _loop(world, _ForgetOnly(world.learning())).tick()
    assert await world.held() == {"ada": kept}


async def _ada_is_off(among: Collection[str]) -> frozenset[str]:
    return frozenset(among) & {"ada"}


async def _nobody_can_say(among: Collection[str]) -> frozenset[str]:
    raise ConnectionError


@pytest.mark.parametrize("who", [
    {"opted_out": frozenset({"ada"})}, {"opted_out": frozenset(), "social_off": _ada_is_off},
], ids=["held in a set", "asked live"])
async def test_someone_who_opts_out_of_social_reading_is_no_longer_known_by_face(
    world: World, who: Any,
) -> None:
    await world.learned("ada", "bea")
    await world.post("both", "bea", world.picture("ada", "bea"))
    await world.perception().tick()
    assert await world.sighted("both") == ["ada", "bea"]
    world.items = SqlHeldItems(world.engine, **who)

    await _loop(world).tick()

    assert await world.held() == {"bea": 14}
    assert await world.sighted("both") == ["bea"]


async def _adas_choice_is_unreadable(among: Collection[str]) -> frozenset[str]:
    if "ada" in among:
        raise ConnectionError
    return frozenset()


async def test_one_unreadable_choice_stops_the_run_and_changes_nothing(world: World) -> None:
    await world.learned("ada", "bea")
    await world.post("dinner", "bea", world.picture("ada", "bea"))
    await world.perception().tick()
    held = await world.held()
    assert await world.sighted("dinner") == ["ada", "bea"]
    world.items = SqlHeldItems(
        world.engine, opted_out=frozenset(), social_off=_adas_choice_is_unreadable)

    assert await world.learning().run(FRIENDS) != "complete"

    assert await world.held() == held
    assert await world.sighted("dinner") == ["ada", "bea"]
    # Her new post is looked at again later, not settled as one nobody had to look at.
    await world.post("later", "ada", world.picture("ada"))
    assert await world.naming.beside_reading("instagram", "later") == "unavailable"


async def test_an_outage_of_the_choice_forgets_nobodys_face(world: World) -> None:
    await world.learned("ada")
    shown = {"instagram:old-ada-3"}
    for who, gone in ((_nobody_can_say, set()), (_ada_is_off, shown)):
        items = SqlHeldItems(world.engine, opted_out=frozenset(), social_off=who)
        assert await items.withdrawn(FRIENDS, shown) == gone


async def test_an_outage_is_looked_at_again_and_what_never_opens_is_given_up(
    world: World,
) -> None:
    await world.learned("ada")
    await world.post("broken", "ada", b"not a picture")
    world.finder.down = True
    await world.post("outage", "ada", world.picture("ada"))
    await world.perception().tick()
    world.finder.down = False
    await world.post("later", "ada", world.picture("ada"))
    await world.perception().tick()
    world.finder.down = True
    loop = _loop(world)
    await loop.tick()
    assert await world.looks("outage") == ["unavailable"], "still down: nothing new to record"

    world.finder.down = False
    await loop.tick()
    assert (await world.looks("outage"))[-1] == "found"
    assert await world.sighted("outage") == ["ada"]
    for _ in range(GIVE_UP_AFTER):
        await loop.tick()
    world.finder.calls.clear()
    await loop.tick()
    assert world.finder.calls == []


async def test_items_that_always_run_out_of_time_hold_up_no_other_second_look(
    world: World,
) -> None:
    await world.learned("ada")
    slow, find = [world.picture("ada") for _ in range(3)], world.finder.find_faces
    tried: list[bytes] = []
    down = True

    async def _finds(data: bytes) -> FaceResult:
        tried.append(data)
        if data in slow or down:
            raise TimeoutError
        return await find(data)

    world.finder.find_faces = _finds  # type: ignore[method-assign]
    for n, data in enumerate(slow):  # Newest, so they come first, and they are enough to end it.
        await world.post(f"slow-{n}", "ada", data, ago=timedelta(minutes=1))
    await world.post("behind", "ada", world.picture("ada"))
    await world.perception().tick()
    loop = _loop(world, _NoLearning())
    for _ in range(2 * GIVE_UP_AFTER):  # Three of the four are tried each time.
        await loop.tick()

    down = False
    for _ in range(2):
        await loop.tick()
    assert (await world.looks("behind"))[-1] == "found", "nothing is given up in an outage"
    for n in range(GIVE_UP_AFTER):  # While others can be looked at, each failure counts.
        down = True
        await world.post(f"next-{n}", "ada", world.picture("ada"))
        await world.perception().tick()
        down = False
        await loop.tick()
        assert (await world.looks(f"next-{n}"))[-1] == "found"
    tried.clear()
    await loop.tick()
    assert tried == [], "then they are given up"


async def test_an_item_nobody_looked_at_says_nothing_of_the_service(world: World) -> None:
    """In the other unit nobody is known, so its post is not looked at, and that is no answer that
    would make the failures of the others their own."""
    await world.post("held-up", "ada", world.picture("ada"))
    held = await world.items.item("instagram", "held-up")
    assert held is not None
    loop = _loop(world, _NoLearning())
    named = {"held-up": Named("unavailable", outage=True), "unseen": Named(None)}
    recorded: list[str] = []

    async def _unlooked(*_: Any, **__: Any) -> tuple[Any, ...]:
        return tuple(replace(held, item_id=name) for name in named)

    async def _name(item: Any) -> Named:
        return named[item.item_id]

    async def _record(item: Any, _result: Any) -> None:
        recorded.append(item.item_id)

    loop._items = SimpleNamespace(  # type: ignore[assignment]
        current_units=world.items.current_units, unlooked=_unlooked, record_look=_record)
    loop._naming = SimpleNamespace(  # type: ignore[assignment]
        name=_name, known=world.naming.known)
    await loop._look_again()
    assert (recorded, loop._failed.total()) == ([], 0)
    named["unseen"] = Named("found")
    await loop._look_again()
    assert (recorded, loop._failed["instagram:held-up"]) == (["unseen"], 1)


async def test_posts_of_a_unit_where_nobody_is_known_crowd_out_no_second_look(
    world: World,
) -> None:
    await world.learned("ada")
    await world.post("older", "ada", world.picture("ada"), ago=timedelta(hours=9))
    crowd = [f"crowd-{n}" for n in range(SECOND_LOOKS)]
    for name in crowd:
        await world.post(name, "dee", world.picture("dee"))
    for name, person in (("older", "ada"), *((name, "dee") for name in crowd)):
        await world.store.record_perception(
            network="instagram", item_id=name, person=person, units=(), origin="poll",
            outcome="nothing_found", calls=0, at=world.now, faces="unavailable")
    await _loop(world, _NoLearning()).tick()
    assert (await world.looks("older"))[-1] == "found"
    assert (await world.looks(crowd[0]))[-1] == "unavailable"


async def test_missed_items_are_found_after_a_service_that_failed_every_picture(
    world: World,
) -> None:
    await world.learned("ada")
    find = world.finder.find_faces

    async def failing(data: bytes) -> FaceResult:
        return FaceResult("unavailable", reason="timeout")

    world.finder.find_faces = failing  # type: ignore[method-assign]
    for n in range(4):
        await world.post(f"missed-{n}", "ada", world.picture("ada"))
    await world.perception().tick()
    loop = _loop(world, _NoLearning())
    await loop.tick()
    await loop.tick()

    world.finder.find_faces = find  # type: ignore[method-assign]
    await loop.tick()
    assert [(await world.looks(f"missed-{n}"))[-1] for n in range(4)] == ["found"] * 4


async def test_a_picture_that_cannot_be_measured_stops_neither_learning_nor_the_others(
    world: World,
) -> None:
    await world.history("ada", "bea")
    poison = world.picture("ada")
    await world.post("poison", "ada", poison, ago=timedelta(minutes=5))
    find = world.finder.find_faces

    async def failing(data: bytes) -> FaceResult:
        return FaceResult("unavailable", reason="failed") if data == poison else await find(data)

    world.finder.find_faces = failing  # type: ignore[method-assign]
    assert await world.learning().run(FRIENDS) == "complete"
    assert await world.held() == {"ada": 14, "bea": 14}


class _ForgetOnly:
    def __init__(self, learning: Any) -> None:
        self.forget = learning.forget

    async def run(self, unit: str) -> str:
        return "stopped_early"


class _NoLearning:
    async def run(self, unit: str) -> str:
        return "stopped_early"

    async def forget(self, unit: str) -> None: ...


async def test_an_item_too_long_to_finish_does_not_keep_the_others_waiting(world: World) -> None:
    await world.learned("ada")
    world.finder.down = True
    slow = world.picture("bea")
    await world.post("waiting", "ada", world.picture("ada"), ago=timedelta(hours=2))
    await world.post("long", "ada", world.picture("ada"), slow)
    await world.perception().tick()
    world.finder.down, world.find_seconds = False, 0.5
    find = world.finder.find_faces

    async def stuck(data: bytes) -> Any:
        if data == slow:
            await asyncio.Event().wait()
        return await find(data)

    world.finder.find_faces = stuck  # type: ignore[method-assign]
    await _loop(world, _NoLearning()).tick()
    assert (await world.looks("waiting"))[-1] == "found"


async def test_a_run_comes_daily_or_after_enough_new_items(world: World) -> None:
    runs: list[str] = []

    class Counted:
        async def run(self, unit: str) -> str:
            runs.append(unit)
            return "complete"

        async def forget(self, unit: str) -> None: ...

    await world.post("p0", "cy", world.picture("cy"))
    loop = _loop(world, Counted())
    await loop.tick()
    world.now += timedelta(hours=2)
    await loop.tick()
    assert runs == [FRIENDS], "one new item does not bring a run forward"
    world.now += timedelta(days=1)
    await loop.tick()
    assert runs == [FRIENDS] * 2

    world.now = await world.clock() - timedelta(hours=3)
    early = _loop(world, Counted())
    await early.tick()
    for n in range(20):
        await world.post(f"more-{n}", "cy", world.picture("cy"))
    await early.tick()
    assert runs == [FRIENDS] * 3, "never twice within the hour"
    world.now += timedelta(hours=2)
    await early.tick()
    assert runs == [FRIENDS] * 4


async def test_one_run_at_a_time_across_processes(world: World) -> None:
    async with LearningLock(world.engine)() as first, LearningLock(world.engine)() as second:
        assert (first, second) == (True, False)
    async with LearningLock(world.engine)() as again:
        assert again is True


async def test_learning_waits_while_an_arriving_item_is_named(world: World) -> None:
    await world.history("ada")
    with world.turns.naming():
        run = asyncio.create_task(world.learning().run(FRIENDS))
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert world.finder.calls == []
    assert await run == "complete"


async def test_learning_apart_gives_the_same_answer_and_never_outlasts_its_time() -> None:
    album = Album()
    album.posts("ada", 14, "ada")
    evidence: dict[str, Any] = {"confirmed": [], "refused": []}
    here = await learn_here(album.faces, SETTINGS, **evidence)
    assert here.references
    assert await LearnApart(timeout_seconds=60)(album.faces, SETTINGS, **evidence) == here
    with pytest.raises(LearningFailedError):
        await LearnApart(timeout_seconds=0.01)(album.faces, SETTINGS, **evidence)
