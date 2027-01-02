"""What a person says of their own face, through the public door on real Postgres: *that's me*, *not
me* and a reference removed, what each leaves and what it tells. Every face and picture is
generated."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.sightings import Sighting
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.schema import (
    FACE_OPERATION,
    FACE_REFERENCE,
    FACE_REFUSAL,
    PERSON_CONSENT,
    SOCIAL_ITEM,
)
from nora.media.app.face_naming import FaceNaming
from nora.memory import wire
from tests.builders import HONG_KONG
from tests.infra.gallery_world import (
    FRIENDS,
    PEOPLE,
    GalleryWorld,
    gallery_world,
    names,
)
from tests.infra.recognition_world import learn_here
from tests.infra.test_gallery_names import _off
from tests.unit.face_fixtures import axis, blended

#: Two places in a picture of 1000 by 800.
LEFT, RIGHT = (100, 80, 200, 160), (600, 400, 200, 160)
ADA, BEA, CY = (axis(PEOPLE.index(who)) for who in ("ada", "bea", "cy"))
STRANGER = axis(50)
#: A face near cy, and not near enough to say so.
LIKE_CY = blended({PEOPLE.index("cy"): 0.44})
#: What differs between two answers however alike they are.
_OWN = ("id", "subject", "recorded_at")


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def dinner(world: GalleryWorld, *faces: Any, item: str = "dinner") -> str:
    """A post of ada's whose one picture shows `faces`, else a face of cy and a stranger's."""
    faces = faces or (CY, STRANGER)
    places = (LEFT, RIGHT, (100, 500, 200, 160))
    before = {held["id"] for held in await world.items()}
    await world.post(item, "ada", world.pictured(*zip(places, faces, strict=False)))
    [new] = {held["id"] for held in await world.items()} - before
    return str(new)


async def marks(world: GalleryWorld, key: str, viewer: str = "cy") -> list[tuple[str, Any]]:
    """The state of each mark and whom it names."""
    body = await world.marks(key, viewer)
    assert body["outcome"] == "ok", body
    return [(m["state"], m["person"] and m["person"]["id"]) for m in body["payload"]["items"]]


async def thats_me(
    world: GalleryWorld, key: str, viewer: str = "cy", *, face: int = 0, **more: Any,
) -> dict[str, Any]:
    found = (await world.marks(key, viewer))["payload"]["items"]
    return await world.say(viewer, "name_own_face", found[face]["id"], **more)


async def done(answer: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    body = await answer
    assert body["outcome"] == "complete", body
    return body["payload"]


async def rows(world: GalleryWorld, table: sa.Table, *where: Any) -> list[Any]:
    async with world.engine.connect() as conn:
        return list((await conn.execute(sa.select(table).where(*where))).mappings())


async def sightings(world: GalleryWorld, person: str = "cy") -> list[str]:
    """How each live sighting of a person is known."""
    return [row["reasoning"] for row in await rows(
        world, CLAIM, CLAIM.c.part == "sighting", CLAIM.c.state == "live",
        CLAIM.c.identities.contains([person]))]


async def name_again(world: GalleryWorld, item: str = "dinner") -> None:
    """Nora's own naming looks at the post once more."""
    held = await world.world.items.item("instagram", item)
    assert held is not None
    naming: FaceNaming = world.world.naming
    assert (await naming.name(held)).result == "found"


async def _live(world: GalleryWorld) -> str:
    [claim] = await rows(world, CLAIM, CLAIM.c.part == "sighting", CLAIM.c.state == "live")
    return claim["id"]


async def dispute(world: GalleryWorld, author: str) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).dispute(
        unit=FRIENDS, author=author, claim_id=await _live(world), at=await world.world.clock())


async def forget(world: GalleryWorld, author: str) -> None:
    await wire.memory_intake(world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author=author, targets=(await _live(world),),
        at=await world.world.clock())


# -- that's me --------------------------------------------------------------------------------


