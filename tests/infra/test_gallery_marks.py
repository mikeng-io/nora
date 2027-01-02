"""The marks on a picture, through the public door on real Postgres: a place for every face, a name
only where everybody may know it, a possible match for one person alone, and a look that never
stands in the way. Every face and picture is generated."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from types import MappingProxyType
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.api import Caller, CallerKind, ReadRequest, decode_cursor
from nora.domain.faces import FaceResult
from nora.infra.sql.metadata import METADATA
from nora.media.app.one_look import OneLook
from nora.memory import wire
from tests.builders import HONG_KONG
from tests.infra.gallery_world import (
    FAMILY,
    FRIENDS,
    PEOPLE,
    GalleryWorld,
    gallery_world,
    logged,
    names,
    scopes,
    told,
)
from tests.infra.recognition_world import refuse
from tests.infra.test_gallery_access import ENDS, _other
from tests.infra.test_gallery_names import _left, _names_down, _off, _standings_down
from tests.unit.face_fixtures import axis, blended

#: Three places in a picture of 1000 by 800, and what a mark says of them.
LEFT, MIDDLE, RIGHT = (100, 80, 200, 160), (400, 400, 100, 80), (900, 700, 200, 200)
PLACES = [{"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2},
          {"x": 0.4, "y": 0.5, "width": 0.1, "height": 0.1},
          {"x": 0.9, "y": 0.875, "width": 0.1, "height": 0.125}]  # It reached past the edge.
ADA, BEA, CY = (axis(PEOPLE.index(who)) for who in ("ada", "bea", "cy"))
STRANGER = axis(50)


def _like(person: str, similarity: float = 0.44) -> tuple[float, ...]:
    """A face near `person` and not near enough to say so: possible begins at 0.40, sure at 0.52."""
    return blended({PEOPLE.index(person): similarity})


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


async def _dinner(world: GalleryWorld, *more: bytes, shows: tuple[str, ...] = ("ada",)) -> str:
    """A post whose first picture shows ada, bea and a stranger; the id of that picture."""
    data = world.pictured((LEFT, ADA), (MIDDLE, BEA), (RIGHT, STRANGER))
    await world.post("dinner", "ada", data, *more, shows=shows)
    return next(i["id"] for i in await world.items() if decode_cursor(i["id"])["p"] == 1)


def _said(body: Any) -> list[tuple[str, str | None]]:
    assert body["outcome"] == "ok", body
    return [(m["state"], m["person"] and m["person"]["id"]) for m in body["payload"]["items"]]


async def test_every_face_has_a_mark_in_fractions_of_the_picture(world: GalleryWorld) -> None:
    body = await world.marks(await _dinner(world))
    assert [m["box"] for m in body["payload"]["items"]] == PLACES
    assert _said(body) == [("recognised", "ada"), ("unnamed", None), ("unnamed", None)]
    assert body["payload"]["items"][0]["person"] == {"id": "ada", "name": "Name of ada"}
    assert body["payload"]["complete"] and body["payload"]["next_cursor"] is None
    assert {m["at_second"] for m in body["payload"]["items"]} == {None}


async def test_a_turned_picture_is_marked_as_it_is_shown(world: GalleryWorld) -> None:
    from PIL import Image

    turned = Image.Exif()
    turned[0x0112] = 6
    data = world.pictured((LEFT, ADA), size=(800, 1000), stored=(1000, 800), exif=turned)
    await world.post("turned", "ada", data)
    await world.copies()
    [item] = await world.items()
    full = (await world.one(item["id"]))["payload"]["full"]
    assert (full["width"], full["height"]) == (800, 1000)
    [mark] = (await world.marks(item["id"]))["payload"]["items"]
    assert mark["box"] == {"x": 0.125, "y": 0.08, "width": 0.25, "height": 0.16}
    # Measured the other way round, its places would lie elsewhere in what is shown.
    world.world.finder.sizes[data] = (1000, 800)
    body = await world.marks(item["id"])
    assert (body["payload"]["items"], body["payload"]["complete"]) == ([], False)


# -- who may read them ------------------------------------------------------------------------


async def _nowhere(world: GalleryWorld, key: str, viewer: str = "cy") -> None:
    assert told(await world.marks(key, viewer)) == told(await world.marks(_other(key), viewer))
    assert (await world.marks(key, viewer))["outcome"] == "nothing_found"


@pytest.mark.parametrize("end", ENDS)
async def test_a_picture_that_may_not_be_seen_is_marked_like_one_never_held(
    world: GalleryWorld, end: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    key = await _dinner(world)
    await world.copies()
    # One is of the unit and may view none of its rooms, one reads another unit, one reads none.
    world.scopes["bea"] = replace(
        scopes(FRIENDS), rooms=frozenset(), room_units=MappingProxyType({}))
    for viewer in ("bea", "dee", "eve"):
        await _nowhere(world, key, viewer)
    assert not world.world.finder.calls, "a look would tell by its length that it is held"
    assert _said(await world.marks(key))
    looked, find = len(world.world.finder.calls), world.world.finder.find_faces

    async def _ends(data: bytes) -> FaceResult:
        found = await find(data)
        await end(world)
        return found

    world.world.finder.find_faces = _ends  # type: ignore[method-assign]
    assert (await world.marks(key))["outcome"] == "nothing_found", "it ended during the look"
    assert len(world.world.finder.calls) == looked + 1
    await _nowhere(world, key)
    assert len(world.world.finder.calls) == looked + 1, "nobody looks at what nobody may see"


async def test_access_lost_during_the_look_releases_nothing(world: GalleryWorld) -> None:
    key = await _dinner(world)
    # Three answers about access come before a look and two after it; lost after each in turn.
    for last in range(1, 6):
        looked, start = len(world.world.finder.calls), world.asked

        async def _lose(asked: int, last: int = start + last) -> None:
            world.scopes["cy"] = scopes(*([FRIENDS] if asked < last else []))

        world.on_ask = _lose
        assert (await world.marks(key))["outcome"] != "ok", last
        assert len(world.world.finder.calls) == looked + (last > 3), last
        world.on_ask, world.scopes["cy"] = None, scopes(FRIENDS)
    assert _said(await world.marks(key))


async def test_only_a_persons_own_session_reads_marks_and_references(world: GalleryWorld) -> None:
    key = await _dinner(world)
    media, references = world.routes
    assert media.sub_collection is not None and references.query_type is not None
    assert media.callers == references.callers == {CallerKind.PERSON}, "never the operator"
    unit = references.query_type(unit=FRIENDS)
    for session, outcome in (("sess-cy", "ok"), (None, "nothing_found")):
        caller = Caller(kind=CallerKind.PERSON, person_id="cy", session_id=session)
        for read in (
            await media.sub_collection.list_handler(ReadRequest(caller=caller, item_id=key)),
            await references.list_handler(ReadRequest(caller=caller, params=unit)),
        ):
            assert read.outcome == outcome


# -- what others are told ---------------------------------------------------------------------


async def _possible(world: GalleryWorld) -> None:
    await world.learn("bea", "b" * 64, vector=_like("bea"))


async def _never_named(world: GalleryWorld) -> None:
    await world.learn("bea", "b" * 64)


async def _turned_off(world: GalleryWorld) -> None:
    await world.name("dinner", "bea")
    await _off(world)


async def _refused(world: GalleryWorld) -> None:
    await world.name("dinner", "bea")
    await world.learn("bea", "b" * 64)
    for sha in {*world.blobs.blobs, f"{PEOPLE.index('bea') + 1:064x}"}:
        await refuse(world.world.references, "bea", sha)


async def _name_disputed(world: GalleryWorld) -> None:
    await world.name("dinner", "bea")
    await wire.memory_intake(world.engine, zone=HONG_KONG).dispute(
        unit=FRIENDS, author="bea", claim_id=await world.sighting("bea"),
        at=await world.world.clock())


async def _gone_away(world: GalleryWorld) -> None:
    await world.name("dinner", "bea")
    await _left(world)


@pytest.mark.parametrize("why", [
    _possible, _never_named, _turned_off, _refused, _name_disputed, _gone_away])
async def test_nobody_else_can_tell_why_a_face_has_no_name(
    world: GalleryWorld, why: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    """The whole answer is the one given before Nora knew anything of bea. In the second picture
    her face is also like ada's, who is named there: whether bea could be compared must not move
    ada's mark either."""
    near_both = world.pictured((MIDDLE, blended({0: 0.5, 1: 0.8})))
    key = await _dinner(world)
    await world.post("lunch", "ada", near_both, ago=2, shows=["ada"])
    other = (await world.items())[-1]["id"]
    never = [told(await world.marks(k, viewer)) for k in (key, other) for viewer in ("cy", "ada")]
    assert '"recognised"' in never[2]
    await why(world)
    assert never == [
        told(await world.marks(k, viewer)) for k in (key, other) for viewer in ("cy", "ada")]


