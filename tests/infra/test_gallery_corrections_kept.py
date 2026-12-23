"""What a saying about one's own face tells, to whom, and what is left when anything changes before
it is written: through the public door on real Postgres, with generated faces."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from types import MappingProxyType
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.app.composition_recognition import recognition_erasers
from nora.domain.api import Caller, CallerKind, OperationRequest, ReadRequest
from nora.domain.changes import Change, media_changed, media_lost, references_changed
from nora.domain.faces import FaceResult
from nora.infra.sql.changes import publish
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    FACE_OPERATION,
    FACE_REFERENCE,
    FACE_REFUSAL,
    PERSON_CONSENT,
    SOCIAL_ITEM,
)
from nora.media import ReferenceChangeAudience, own_face_operations_route
from nora.media.adapters.own_face_api import NameOwnFaceOperation, RefuseNameOperation
from nora.memory.adapters.told_sightings import SqlToldSightings
from tests.infra.gallery_world import (
    FRIENDS,
    PEOPLE,
    GalleryWorld,
    gallery_world,
    logged,
    names,
    scopes,
    told,
)
from tests.infra.test_gallery_access import ENDS, _other
from tests.infra.test_gallery_corrections import (
    BEA,
    LIKE_CY,
    STRANGER,
    dinner,
    dispute,
    done,
    forget,
    marks,
    name_again,
    rows,
    sightings,
    thats_me,
)
from tests.infra.test_gallery_names import _Heard, _off, heard  # noqa: F401 - a fixture

Changes = Callable[[GalleryWorld], Awaitable[None]]


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[GalleryWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client) as found:
        yield found


def alike(body: dict[str, Any]) -> str:
    """An answer without what is its own: when it was, its trace, and the ids it was given."""
    payload = body["payload"] and {
        k: v for k, v in body["payload"].items() if k not in ("id", "subject", "recorded_at")}
    return told({**body, "payload": payload})


async def nothing_left(world: GalleryWorld) -> None:
    """No reference of cy's own word, no sighting, no refusal and no record."""
    assert await rows(world, FACE_REFERENCE, FACE_REFERENCE.c.confirmed) == []
    assert await rows(world, FACE_REFUSAL) == [] == await sightings(world)
    assert await rows(world, FACE_OPERATION) == []


# -- what is told -----------------------------------------------------------------------------


async def test_nobody_else_can_tell_a_confirmed_name_from_a_recognised_one(
    world: GalleryWorld,
) -> None:
    key = await dinner(world)
    await world.learn("cy", "c" * 64)
    await name_again(world)

    async def _read(viewer: str) -> list[str]:
        return [told(await world.list(viewer)), told(await world.one(key, viewer)),
                told(await world.marks(key, viewer)), told(await world.references(viewer))]

    async def _where_she_cannot_look() -> str:
        world.world.finder.down = True
        body = told(await world.marks(key, "bea"))
        world.world.finder.down = False
        return body

    before, unlooked = [await _read(who) for who in ("ada", "bea")], await _where_she_cannot_look()
    assert await marks(world, key) == [("recognised", "cy"), ("unnamed", None)]
    await done(thats_me(world, key))
    assert await marks(world, key) == [("confirmed", "cy"), ("unnamed", None)]
    assert [await _read(who) for who in ("ada", "bea")] == before
    assert await _where_she_cannot_look() == unlooked


async def _known(world: GalleryWorld, key: str) -> None:
    await world.learn("bea", "b" * 64)


async def _known_and_off(world: GalleryWorld, key: str) -> None:
    await world.learn("bea", "b" * 64)
    await _off(world)


async def _refused_it(world: GalleryWorld, key: str) -> None:
    await world.name("dinner", "bea")
    await done(world.say("bea", "refuse_name", key))
    await world.learn("bea", "b" * 64)


async def _a_stranger(world: GalleryWorld, key: str) -> None:
    """Nobody Nora knows has a face like it."""