async def test_thats_me_names_them_for_everybody_and_is_confirmed_for_them(
    world: GalleryWorld,
) -> None:
    key = await dinner(world)
    operation = str(uuid4())
    said = await done(thats_me(world, key, again=operation))
    assert {k: v for k, v in said.items() if k != "recorded_at"} == {
        "id": operation, "kind": "name_own_face", "subject": said["subject"],
        "outcome": "complete", "reason": None, "turned_off": False}
    assert (await world.said("cy", operation))["payload"] == said
    assert (await world.said("ada", operation))["outcome"] == "nothing_found"

    for viewer in ("ada", "bea", "cy"):
        assert names((await world.items(viewer))[0]) == ["Name of cy"]
        assert len(await world.items(viewer, person="cy")) == 1
    assert await marks(world, key) == [("confirmed", "cy"), ("unnamed", None)]
    assert await marks(world, key, "bea") == [("recognised", "cy"), ("unnamed", None)]
    assert await sightings(world) == ["told"]
    [held] = (await world.references("cy"))["payload"]["items"]
    assert (held["unit"], held["confirmed"]) == (FRIENDS, True)
    [reference] = await rows(world, FACE_REFERENCE)
    assert reference["source"] == "instagram:dinner", "learning weighs it as the post it is from"


async def test_a_confirmed_name_shows_without_a_place_where_she_could_not_look(
    world: GalleryWorld,
) -> None:
    key = await dinner(world)
    await done(thats_me(world, key))
    world.world.finder.down = True
    assert await marks(world, key) == [("confirmed", "cy")]
    assert await marks(world, key, "bea") == [("recognised", "cy")]


async def test_a_face_said_to_be_theirs_is_named_however_like_another_it_is(
    world: GalleryWorld,
) -> None:
    like_bea = blended({PEOPLE.index("bea"): 0.44})
    key = await dinner(world, like_bea, BEA)
    await world.name("dinner", "bea")
    assert await marks(world, key) == [("unnamed", None), ("recognised", "bea")]
    await done(thats_me(world, key))
    # Now her reference is as near to that face as cy's own, so a likeness alone would name nobody.
    await world.learn("bea", "b" * 64, vector=like_bea)
    assert await marks(world, key, "ada") == [
        ("recognised", "cy"), ("unnamed", None), ("recognised", "bea")]


async def test_somebody_who_says_it_of_another_face_is_on_that_one_alone(
    world: GalleryWorld,
) -> None:
    key = await dinner(world)
    await done(thats_me(world, key))
    await done(thats_me(world, key, face=1))
    assert await marks(world, key) == [("unnamed", None), ("confirmed", "cy")]
    assert len(await rows(world, FACE_REFERENCE)) == len(await sightings(world)) == 1


async def test_a_face_everybody_is_told_is_somebody_elses_is_refused(world: GalleryWorld) -> None:
    key = await dinner(world, CY, BEA)
    await world.name("dinner", "bea")
    refused = await thats_me(world, key, face=1)
    assert (refused["outcome"], refused["payload"]["reason"]) == ("rejected", "already_named")
    await done(thats_me(world, key, "ada"))
    assert (await thats_me(world, key))["payload"]["reason"] == "already_named", "told, not found"
    assert await marks(world, key, "ada") == [("confirmed", "ada"), ("recognised", "bea")]
    assert await sightings(world) == []


async def test_somebody_who_is_off_is_refused_and_stays_off(world: GalleryWorld) -> None:
    key = await dinner(world)
    await _off(world, "cy")
    refused = await thats_me(world, key)
    assert (refused["outcome"], refused["payload"]["reason"]) == ("rejected", "recognition_off")
    assert await rows(world, FACE_REFERENCE) == [] == await sightings(world)
    [choice] = await rows(world, PERSON_CONSENT, PERSON_CONSENT.c.person_id == "cy")
    assert choice["state"] == "off"


