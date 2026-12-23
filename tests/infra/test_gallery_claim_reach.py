"""How far *that's me* reaches, on real Postgres: the picture it was said of and its own person's
posts, never another member's picture of the same face. Every face and picture is generated."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.schema import FACE_REFERENCE, SOCIAL_ITEM
from nora.media.app.face_learning_run import RunLimits
from nora.media.app.marks import by_person
from nora.media.domain.gallery import MediumKey, decode_medium
from tests.infra.gallery_world import FRIENDS, GalleryWorld, gallery_world
from tests.infra.recognition_world import learn_here
from tests.infra.test_gallery_corrections import (
    BEA,
    CY,
    LEFT,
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

    elsewhere = await posted(world, "elsewhere", "ada", face)
    assert await world.world.sighted("elsewhere") == []
    assert await marks(world, elsewhere, "ada") == [("unnamed", None)]
    assert await marks(world, elsewhere) == [("maybe_you", "cy")], "told to nobody else"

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
    await name_again(world, "former")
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
    world.world.limits = RunLimits(recent_items=0)  # Learned, and not named in her own posts yet.
    await world.world.learned("ada")
    [nearest, *_] = await rows(world, FACE_REFERENCE)
    vector = tuple(float(x) for x in nearest["vector"])
    await posted(world, "party", "bea", vector)
    assert await world.world.sighted("party") == ["ada"], "it rests on that reference"
    [post] = await rows(world, SOCIAL_ITEM, SOCIAL_ITEM.c.unit == FRIENDS,
                        SOCIAL_ITEM.c.media_ref == nearest["picture_sha256"])
    await done(thats_me(world, MediumKey(post["id"], 1).encode()))

    async def _without_it(faces: Any, settings: Any, **evidence: Any) -> Any:
        learned = await learn_here(faces, settings, **evidence)
        return replace(learned, references={person: tuple(
            ref for ref in refs if ref.face.picture != nearest["picture_sha256"])
            for person, refs in learned.references.items()})

    assert await world.world.learning(_without_it).run(FRIENDS) == "complete"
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