async def test_no_answer_tells_whether_an_unnamed_face_is_known(
    world: GalleryWorld,
) -> None:
    answers = set()
    for n, why in enumerate((_a_stranger, _known, _known_and_off, _refused_it)):
        await world.world.choices.turn_on(("bea",), set_by="bea")
        key = await dinner(world, BEA, STRANGER, item="dinner" if why is _refused_it else f"d{n}")
        await why(world, key)
        for face in (0, 1):
            said = await thats_me(world, key, face=face)
            answers.add(alike(said).replace("name_own_face", "said"))
        answers.add(alike(await world.say("cy", "refuse_name", key)).replace("refuse_name", "said"))
    never_named = await dinner(world, LIKE_CY, item="alone")
    answers.add(alike(
        await world.say("cy", "refuse_name", never_named)).replace("refuse_name", "said"))
    assert len(answers) == 1 and '"outcome": "complete"' in answers.pop()


@pytest.mark.parametrize("end", ENDS)
async def test_what_may_not_be_seen_is_refused_like_what_was_never_there(
    world: GalleryWorld, end: Changes,
) -> None:
    key = await dinner(world)
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    await world.copies()
    await world.learn("bea", "b" * 64)
    [reference] = await rows(world, FACE_REFERENCE)

    async def _refused(viewer: str) -> None:
        for kind, subject, other, reason in (
            ("name_own_face", mark, _other(mark), "no_such_mark"),
            ("refuse_name", key, _other(key), "no_such_medium"),
            ("remove_reference", str(reference["id"]), str(uuid4()), "no_such_reference"),
        ):
            if viewer == "eve" and kind == "remove_reference":
                continue  # She belongs nowhere, so nobody can say which ids are hers.
            answer = await world.say(viewer, kind, subject)
            assert alike(answer) == alike(await world.say(viewer, kind, other)), kind
            assert (answer["outcome"], answer["payload"]["reason"]) == ("rejected", reason)

    looked = len(world.world.finder.calls)
    world.scopes["ada"] = replace(
        scopes(FRIENDS), rooms=frozenset(), room_units=MappingProxyType({}))
    for viewer in ("ada", "dee", "eve"):  # No room of the unit, another unit, none.
        await _refused(viewer)
    await end(world)
    await _refused("cy")
    assert len(world.world.finder.calls) == looked, "a look would tell by its length"
    assert await rows(world, FACE_REFUSAL) == [] and len(await rows(world, FACE_REFERENCE)) == 1


async def test_an_id_that_is_none_is_refused_or_malformed(world: GalleryWorld) -> None:
    for kind, reason in (("name_own_face", "no_such_mark"), ("refuse_name", "no_such_medium"),
                         ("remove_reference", "no_such_reference")):
        assert (await world.say("cy", kind, "nothing"))["payload"]["reason"] == reason
        for malformed in ("", "a" * 129, "a b"):
            assert await world.say("cy", kind, malformed) == {"error": "bad_request"}


async def test_only_a_persons_own_session_says_anything_of_their_face(world: GalleryWorld) -> None:
    key = await dinner(world)
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    route = own_face_operations_route(world.gallery.own)
    assert route.callers == {CallerKind.PERSON}, "never the operator"
    assert not any(kind.fresh_proof or kind.callers for kind in route.kinds)
    client = Caller(kind=CallerKind.PERSON, person_id="cy", session_id=None)
    for body in (NameOwnFaceOperation(id=uuid4(), kind="name_own_face", subject=mark),
                 RefuseNameOperation(id=uuid4(), kind="refuse_name", subject=key)):
        answer = await route.submit_handler(OperationRequest(caller=client, payload=body))
        assert (answer.outcome, answer.payload) == ("denied", None)
    await nothing_left(world)
    said = await done(world.say("cy", "refuse_name", key))
    read = await route.get_handler(ReadRequest(caller=client, item_id=said["id"]))
    assert read.outcome == "nothing_found"