async def test_somebody_who_never_answered_may_say_not_me_but_not_thats_me(
    world: GalleryWorld,
) -> None:
    key = await dinner(world)
    async with world.engine.begin() as conn:
        await conn.execute(sa.delete(PERSON_CONSENT).where(PERSON_CONSENT.c.person_id == "cy"))
    refused = await thats_me(world, key)
    assert (refused["outcome"], refused["payload"]["reason"]) == ("rejected", "recognition_off")
    assert await rows(world, FACE_REFERENCE) == [] == await sightings(world)
    await done(world.say("cy", "refuse_name", key))
    [kept] = await rows(world, FACE_REFUSAL)
    assert kept["person_id"] == "cy"
    assert await rows(world, PERSON_CONSENT, PERSON_CONSENT.c.person_id == "cy") == []


async def test_a_face_is_found_again_by_its_place(world: GalleryWorld) -> None:
    key = await dinner(world)
    [first, other] = [m["id"] for m in (await world.marks(key))["payload"]["items"]]
    [data] = [d for d in world.world.finder.faces if len(world.world.finder.faces[d]) == 2]
    left, right = world.world.finder.faces[data]
    world.world.finder.faces[data] = (left,)
    gone = await world.say("cy", "name_own_face", other)
    assert (gone["outcome"], gone["payload"]["reason"]) == ("rejected", "no_such_mark")
    moved = replace(left, box=(104, 78, 198, 163))
    world.world.finder.faces[data] = (right, moved)
    await done(world.say("cy", "name_own_face", first))
    assert await marks(world, key) == [("unnamed", None), ("confirmed", "cy")]


async def test_without_a_look_nothing_is_recorded_and_the_same_id_may_be_sent_again(
    world: GalleryWorld,
) -> None:
    key, operation = await dinner(world), str(uuid4())
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    world.world.finder.down = True
    body = await world.say("cy", "name_own_face", mark, again=operation)
    assert (body["outcome"], body["payload"]) == ("unavailable", None)
    assert await rows(world, FACE_OPERATION) == [] == await rows(world, FACE_REFERENCE)
    world.world.finder.down = False
    await done(world.say("cy", "name_own_face", mark, again=operation))


async def test_a_mark_without_a_place_cannot_be_claimed(world: GalleryWorld) -> None:
    await world.video("dinner", b"generated video", shows=["bea"])
    [item] = await world.items()
    [mark] = (await world.marks(item["id"]))["payload"]["items"]
    refused = await world.say("cy", "name_own_face", mark["id"])
    assert (refused["outcome"], refused["payload"]["reason"]) == ("rejected", "no_such_mark")


# -- not me -----------------------------------------------------------------------------------


async def test_not_me_takes_the_name_from_every_read(world: GalleryWorld) -> None:
    key = await dinner(world, LIKE_CY)
    await world.name("dinner", "cy")
    assert names((await world.items())[0]) == ["Name of cy"]
    said = await done(world.say("cy", "refuse_name", key))
    assert (said["reason"], said["turned_off"]) == (None, False)
    assert names((await world.items("ada"))[0]) == [] == await world.items("ada", person="cy")
    assert await sightings(world) == []
    await world.learn("cy", "c" * 64)
    assert await marks(world, key) == [("unnamed", None)], "it would be offered as maybe them"
    assert await rows(world, PERSON_CONSENT, PERSON_CONSENT.c.state == "off") == [], (
        "it never turns anybody off")


async def test_not_me_takes_the_reference_the_name_came_nearest_to_and_what_rested_on_it(
    world: GalleryWorld,
) -> None:
    key = await dinner(world)
    await world.name("dinner", "cy")
    nearest = f"{PEOPLE.index('cy') + 1:064x}"
    await world.post("other", "ada")
    await world.learn("cy", nearest, "d" * 64)
    await world.world.sightings.record(FRIENDS, [await _seen_near(world, "other", nearest)])
    assert len(await sightings(world)) == 2
    await done(world.say("cy", "refuse_name", key))
    assert [r["picture_sha256"] for r in await rows(world, FACE_REFERENCE)] == ["d" * 64]
    assert await sightings(world) == [], "the other name rested on it too"
    [refused] = await rows(world, FACE_REFUSAL)
    assert refused["picture_sha256"] not in (nearest, "d" * 64), "only that picture is refused"