async def test_a_name_everybody_may_know_is_on_its_face(world: GalleryWorld) -> None:
    key = await _dinner(world, shows=("ada", "bea"))
    expected = [("recognised", "ada"), ("recognised", "bea"), ("unnamed", None)]
    for viewer in ("cy", "bea"):
        assert _said(await world.marks(key, viewer)) == expected


async def test_a_name_in_the_post_is_never_put_on_a_face_only_a_little_like_theirs(
    world: GalleryWorld,
) -> None:
    await world.post("dinner", "ada", world.pictured((LEFT, ADA)),
                     world.pictured((MIDDLE, _like("ada"))), shows=["ada"])
    await world.post("lunch", "ada", world.pictured((RIGHT, _like("ada"))), ago=2, shows=["ada"])
    said = {}
    for item in await world.items():
        marks = (await world.marks(item["id"]))["payload"]["items"]
        said[item["shared_at"], decode_cursor(item["id"])["p"]] = [
            (m["state"], m["box"] is not None) for m in marks]
    # Alone in its post, the picture still says that she is in it, and on no face.
    assert [said[key] for key in sorted(said)] == [
        [("unnamed", True), ("recognised", False)],
        [("recognised", True)], [("unnamed", True)]]
    second = next(i["id"] for i in await world.items() if decode_cursor(i["id"])["p"] == 2)
    assert _said(await world.marks(second, "ada")) == [("maybe_you", "ada")], "she alone is told"