async def test_no_log_metric_or_record_holds_what_was_seen(
    world: GalleryWorld, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level("DEBUG", logger="nora")
    key = await dinner(world)
    found = (await world.marks(key))["payload"]["items"]
    [data] = [d for d in world.world.finder.faces if len(world.world.finder.faces[d]) == 2]
    secrets = [*world.blobs.blobs, key, *(m["id"] for m in found), "Name of", "confirmed",
               *(str(list(face.box)) for face in world.world.finder.faces[data])]
    await done(thats_me(world, key))
    [reference] = await rows(world, FACE_REFERENCE)
    secrets.append(str(reference["id"]))

    async def _breaks(*args: Any, **more: Any) -> bool:
        raise RuntimeError(" ".join(secrets))

    with monkeypatch.context() as patched:
        patched.setattr(SqlToldSightings, "tell", _breaks)
        assert (await thats_me(world, key))["outcome"] == "unavailable"
    await done(world.say("cy", "remove_reference", str(reference["id"])))
    await done(world.say("cy", "refuse_name", key))
    said = logged(caplog)
    assert "intake.face_operations failed: kind=name_own_face error=RuntimeError" in said
    measured = str(world.world.metrics.snapshot())
    for secret in secrets:
        assert secret not in said and secret not in measured
    for record in await rows(world, FACE_OPERATION):
        assert set(record) == {
            "actor", "id", "kind", "subject", "outcome", "reason", "turned_off", "recorded_at"}


# -- a reference removed ----------------------------------------------------------------------


async def test_removing_the_last_reference_turns_them_off_and_says_so(world: GalleryWorld) -> None:
    key = await dinner(world)
    await done(thats_me(world, key))
    await world.learn("cy", "c" * 64)
    [learned, own] = sorted((await world.references("cy"))["payload"]["items"],
                            key=lambda r: r["confirmed"])
    first = await done(world.say("cy", "remove_reference", learned["id"]))
    assert first["turned_off"] is False and await rows(
        world, PERSON_CONSENT, PERSON_CONSENT.c.state == "off") == []
    assert await marks(world, key) == [("confirmed", "cy"), ("unnamed", None)]
    operation = str(uuid4())
    last = await done(world.say("cy", "remove_reference", own["id"], again=operation))
    assert last["turned_off"] is True
    [choice] = await rows(
        world, PERSON_CONSENT, PERSON_CONSENT.c.state == "off")
    assert (choice["person_id"], choice["state"]) == ("cy", "off")
    assert names((await world.items())[0]) == [] == await rows(world, FACE_REFERENCE)
    assert await world.say("cy", "remove_reference", own["id"], again=operation) != last
    assert (await world.said("cy", operation))["payload"] == last


# -- once, and all or nothing -----------------------------------------------------------------


async def test_the_same_id_answers_its_first_record_and_another_body_is_a_conflict(
    world: GalleryWorld,
) -> None:
    key, operation = await dinner(world), str(uuid4())
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    first = await done(world.say("cy", "name_own_face", mark, again=operation))
    await done(world.say("cy", "refuse_name", key))
    again = await done(world.say("cy", "name_own_face", mark, again=operation))
    assert again == first and await sightings(world) == [], "a repeat applies nothing"
    for kind, subject in (("refuse_name", key), ("name_own_face", _other(mark))):
        conflict = await world.say("cy", kind, subject, again=operation)
        assert (conflict["outcome"], conflict["payload"]["reason"]) == (
            "rejected", "operation_conflict")
    assert (await world.said("cy", operation))["payload"] == first
    await done(world.say("ada", "refuse_name", key, again=operation))
    world.world.finder.down = True
    assert await done(world.say("cy", "name_own_face", mark, again=operation)) == first, (
        "whether or not she can look now")
    await ENDS[0](world)
    assert await done(world.say("cy", "name_own_face", mark, again=operation)) == first, (
        "whatever became of the picture since")


async def test_two_sent_at_once_are_applied_one_after_the_other(world: GalleryWorld) -> None:
    key, operation = await dinner(world), str(uuid4())
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    same = await asyncio.gather(*(
        world.gallery.own.apply("cy", operation_id=UUID(operation), kind="name_own_face",
                                subject=mark) for _ in range(2)))
    assert same[0].payload == same[1].payload and len(await rows(world, FACE_OPERATION)) == 1
    assert len(await sightings(world)) == len(await rows(world, FACE_REFERENCE)) == 1
    await asyncio.gather(done(world.say("cy", "refuse_name", key)),
                         world.say("cy", "name_own_face", mark))
    refused, named = await rows(world, FACE_REFUSAL), await sightings(world)
    assert (len(refused), len(named)) in ((1, 0), (0, 1)), "one word stands, whichever was later"


async def test_two_bodies_sent_at_once_under_one_id_leave_the_effect_of_one(
    world: GalleryWorld,
) -> None:
    key, operation = await dinner(world), str(uuid4())
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    operations, both = world.gallery.own._operations, asyncio.Barrier(2)
    find = operations.operation

    async def _together(*asked: Any) -> Any:
        found = await find(*asked)
        await both.wait()  # Neither saw the other's record.
        return found

    operations.operation = _together
    async with asyncio.timeout(20):
        said = await asyncio.gather(world.say("cy", "name_own_face", mark, again=operation),
                                    world.say("cy", "refuse_name", key, again=operation))
    assert sorted(body["outcome"] for body in said) == ["complete", "rejected"]
    named = said[0]["outcome"] == "complete"
    [record] = await rows(world, FACE_OPERATION)
    assert record["kind"] == ("name_own_face" if named else "refuse_name")
    assert len(await sightings(world)) == len(await rows(world, FACE_REFERENCE)) == named
    assert len(await rows(world, FACE_REFUSAL)) == (not named)


async def test_two_people_never_both_get_one_face(world: GalleryWorld) -> None:
    key = await dinner(world)
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    both, standings = asyncio.Barrier(2), world.world.references.__class__.standings
    waited: list[int] = []

    async def _together(self: Any, unit: str, people: Any) -> Any:
        if len(waited) < 2 and not people:
            waited.append(1)
            await both.wait()  # Both have read that nobody is named on it.
        return await standings(self, unit, people)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(world.world.references.__class__, "standings", _together)
        async with asyncio.timeout(20):
            said = await asyncio.gather(*(
                world.say(who, "name_own_face", mark) for who in ("bea", "cy")))
    assert sorted(body["outcome"] for body in said) == ["complete", "unavailable"]
    assert len(await rows(world, FACE_REFERENCE)) == 1
    assert len(names((await world.items())[0])) == 1


async def test_a_saying_takes_one_connection_of_the_requests_and_one_beside(
    clean_pg_url: str, world: GalleryWorld,
) -> None:
    key = await dinner(world)
    await world.world.graph_id("dinner")
    pools = [create_sql_engine(clean_pg_url, pool_size=1, pool_timeout=2) for _ in range(2)]
    try:
        options = world.engine.get_execution_options()
        world.engine = world.world.engine = pools[0].execution_options(**options)
        world.writes = pools[1]
        await world.door()
        async with asyncio.timeout(30):
            said = await done(thats_me(world, key))
            await asyncio.gather(done(world.say("cy", "refuse_name", key)),
                                 done(world.say("bea", "refuse_name", key)))
            assert (await world.said("cy", said["id"]))["payload"] == said
    finally:
        for pool in pools:
            await pool.dispose()


@pytest.mark.fresh_database
@pytest.mark.parametrize("kind", ["name_own_face", "refuse_name", "remove_reference"])
async def test_an_effect_whose_record_is_not_written_is_undone(
    world: GalleryWorld, kind: str,
) -> None:
    key = await dinner(world)
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    await world.name("dinner", "cy")
    [reference] = await rows(world, FACE_REFERENCE)
    subject = {"name_own_face": mark, "refuse_name": key,
               "remove_reference": str(reference["id"])}[kind]
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "CREATE FUNCTION refuse_record() RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'no record'; END $$"))
        await conn.execute(sa.text(
            "CREATE TRIGGER refuse_record BEFORE INSERT ON face_operation "
            "FOR EACH ROW EXECUTE FUNCTION refuse_record()"))
    assert (await world.say("cy", kind, subject))["outcome"] == "unavailable"
    assert await rows(world, FACE_REFERENCE) == [reference]
    assert await sightings(world) == ["abduced"]
    assert await rows(world, FACE_REFUSAL) == [] == await rows(
        world, PERSON_CONSENT, PERSON_CONSENT.c.state == "off")