async def _seen_near(world: GalleryWorld, item: str, picture: str) -> Sighting:
    return Sighting(await world.world.graph_id(item), "cy", picture, "generated")


async def test_not_me_leaves_a_reference_they_confirmed(world: GalleryWorld) -> None:
    await done(thats_me(world, await dinner(world, item="mine")))
    [own] = await rows(world, FACE_REFERENCE)
    await world.post("dinner", "cy")
    [key] = [held["id"] for held in await world.items() if not held["people"]]
    await world.world.sightings.record(
        FRIENDS, [await _seen_near(world, "dinner", own["picture_sha256"])])
    assert len(await sightings(world)) == 2
    await done(world.say("cy", "refuse_name", key))
    assert [r["id"] for r in await rows(world, FACE_REFERENCE)] == [own["id"]]
    assert await sightings(world) == ["told"]


async def test_not_me_to_a_possible_match_takes_nothing_else(world: GalleryWorld) -> None:
    key = await dinner(world, LIKE_CY)
    await world.learn("cy", "c" * 64)
    assert await marks(world, key) == [("maybe_you", "cy")]
    await done(world.say("cy", "refuse_name", key))
    assert await marks(world, key) == [("unnamed", None)]
    assert len(await rows(world, FACE_REFERENCE)) == 1


async def test_a_video_is_refused_like_a_picture(world: GalleryWorld) -> None:
    await world.video("dinner", b"generated video", shows=["cy"])
    [item] = await world.items()
    await done(world.say("cy", "refuse_name", item["id"]))
    assert names((await world.items())[0]) == []


# -- whose word stands ------------------------------------------------------------------------


async def test_the_later_word_stands_over_learning_and_naming(world: GalleryWorld) -> None:
    await world.world.history("ada", "cy")
    key = await dinner(world, *(world.world.album.photo(who) for who in ("cy", "ada")))
    learning = world.world.learning()

    async def _both() -> None:
        assert await learning.run(FRIENDS) == "complete"
        await name_again(world)

    await done(world.say("cy", "refuse_name", key))
    await _both()
    assert await marks(world, key) == [("unnamed", None), ("recognised", "ada")]
    await done(thats_me(world, key))
    await _both()
    assert await marks(world, key) == [("confirmed", "cy"), ("recognised", "ada")]
    assert await sightings(world) and "told" in await sightings(world)
    await done(world.say("cy", "refuse_name", key))
    await _both()
    assert await marks(world, key) == [("unnamed", None), ("recognised", "ada")]
    assert names((await world.items("ada"))[0]) == ["Name of ada"]


async def test_a_learning_run_keeps_the_name_when_it_gives_that_face_to_somebody_else(
    world: GalleryWorld,
) -> None:
    await world.world.history("ada")  # Every picture of hers shows one face, and cy claims one.
    key = (await world.items())[0]["id"]
    await done(thats_me(world, key))
    assert await world.world.learning().run(FRIENDS) == "complete"
    held = [r["person_id"] for r in await rows(world, FACE_REFERENCE)]
    assert held.count("ada") > 10 and held.count("cy") == 1
    assert await marks(world, key, "bea") == [("recognised", "cy")]
    assert await marks(world, key) == [("confirmed", "cy")]