async def test_a_mark_without_a_place_keeps_its_id_when_others_are_found(
    world: GalleryWorld,
) -> None:
    await world.post("dinner", "ada", world.pictured((LEFT, ADA)), shows=["ada", "bea"])
    [item] = await world.items()

    async def _bea() -> str:
        marks = (await world.marks(item["id"]))["payload"]["items"]
        [found] = [m["id"] for m in marks if m["person"]["id"] == "bea" and m["box"] is None]
        return str(found)

    looked = await _bea()
    world.world.finder.down = True
    assert await _bea() == looked


async def test_somebody_named_on_one_face_is_not_offered_another(world: GalleryWorld) -> None:
    mirror = world.pictured((LEFT, CY), (MIDDLE, _like("cy")))
    await world.post("dinner", "ada", mirror, shows=["cy"])
    [item] = await world.items()
    assert _said(await world.marks(item["id"])) == [("recognised", "cy"), ("unnamed", None)]


async def test_a_possible_match_is_shown_to_that_person_alone(world: GalleryWorld) -> None:
    data = world.pictured((LEFT, _like("cy")), (MIDDLE, _like("bea")), (RIGHT, STRANGER))
    sha = await world.post("dinner", "ada", data)
    [item] = await world.items()
    await world.learn("cy", "c" * 64)
    await world.learn("bea", "b" * 64)
    assert await world.world.naming.beside_reading("instagram", "dinner") == "found"
    assert await world.world.sighted("dinner") == [], "it is never recorded"
    unnamed = ("unnamed", None)
    assert _said(await world.marks(item["id"])) == [("maybe_you", "cy"), unnamed, unnamed]
    assert _said(await world.marks(item["id"], "bea")) == [unnamed, ("maybe_you", "bea"), unnamed]
    assert _said(await world.marks(item["id"], "ada")) == [unnamed] * 3
    assert names(item) == []
    everybody = [{**m, "state": "", "person": None}
                 for m in (await world.marks(item["id"]))["payload"]["items"]]
    assert everybody == [{**m, "state": "", "person": None}
                         for m in (await world.marks(item["id"], "ada"))["payload"]["items"]]
    await refuse(world.world.references, "cy", sha)
    assert _said(await world.marks(item["id"])) == [unnamed] * 3, "they said it is not them"
    assert (await world.marks(item["id"]))["payload"]["complete"] is True


async def test_no_possible_match_is_told_on_a_doubt(world: GalleryWorld) -> None:
    await world.post("dinner", "ada", world.pictured((LEFT, _like("cy"))))
    [item] = await world.items()
    await world.learn("cy", "c" * 64)

    async def _down(self: Any, *_: Any) -> Any:
        raise ConnectionError

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(world.world.references.__class__, "_refused_by", _down)
        body = await world.marks(item["id"])
    assert (_said(body), body["payload"]["complete"]) == ([], False), "nor any place"
    assert _said(await world.marks(item["id"])) == [("maybe_you", "cy")]


async def test_a_unit_compares_with_its_own_references_only(world: GalleryWorld) -> None:
    await world.post("dinner", "ada", world.pictured((LEFT, ADA)))
    await world.learn("ada", "a" * 64, unit=FAMILY)
    [here], [there] = await world.items("ada"), await world.items("ada", FAMILY)
    assert _said(await world.marks(here["id"], "ada")) == [("unnamed", None)]
    assert _said(await world.marks(there["id"], "ada")) == [("maybe_you", "ada")]


