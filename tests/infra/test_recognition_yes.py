"""Whose face Nora may learn: only of somebody who said yes themselves. Every face is generated."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.composition_recognition import recognition_erasers
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import FACE_REFERENCE, FACE_WEIGHED, PERSON_CONSENT
from nora.media.domain.recognition import PersonStanding
from tests.infra.recognition_world import FRIENDS, World, learn_here, matched


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


async def _count(world: World, table: sa.Table) -> int:
    async with world.engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)) or 0)


async def _answer(world: World, person: str, state: str, set_by: str) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(PERSON_CONSENT).values(
            person_id=person, consent="recognition", state=state, set_by=set_by))


async def _run(world: World) -> set[str]:
    """One learning run, and whose posts it weighed."""
    weighed: set[str] = set()

    async def _learner(faces: Any, settings: Any, **evidence: Any) -> Any:
        weighed.update(face.poster for face in faces)
        return await learn_here(faces, settings, **evidence)

    assert await world.learning(_learner).run(FRIENDS) == "complete"
    return weighed


async def _friends(world: World) -> None:
    """The posts of three friends, of whom two are in a post of the third held already."""
    await world.post("held", "cy", world.picture("ada", "bea"))
    await world.perception().tick()
    await world.history("ada", "bea", "cy")


async def test_without_a_yes_nothing_is_gathered_stored_or_named(engine: AsyncEngine) -> None:
    world = World(engine)
    await _friends(world)
    await world.choices.turn_off(("bea",), set_by="bea", erasers=())
    assert await _run(world) == set()
    await world.post("arriving", "ada", world.picture("ada", "bea"))
    await world.perception().tick()
    assert await _run(world) == set()

    assert world.finder.calls == [], "no face was even measured"
    assert await _count(world, FACE_REFERENCE) == 0 == await _count(world, FACE_WEIGHED)
    for item in ("held", "arriving", "old-ada-0"):
        assert await world.sighted(item) == []
    assert await world.looks("arriving") == [None], "nobody looked, which is no failure"


async def test_one_yes_is_learned_from_their_posts_and_named_in_everybodys(
    engine: AsyncEngine,
) -> None:
    world = await World.agreed(engine, "ada")
    await _friends(world)
    assert await _run(world) == {"ada"}
    await world.post("arriving", "bea", world.picture("ada", "bea"))
    await world.perception().tick()

    assert await world.held() == {"ada": 14}
    for item in ("held", "arriving", "old-ada-0"):
        assert await world.sighted(item) == ["ada"]
    assert await world.sighted("old-bea-0") == []


async def test_a_no_after_a_yes_takes_everything_at_once_and_gathers_no_more(
    engine: AsyncEngine,
) -> None:
    world = await World.agreed(engine, "ada", "bea")
    await _friends(world)
    assert await _run(world) == {"ada", "bea"}
    assert await world.sighted("held") == ["ada", "bea"]

    await world.choices.turn_off(("bea",), set_by="bea", erasers=recognition_erasers())

    assert await world.held() == {"ada": 14}
    assert await world.sighted("held") == ["ada"]
    assert await _run(world) == {"ada"}
    assert await world.held() == {"ada": 14}


async def test_a_face_without_a_yes_that_fills_anothers_posts_is_kept_as_theirs(
    engine: AsyncEngine,
) -> None:
    """The known limit: to tell the two apart she would have to weigh the face of who said no."""
    world = await World.agreed(engine, "ada")
    for n in range(14):
        await world.post(f"of-bea-{n}", "ada", world.picture("bea"), ago=timedelta(days=2 + n))
        await world.store.record_perception(
            network="instagram", item_id=f"of-bea-{n}", person="ada", units=(), origin="poll",
            outcome="nothing_found", calls=0, at=world.now)
    await _run(world)
    assert await world.held() == {"ada": 14}

    await world.choices.turn_off(("bea",), set_by="bea", erasers=recognition_erasers())
    await _run(world)
    assert await world.held() == {"ada": 14}
    assert await world.sighted("of-bea-0") == ["ada"], "and never as bea"


async def test_a_no_said_while_a_run_gathers_is_no_longer_weighed_in_it(
    engine: AsyncEngine,
) -> None:
    world = await World.agreed(engine, "ada", "bea")
    await _friends(world)
    find = world.finder.find_faces

    async def _says_no(data: bytes) -> Any:
        if len(world.finder.calls) == 20:
            await world.choices.turn_off(("bea",), set_by="bea", erasers=())
        return await find(data)

    world.finder.find_faces = _says_no  # type: ignore[method-assign]
    assert await _run(world) == {"ada"}
    assert await world.held() == {"ada": 14}


async def test_a_reference_left_behind_by_somebody_without_a_yes_is_not_weighed_and_goes(
    engine: AsyncEngine,
) -> None:
    world = await World.agreed(engine, "ada", "bea")
    await _friends(world)
    await _run(world)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(PERSON_CONSENT).where(PERSON_CONSENT.c.person_id == "bea"))

    assert await _run(world) == {"ada"}
    assert {ref.person_id for ref in await matched(world.references, FRIENDS)} == {"ada"}
    await world.learning().forget(FRIENDS)
    assert await world.held() == {"ada": 14}
    assert await world.sighted("held") == ["ada"]


ADA = ("ada", "ada-old")


@pytest.mark.parametrize(("stored", "nameable"), [
    ([], False),
    ([("ada", "on", "ada")], True),
    ([("ada", "on", "operator")], True),
    ([("ada", "on", "bea")], False),
    ([("ada-old", "on", "ada-old")], True),
    ([("ada", "on", "ada-old")], True),
    ([("ada", "on", "ada"), ("ada-old", "off", "ada-old")], False),
    ([("ada", "off", "ada"), ("ada-old", "on", "ada-old")], False),
    ([("ada", "on", "ada"), ("ada-old", "off", "bea")], False),
    ([("bea", "on", "ada")], False),
])
async def test_a_yes_counts_under_any_id_and_any_no_wins(
    engine: AsyncEngine, stored: list[tuple[str, str, str]], nameable: bool,
) -> None:
    world = await World.agreed(engine, "cy")
    await world.history("cy")
    await _run(world)
    [face, *_] = [ref.face for ref in await world.references.held(FRIENDS)]

    async def _ids(person_id: str) -> tuple[str, ...]:
        return ADA if person_id in ADA else (person_id,)

    world.access.identity_ids = _ids  # type: ignore[method-assign]
    for person, state, set_by in stored:
        await _answer(world, person, state, set_by)
    [found] = (await world.references.standings(FRIENDS, {"ada"})).values()
    assert found == PersonStanding(ADA, "nameable" if nameable else "off")
    assert await world.references.replace(FRIENDS, "ada", [face]) == int(nameable)


async def test_when_somebody_cannot_be_asked_about_a_run_changes_nothing(
    engine: AsyncEngine,
) -> None:
    """Their face would otherwise be free for a friend who posts it."""
    world = await World.agreed(engine, "ada", "bea")
    await _friends(world)
    await _run(world)
    before, ids = await world.held(), world.access.identity_ids

    async def _down(person_id: str) -> Collection[str] | None:
        if person_id == "bea":
            raise RuntimeError("generated")
        return await ids(person_id)

    world.access.identity_ids = _down  # type: ignore[method-assign,assignment]
    await world.post("new", "ada", world.picture("ada"))
    assert await world.learning().run(FRIENDS) == "unavailable"
    assert await world.held() == before