# -- what changes before the write ------------------------------------------------------------


async def _turns_off(world: GalleryWorld) -> None:
    await world.world.choices.turn_off(("cy",), set_by="cy", erasers=recognition_erasers())


async def _leaves(world: GalleryWorld) -> None:
    async def _none(person_id: str) -> tuple[str, ...]:
        return ()

    world.world.access.member_units = _none  # type: ignore[method-assign]


async def _is_linked_to_somebody_off(world: GalleryWorld) -> None:
    async def _ids(person_id: str) -> tuple[str, ...]:
        return (person_id, f"former-{person_id}")

    await world.world.choices.turn_off(("former-cy",), set_by="former-cy", erasers=())
    world.world.access.identity_ids = _ids  # type: ignore[method-assign]


async def _loses_the_room(world: GalleryWorld) -> None:
    world.scopes["cy"] = scopes()


async def _says_not_me(world: GalleryWorld) -> None:
    await done(world.say("cy", "refuse_name", (await world.items())[0]["id"]))


async def _says_not_me_again(world: GalleryWorld) -> None:
    """As before that's me, which was to take the first one back."""
    await _says_not_me(world)


async def _removes_its_reference(world: GalleryWorld) -> None:
    [held] = await rows(world, FACE_REFERENCE)
    await done(world.say("cy", "remove_reference", str(held["id"])))


