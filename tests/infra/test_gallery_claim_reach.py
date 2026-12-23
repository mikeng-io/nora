"""How far *that's me* reaches, on real Postgres: the picture it was said of and its own person's
posts, never another member's picture of the same face. Every face and picture is generated."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.sightings import Sighting
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import FACE_REFERENCE, SOCIAL_ITEM
from nora.media.app.face_learning_run import RunLimits
from nora.media.app.marks import by_person
from nora.media.domain.face_references import LearnedFace
from nora.media.domain.faces import Learning, Reference
from nora.media.domain.gallery import MediumKey, decode_medium
from tests.infra.gallery_world import FRIENDS, GalleryWorld, gallery_world
from tests.infra.recognition_world import learn_here
from tests.infra.test_gallery_corrections import (
    BEA,
    CY,
    LEFT,
    RIGHT,
    STRANGER,
    dinner,
    done,
    marks,
    name_again,
    rows,
    thats_me,
)
from tests.infra.test_gallery_names import _off


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def posted(world: GalleryWorld, item: str, poster: str, face: Any) -> str:
    """The id of a new post by `poster`, of `face` alone, that Nora has looked at."""
    before = {held["id"] for held in await world.items()}
    await world.post(item, poster, world.pictured((LEFT, face)))
    await name_again(world, item)
    [new] = {held["id"] for held in await world.items()} - before
    return str(new)


async def _somebody_off(world: GalleryWorld) -> Any:
    await world.learn("bea", "b" * 64)
    await _off(world, "bea")
    return BEA


async def _a_stranger(world: GalleryWorld) -> Any:
    return STRANGER


@pytest.mark.parametrize("whose", [_somebody_off, _a_stranger])
async def test_a_claimed_face_is_named_only_there_and_in_the_claimers_own_posts(
    world: GalleryWorld, whose: Callable[[GalleryWorld], Awaitable[Any]],
) -> None:
    face = await whose(world)
    claimed = await dinner(world, face)
    await done(thats_me(world, claimed))
    assert await marks(world, claimed, "ada") == [("recognised", "cy")]
    assert await world.world.learning().run(FRIENDS) == "complete"
    [held] = await rows(world, FACE_REFERENCE)
    assert (held["confirmed"], held["learned"]) == (True, False)

    elsewhere = await posted(world, "elsewhere", "ada", face)
    assert await world.world.sighted("elsewhere") == []
    assert await marks(world, elsewhere, "ada") == [("unnamed", None)]
    assert await marks(world, elsewhere) == [("maybe_you", "cy")], "told to nobody else"

    late = Sighting(await world.world.graph_id("elsewhere"), "cy", held["picture_sha256"], "m")
    assert await world.world.sightings.record(FRIENDS, [late]) == 0, "compared before a run ended"

    own = await posted(world, "own", "cy", face)
    assert await marks(world, own, "ada") == [("recognised", "cy")]


async def test_what_nora_learned_herself_names_them_in_anybodys_post(world: GalleryWorld) -> None:
    await done(thats_me(world, await dinner(world)))
    await posted(world, "before", "ada", CY)
    assert await world.world.sighted("before") == []
    await world.learn("cy", "c" * 64)
    after = await posted(world, "after", "ada", CY)
    assert await marks(world, after, "ada") == [("recognised", "cy")]


async def test_everybody_is_told_a_claimed_face_only_in_the_picture_it_was_claimed_in(
    world: GalleryWorld,
) -> None:
    await world.post("two", "ada", world.pictured((LEFT, CY)), world.pictured((LEFT, CY)))
    first, second = [held["id"] for held in await world.items()]
    await done(thats_me(world, first))
    assert await marks(world, first, "ada") == [("recognised", "cy")]
    # The post names cy, and nothing but their own word says which other face is theirs.
    assert await marks(world, second, "ada") == [("unnamed", None)]
    assert await marks(world, second) == [("maybe_you", "cy")]


@pytest.mark.parametrize("kept", ["the post", "the claim"])
async def test_a_claim_reaches_the_posts_of_every_id_of_its_person(
    world: GalleryWorld, kept: str,
) -> None:
    claimed = await dinner(world)
    await done(thats_me(world, claimed))
    await world.post("former", "cy", world.pictured((LEFT, CY)))
    async with world.engine.begin() as conn:
        await conn.execute(
            sa.update(SOCIAL_ITEM).where(SOCIAL_ITEM.c.item_id == "former").values(person="cy-old")
            if kept == "the post" else sa.update(FACE_REFERENCE).values(person_id="cy-old"))
    item = await world.world.items.item("instagram", "former")
    assert item is not None
    # A claim under an id nobody knows yet is nobody's, so there is no face to look for.
    assert (await world.world.naming.name(item)).result == (
        "found" if kept == "the post" else None)
    assert await world.world.sighted("former") == [], "nobody knows yet whose id that is"
    world.world.access = type(world.world.access)(
        file_persons=replace(world.world.persons, _subject_aliases={"cy-old": "cy"}),
        file_policy=world.world.policy)
    await name_again(world, "former")
    assert await world.world.sighted("former") == ["cy"]
    key = decode_medium(claimed)
    medium = key and await world.gallery.marks._store.medium(key)
    assert medium is not None
    _, _, poster = await by_person(
        world.world.references, replace(medium, poster="cy-old"))
    assert poster == "cy", "so the marks take it for a post of cy's too"


async def test_a_claim_takes_no_reference_and_no_name_from_anybody(world: GalleryWorld) -> None:
    await world.world.history("ada", posts=22)
    assert await world.world.learning().run(FRIENDS) == "complete"
    photo = world.world.album.photo
    # Posted and not looked at, so nobody is told yet that these are ada.
    for n in range(2):
        await done(thats_me(world, await dinner(world, photo("ada"), item=f"claimed-{n}")))
    assert await world.world.learning().run(FRIENDS) == "complete"
    held = [(r["person_id"], r["confirmed"]) for r in await rows(world, FACE_REFERENCE)]
    assert (held.count(("ada", False)), held.count(("cy", True)), len(held)) == (20, 2, 22)
    [claimed, _] = [r["vector"] for r in await rows(
        world, FACE_REFERENCE, FACE_REFERENCE.c.confirmed)]
    await posted(world, "next", "bea", tuple(float(x) for x in claimed))
    assert await world.world.sighted("next") == ["ada"], "though the claim is nearer"


async def test_what_somebody_loses_is_judged_without_what_others_claimed(
    world: GalleryWorld,
) -> None:
    world.world.limits = RunLimits(naming_seconds=0)  # Learned, and not named in her own posts yet.
    await world.world.learned("ada")
    [nearest, *_] = await rows(world, FACE_REFERENCE)
    vector = tuple(float(x) for x in nearest["vector"])
    await posted(world, "party", "bea", vector)
    assert await world.world.sighted("party") == ["ada"], "it rests on that reference"
    [post] = await rows(world, SOCIAL_ITEM, SOCIAL_ITEM.c.unit == FRIENDS,
                        SOCIAL_ITEM.c.media_ref == nearest["picture_sha256"])
    await done(thats_me(world, MediumKey(post["id"], 1).encode()))

    async def _claimed_instead(faces: Any, settings: Any, **evidence: Any) -> Any:
        """The run drops that reference of ada's and bears out cy's claim on the same face."""
        learned = await learn_here(faces, settings, **evidence)
        [face] = {face for face in faces if face.picture == nearest["picture_sha256"]}
        return replace(learned, references={
            "ada": tuple(ref for ref in learned.references["ada"] if ref.face != face),
            "cy": (Reference("cy", face),)})

    assert await world.world.learning(_claimed_instead).run(FRIENDS) == "complete"
    assert await world.world.sighted("party") == ["ada"]
    assert await world.world.sighted("party", state="retired") == []


async def test_what_somebody_confirmed_takes_the_place_of_nothing_learned(
    world: GalleryWorld,
) -> None:
    await world.world.history("cy", posts=22)
    for n in range(2):
        key = await dinner(world, world.world.album.photo("cy"), item=f"mine-{n}")
        await done(thats_me(world, key))
    assert await world.world.learning().run(FRIENDS) == "complete"
    held = [r["confirmed"] for r in await rows(world, FACE_REFERENCE)]
    assert (held.count(False), held.count(True)) == (20, 2)


@pytest.mark.parametrize(("face", "named"), [(0, ["cy"]), (1, [])])
async def test_confirming_a_face_she_had_learned_narrows_nothing(
    world: GalleryWorld, face: int, named: list[str],
) -> None:
    picture = await world.post("mine", "cy", world.pictured((LEFT, CY), (RIGHT, STRANGER)))
    await world.world.references.replace(FRIENDS, "cy", [LearnedFace(
        vector=CY, matcher=world.world.finder.fingerprint, picture_sha256=picture,
        source="instagram:mine", source_at=world.world.now, quality={"index": 0})])
    [key] = [held["id"] for held in await world.items()]
    await done(thats_me(world, key, face=face))
    await posted(world, "after", "ada", (CY, STRANGER)[face])
    assert await world.world.sighted("after") == named


async def _claims(world: GalleryWorld, count: int, *, own: int) -> list[str]:
    """`count` pictures of cy in others' posts, each claimed, and `own` posts of cy's, learned."""
    world.world.limits = RunLimits(naming_seconds=0)
    await world.world.history("ada", "bea")
    await world.world.history("cy", posts=own)
    keys = []
    for n in range(count):
        data = world.pictured((LEFT, world.world.album.photo("cy")))
        await world.post(f"claimed-{n}", ("ada", "bea")[n % 2], data, ago=24 * n + 12)
        keys.append(await _key(world, f"claimed-{n}"))
        await done(thats_me(world, keys[-1]))
    assert await world.world.learning().run(FRIENDS) == "complete"
    return keys


async def _key(world: GalleryWorld, item: str) -> str:
    [post] = await rows(world, SOCIAL_ITEM, SOCIAL_ITEM.c.item_id == item,
                        SOCIAL_ITEM.c.unit == FRIENDS)
    return MediumKey(post["id"], 1).encode()


async def _expire(world: GalleryWorld, *items: str) -> None:
    async with world.engine.begin() as conn:
        await tombstone_items(conn, SOCIAL_ITEM, SOCIAL_ITEM.c.item_id.in_(items))


async def _named(world: GalleryWorld, item: str) -> list[str]:
    """Whom a new picture of cy in a post of ada's names."""
    await posted(world, item, "ada", world.world.album.photo("cy"))
    return await world.world.sighted(item)