# -- where she could not look -----------------------------------------------------------------


async def _service_down(world: GalleryWorld) -> None:
    world.world.finder.down = True


async def _no_picture_it_reads(world: GalleryWorld) -> None:
    async def _undecodable(data: bytes) -> FaceResult:
        return FaceResult("unavailable", reason="undecodable")

    world.world.finder.find_faces = _undecodable  # type: ignore[method-assign]


async def _it_breaks(world: GalleryWorld) -> None:
    async def _breaks(data: bytes) -> FaceResult:
        raise ConnectionError

    world.world.finder.find_faces = _breaks  # type: ignore[method-assign]


async def _bytes_gone(world: GalleryWorld) -> None:
    world.blobs.blobs.clear()


async def _store_down(world: GalleryWorld) -> None:
    async def _down(*, key: str) -> Any:
        raise ConnectionError

    world.blobs.open = _down


async def _references_down(world: GalleryWorld) -> None:
    held = world._standings

    async def _down(unit: str, people: Any) -> Any:
        if len(people) > 1:  # Who holds a reference; the one who is named is asked about alone.
            raise ConnectionError
        return await held(unit, people)

    await world.learn("bea", "b" * 64)
    world._standings = _down
    await world.door()


@pytest.mark.parametrize("why", [
    _service_down, _no_picture_it_reads, _it_breaks, _bytes_gone, _store_down,
    _references_down])
async def test_where_she_could_not_look_the_names_already_known_are_told(
    world: GalleryWorld, why: Callable[[GalleryWorld], Awaitable[None]],
) -> None:
    key = await _dinner(world)
    await why(world)
    body = await world.marks(key)
    [mark] = body["payload"]["items"]
    assert (mark["state"], mark["person"]["id"], mark["box"]) == ("recognised", "ada", None)
    assert (body["outcome"], body["payload"]["complete"]) == ("ok", False)


async def test_with_recognition_off_nothing_is_looked_at(world: GalleryWorld) -> None:
    key = await _dinner(world)
    world.recognition = False
    await world.door()
    body = await world.marks(key)
    assert (body["outcome"], body["payload"]["items"], body["payload"]["complete"]) == (
        "ok", [], False)
    assert world.world.finder.calls == []
    assert (await world.one(key))["outcome"] == "ok"


@pytest.mark.parametrize("outage", [_names_down, _standings_down])
async def test_when_no_name_can_be_read_no_face_is_said_to_have_none(
    world: GalleryWorld, outage: Any,
) -> None:
    key = await _dinner(world)
    outage(world)
    await world.door()
    body = await world.marks(key)
    assert (body["outcome"], body["payload"]["items"], body["payload"]["complete"]) == (
        "ok", [], False)


async def test_a_video_shows_its_names_without_places(world: GalleryWorld) -> None:
    await world.video("clip", b"a generated video", shows=["ada"])
    [item] = await world.items()
    body = await world.marks(item["id"])
    assert _said(body) == [("recognised", "ada")]
    assert body["payload"]["items"][0]["box"] is None and not body["payload"]["complete"]
    assert world.world.finder.calls == []


async def test_a_picture_without_faces_was_looked_at_whole(world: GalleryWorld) -> None:
    await world.post("view", "ada", world.pictured())
    [item] = await world.items()
    body = await world.marks(item["id"])
    assert (body["outcome"], body["payload"]["items"], body["payload"]["complete"]) == (
        "ok", [], True)


async def test_a_picture_with_more_faces_than_were_measured_is_incomplete(
    world: GalleryWorld,
) -> None:
    key, find = await _dinner(world), world.world.finder.find_faces

    async def _cut(data: bytes) -> FaceResult:
        return replace(await find(data), truncated=True)

    world.world.finder.find_faces = _cut  # type: ignore[method-assign]
    body = await world.marks(key)
    assert len(body["payload"]["items"]) == 3 and body["payload"]["complete"] is False