async def _disputes(world: GalleryWorld) -> None:
    await dispute(world, "cy")


async def _forgets(world: GalleryWorld) -> None:
    await forget(world, "cy")


async def _learned_from_it(world: GalleryWorld) -> None:
    [post] = await rows(world, SOCIAL_ITEM, SOCIAL_ITEM.c.unit == FRIENDS)
    await world.learn("cy", post["media_ref"])


async def _named_there(world: GalleryWorld) -> None:
    await world.name("dinner", "cy")


async def _nothing(world: GalleryWorld) -> None: ...


#: What the person says later than *that's me*, and what was so before it.
LATER = {
    _says_not_me: _nothing, _says_not_me_again: _says_not_me, _disputes: _named_there,
    _removes_its_reference: _learned_from_it, _forgets: _named_there,
}


@pytest.mark.parametrize("change", [
    _turns_off, _leaves, _is_linked_to_somebody_off, _loses_the_room, *ENDS, *LATER])
@pytest.mark.parametrize("when", ["during the look", "after everything was read"])
async def test_what_ends_before_the_write_leaves_nothing_behind(
    world: GalleryWorld, change: Changes, when: str,
) -> None:
    key, operation = await dinner(world), str(uuid4())
    await world.copies()
    mark = (await world.marks(key))["payload"]["items"][0]["id"]
    await LATER.get(change, _nothing)(world)
    if when == "during the look":
        find = world.world.finder.find_faces

        async def _ends(data: bytes) -> FaceResult:
            found = await find(data)
            await change(world)
            return found

        world.world.finder.find_faces = _ends  # type: ignore[method-assign]
    else:
        name = world.gallery.own._operations.name_own_face

        async def _ends_first(*asked: Any) -> Any:
            await change(world)
            return await name(*asked)

        world.gallery.own._operations.name_own_face = _ends_first
    said = await world.say("cy", "name_own_face", mark, again=operation)
    assert said["outcome"] in ("rejected", "unavailable"), said
    if change in LATER:
        assert said["payload"]["reason"] == "taken_back"
        assert (await world.say("cy", "name_own_face", mark, again=operation))["payload"] == (
            said["payload"]), "the same id never applies it afterwards"
        assert await rows(world, FACE_REFERENCE, FACE_REFERENCE.c.confirmed) == []
        assert await sightings(world) == []
        return
    if when == "during the look" and change in (_loses_the_room, *ENDS):
        assert said["payload"]["reason"] == "no_such_mark", "as if it had never been there"
    assert await rows(world, FACE_REFERENCE) == [] == await sightings(world)
    assert await rows(world, CLAIM, CLAIM.c.part == "sighting") == []