async def test_what_was_said_during_a_learning_run_stands_when_it_stores(
    world: GalleryWorld,
) -> None:
    await world.world.history("ada", "cy")
    assert await world.world.learning().run(FRIENDS) == "complete"
    kept = await dinner(world, item="kept")
    refused = await dinner(world, item="refused")
    await done(thats_me(world, refused))

    async def _said_meanwhile(faces: Any, settings: Any, **evidence: Any) -> Any:
        learned = await learn_here(faces, settings, **evidence)
        await done(thats_me(world, kept))
        await done(world.say("cy", "refuse_name", refused))
        return learned

    assert await world.world.learning(_said_meanwhile).run(FRIENDS) == "complete"
    assert (await marks(world, kept))[0] == ("confirmed", "cy")
    assert (await marks(world, refused))[0] == ("unnamed", None)
    assert sum(r["confirmed"] for r in await rows(world, FACE_REFERENCE)) == 1


@pytest.mark.parametrize("take_back", [dispute, forget])
async def test_a_name_its_person_took_back_is_not_offered_or_learned_again(
    world: GalleryWorld, take_back: Callable[..., Awaitable[None]],
) -> None:
    key = await dinner(world, LIKE_CY)
    await world.name("dinner", "cy")
    await world.post("again", "ada", next(
        d for d in world.world.finder.faces if len(world.world.finder.faces[d]) == 1))
    await take_back(world, "cy")
    await world.learn("cy", "c" * 64)
    for item in await world.items():  # The same picture, in a post nobody said anything of.
        assert await marks(world, item["id"]) == [("unnamed", None)]
    [picture] = {r["media_ref"] for r in await rows(world, SOCIAL_ITEM)}
    await world.learn("cy", picture, "c" * 64)
    assert [r["picture_sha256"] for r in await rows(world, FACE_REFERENCE)] == ["c" * 64]
    assert await world.world.sightings.record(
        FRIENDS, [await _seen_near(world, "again", "c" * 64)]) == 0
    await done(thats_me(world, key))
    assert await marks(world, key) == [("confirmed", "cy")], "their later word stands"
    await take_back(world, "cy")
    await world.learn("cy", "c" * 64)
    assert await marks(world, key) == [("unnamed", None)]


async def test_a_later_not_me_of_the_same_picture_elsewhere_stands_over_thats_me(
    world: GalleryWorld,
) -> None:
    await done(thats_me(world, await dinner(world)))
    [picture] = [d for d in world.world.finder.faces if len(world.world.finder.faces[d]) == 2]
    await world.post("again", "ada", picture)
    await name_again(world, "again")
    [found] = await rows(world, CLAIM, CLAIM.c.part == "sighting", CLAIM.c.reasoning == "abduced")
    await wire.memory_intake(world.engine, zone=HONG_KONG).dispute(
        unit=FRIENDS, author="cy", claim_id=found["id"], at=await world.world.clock())
    for item in await world.items():
        assert names(item) == [], "it is one picture, in whichever post"
        assert await marks(world, item["id"]) == [("unnamed", None), ("unnamed", None)]


async def test_somebody_elses_dispute_does_not_bring_an_earlier_not_me_back(
    world: GalleryWorld,
) -> None:
    key = await dinner(world, LIKE_CY)
    await world.name("dinner", "cy")
    await dispute(world, "cy")
    await done(thats_me(world, key))
    await dispute(world, "bea")
    assert await marks(world, key) == [("maybe_you", "cy")], "in doubt, and not refused by cy"


@pytest.mark.parametrize("take_back", [dispute, forget])
async def test_somebody_elses_word_refuses_nothing_for_them(
    world: GalleryWorld, take_back: Callable[..., Awaitable[None]],
) -> None:
    key = await dinner(world, LIKE_CY)
    await world.name("dinner", "cy")
    await take_back(world, "bea")
    await world.learn("cy", "c" * 64)
    assert await marks(world, key) == [("maybe_you", "cy")]
    await world.learn("bea", "b" * 64, vector=LIKE_CY)
    assert await marks(world, key, "bea") == [("maybe_you", "bea")], "nor for whoever said it"
    assert await marks(world, key) == [("maybe_you", "cy")]