@pytest.mark.parametrize("whose", ["ada", "cy"])
async def test_references_of_another_matcher_are_never_compared(
    world: GalleryWorld, whose: str,
) -> None:
    await world.post("dinner", "ada", world.pictured((LEFT, ADA), (MIDDLE, CY)), shows=["ada"])
    [item] = await world.items()
    await world.learn("cy", "c" * 64)
    assert _said(await world.marks(item["id"])) == [("recognised", "ada"), ("maybe_you", "cy")]
    await world.learn(whose, "d" * 64, matcher="sha256:" + "e" * 64)
    body = await world.marks(item["id"])
    assert body["payload"]["complete"] is False
    assert _said(body) == ([("unnamed", None), ("maybe_you", "cy"), ("recognised", "ada")]
                           if whose == "ada" else [("recognised", "ada"), ("unnamed", None)])
    # What cannot be compared of cy is told to cy alone.
    assert (await world.marks(item["id"], "bea"))["payload"]["complete"] is (whose == "cy")


async def test_somebody_not_found_again_is_marked_only_where_they_must_be(
    world: GalleryWorld,
) -> None:
    await world.post("alone", "ada", world.pictured((LEFT, STRANGER)), shows=["ada"])
    await world.post("two", "ada", world.pictured((LEFT, STRANGER)), world.pictured((LEFT, ADA)),
                     ago=2, shows=["ada"])
    alone, first, second = await world.items()
    stranger, ada = ("unnamed", None), ("recognised", "ada")
    assert _said(await world.marks(alone["id"])) == [stranger, ada]
    assert (await world.marks(alone["id"]))["payload"]["items"][1]["box"] is None
    assert _said(await world.marks(first["id"])) == [stranger], "they may be in the other"
    assert _said(await world.marks(second["id"])) == [ada]
    await world.copies()  # The other picture may be gone and the post still had two.
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) SELECT "
            "unit, split_part(media_ref, ',', 2), 'hide', '1' FROM social_item "
            "WHERE item_id = 'two' AND unit = :unit"), {"unit": FRIENDS})
    assert _said(await world.marks(first["id"])) == [stranger]
    world.world.finder.down = True
    assert _said(await world.marks(first["id"])) == [ada]


# -- what a mark's id is, and what is kept ----------------------------------------------------


async def test_a_marks_id_is_everybodys_and_says_only_which_face(world: GalleryWorld) -> None:
    key = await _dinner(world)
    await world.learn("cy", "c" * 64)
    first, again, bea = [
        [m["id"] for m in (await world.marks(key, viewer))["payload"]["items"]]
        for viewer in ("cy", "cy", "bea")]
    assert first == again == bea and len(set(first)) == 3
    medium = decode_cursor(key)
    assert [decode_cursor(i) for i in first] == [
        {**medium, "f": n, "b": list(box)} for n, box in enumerate((LEFT, MIDDLE, RIGHT))]
    world.world.finder.down = True
    [known] = (await world.marks(key))["payload"]["items"]
    assert decode_cursor(known["id"]) == {**medium, "n": 0}


async def _rows(world: GalleryWorld) -> dict[str, int]:
    async with world.engine.connect() as conn:
        return {table.name: await conn.scalar(sa.select(sa.func.count()).select_from(table))
                for table in METADATA.sorted_tables}


async def test_a_look_leaves_nothing_behind(
    world: GalleryWorld, caplog: pytest.LogCaptureFixture,
) -> None:
    key = await _dinner(world)
    await world.learn("cy", "c" * 64)
    caplog.set_level("DEBUG", logger="nora")
    rows, counted = await _rows(world), world.world.metrics.snapshot()
    await world.marks(key)
    await _it_breaks(world)
    await world.marks(key)
    assert await _rows(world) == rows
    changed = {name for name, value in world.world.metrics.snapshot().items()
               if counted.get(name) != value}
    assert changed and all("recognition" not in str(name) for name in changed)
    said = logged(caplog)
    assert "a picture was not looked at: ConnectionError" in said
    for secret in (*world.blobs.blobs, "Name of", "maybe_you", str(list(LEFT)), key):
        assert secret not in said


# -- one look at a time -----------------------------------------------------------------------


async def test_a_second_person_does_not_wait_for_the_first_ones_look(
    world: GalleryWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = OneLook.at

    async def _at(self: OneLook, medium: Any) -> FaceResult | None:
        self._wait = 0.05
        return await at(self, medium)

    monkeypatch.setattr(OneLook, "at", _at)
    key = await _dinner(world)
    looking, done, find = asyncio.Event(), asyncio.Event(), world.world.finder.find_faces

    async def _slow(data: bytes) -> FaceResult:
        looking.set()
        await done.wait()
        return await find(data)

    world.world.finder.find_faces = _slow  # type: ignore[method-assign]
    first = asyncio.create_task(world.marks(key, "bea"))
    await looking.wait()
    async with asyncio.timeout(10):
        assert _said(await world.marks(key)) == [("recognised", "ada")]
    done.set()
    assert len(_said(await first)) == 3