@pytest.mark.parametrize("change", [_loses_the_room, *ENDS])
async def test_not_me_to_a_picture_that_ends_while_it_is_asked_about_refuses_nothing(
    world: GalleryWorld, change: Changes,
) -> None:
    key = await dinner(world)
    await world.copies()
    before = world.asked

    async def _at_the_first_question(asked: int) -> None:
        if asked == before:
            await change(world)

    world.on_ask = _at_the_first_question
    assert (await world.say("cy", "refuse_name", key))["outcome"] in ("rejected", "unavailable")
    assert await rows(world, FACE_REFUSAL) == []


@pytest.mark.parametrize("kind", ["refuse_name", "remove_reference"])
async def test_somebody_linked_while_they_say_it_says_it_again_as_all_they_are(
    world: GalleryWorld, kind: str,
) -> None:
    key, operation = await dinner(world), str(uuid4())
    await world.learn("cy", "c" * 64)
    [reference] = await rows(world, FACE_REFERENCE)
    subject = key if kind == "refuse_name" else str(reference["id"])
    known = [("cy",), ("cy", "former-cy")]

    async def _linked_since(person_id: str) -> tuple[str, ...]:
        return known.pop(0) if len(known) > 1 else known[0]

    world.gallery.own._operations._identity_ids = _linked_since
    assert (await world.say("cy", kind, subject, again=operation))["outcome"] == "unavailable"
    assert await rows(world, FACE_REFUSAL) == [] and await rows(world, FACE_REFERENCE)
    await done(world.say("cy", kind, subject, again=operation))


async def test_not_me_writes_nothing_once_the_room_is_lost(world: GalleryWorld) -> None:
    key = await dinner(world)
    refuse = world.gallery.own._operations.refuse_name

    async def _lost_first(*asked: Any) -> Any:
        await _loses_the_room(world)
        return await refuse(*asked)

    world.gallery.own._operations.refuse_name = _lost_first
    assert (await world.say("cy", "refuse_name", key))["outcome"] == "unavailable"
    await nothing_left(world)


# -- who is told that something changed -------------------------------------------------------


async def test_each_saying_tells_only_whom_it_changed_something_for(
    world: GalleryWorld, heard: _Heard,  # noqa: F811 - the fixture
) -> None:
    async def _published() -> list[Change]:
        marker = media_lost("marker")
        async with world.engine.begin() as conn:
            await publish(conn, marker)
        seen = []
        while (change := await asyncio.wait_for(heard.changes.get(), 15)) != marker:
            seen.append(change)
        return [c for c in seen if c.collections in (("media",), ("references",))]

    key = await dinner(world)
    await world.learn("cy", "c" * 64)
    await _published()
    await done(world.say("bea", "refuse_name", key))
    assert await _published() == [], "nothing named her, and nobody hears that she asked"
    await done(thats_me(world, key))
    assert set(await _published()) == {media_changed(FRIENDS), references_changed("cy")}
    await done(thats_me(world, key))
    assert await _published() == [references_changed("cy")], "to all others nothing changed"
    await done(world.say("cy", "refuse_name", key))
    assert set(await _published()) == {media_lost(FRIENDS), references_changed("cy")}
    await world.learn("cy", "c" * 64)
    assert await _published() == [], "the same references are no change"
    await _off(world, "cy")
    assert await _published() == [references_changed("cy")]
    for person in PEOPLE:
        view = await ReferenceChangeAudience().reach(person)
        assert view.sees(references_changed("cy")) is (person == "cy")