async def test_claims_with_a_post_of_their_own_teach_her_until_they_do_not(
    world: GalleryWorld,
) -> None:
    keys = await _claims(world, 11, own=1)
    assert await _named(world, "while") == ["cy"]
    await done(world.say("cy", "refuse_name", keys[0]))
    lost = next(iter(world.world.blobs.blobs))
    kept = world.world.blobs.blobs.pop(lost)
    assert await world.world.learning().run(FRIENDS) == "complete"
    assert await _named(world, "unsure") == ["cy"], "what she could not see takes nothing away"
    world.world.blobs.blobs[lost] = kept
    assert await world.world.learning().run(FRIENDS) == "complete"
    assert await world.world.sighted("while") == [] == await _named(world, "since")
    assert await marks(world, keys[1], "ada") == [("recognised", "cy")]


async def test_claims_alone_teach_her_nobodys_face(world: GalleryWorld) -> None:
    await _claims(world, 14, own=0)
    assert await _named(world, "after") == []
    # She keeps each as one of cy's when its picture is gone, and nobody then says who posted it.
    await _expire(world, *(f"claimed-{n}" for n in range(14)))
    assert await world.world.learning().run(FRIENDS) == "complete"
    assert await _named(world, "later") == []


async def test_a_confirmed_picture_of_their_own_post_counts_as_one_when_it_expired(
    world: GalleryWorld,
) -> None:
    await _claims(world, 11, own=1)
    await done(thats_me(world, await _key(world, "old-cy-0")))
    await _expire(world, "old-cy-0")
    assert await world.world.learning().run(FRIENDS) == "complete"
    assert await _named(world, "after") == ["cy"]


async def test_a_run_bears_out_only_the_face_it_weighed(world: GalleryWorld) -> None:
    key = await dinner(world)
    await done(thats_me(world, key))

    async def _said_of_another_meanwhile(faces: Any, *_: Any, **evidence: Any) -> Learning:
        [claim] = evidence["confirmed"]
        [face] = [face for face in faces if face.key == (claim.picture, claim.index)]
        await done(thats_me(world, key, face=1))
        return Learning({"cy": (Reference("cy", face),)}, {})

    assert await world.world.learning(_said_of_another_meanwhile).run(FRIENDS) == "complete"
    [held] = await rows(world, FACE_REFERENCE)
    assert (held["quality"]["index"], held["learned"]) == (1, False)


async def test_a_run_leaves_what_another_matcher_bore_out(world: GalleryWorld) -> None:
    await done(thats_me(world, await dinner(world)))
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_REFERENCE).values(matcher="older", learned=True))
    assert await world.world.learning().run(FRIENDS) == "complete"
    [held] = await rows(world, FACE_REFERENCE)
    assert held["learned"], "its numbers cannot be compared with this one's"
