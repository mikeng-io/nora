"""After a wake a talk, a picture and a post are joined to the things they name, one for each group
of people, and a reader meets them by their name. With a scripted model, through admission and the
ordinary retrieval, on real Postgres. The people, rooms and things are invented."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.thing_naming import WakeThings
from nora.domain.activity import Activity, ActivityObservation
from nora.domain.lineage import (
    ACQUAINTANCE,
    PORTAL,
    PRESENCE,
    ROW,
    Lineage,
    LineageEntry,
    LiveRoom,
)
from nora.domain.lineage import message as said_in
from nora.domain.provenance import instruction_sha256
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_registration import RegistrationScope, RuntimeRevisions
from nora.infra.sql.item_registration import SqlItemRegistration as Registration
from nora.infra.sql.item_retention import hide_message_in
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES, SOCIAL_ITEM
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import ActAuthority, ReadingRoom, act_pass, wire
from nora.memory.adapters import retrieval_store
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.named_things import read_alike
from nora.memory.app import named_things
from nora.obs.metrics import Metrics
from nora.policy import Conversation, Policy
from tests.infra.test_graph_propose import WAKE, about, claim_payload, propose
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import SCOPE
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import service, slots
from tests.infra.test_wake_runner import WakeModel, claim, observation, runner

SMALL = "retrieval-small"
#: As the reflection runs: over the whole unit, with nobody there.
ALONE = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
GROUP = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON, OTHER})))
WITH_A_GUEST = replace(GROUP, live=LiveRoom(frozenset({PERSON, OTHER}), unnamed=1))
FEW = ReadingRoom("signal", SMALL, LiveRoom(frozenset({PERSON})))
#: The one private chat with Nora that a unit holds.
PRIVATE = ReadingRoom(PORTAL, OTHER, LiveRoom(frozenset({OTHER})))
HALL, COURT = "Cedar Hall", "Elm Court"
INFERRED = {"basis": "inferred", "reasoning": "told", "confidence": "high"}


@pytest.fixture
def world(scenario: Any) -> Any:
    """`ROOM` holds both people, `SMALL` one of them and `OTHER_ROOM` the other."""
    people = {ROOM: {PERSON, OTHER}, SMALL: {PERSON}, OTHER_ROOM: {OTHER}}
    rooms = tuple(
        Conversation("signal", frozenset({key}), frozenset(who), primary_id=key, unit=UNIT)
        for key, who in people.items())
    scenario.policy = Policy(rooms, dm_persons=frozenset({OTHER}), _primary=UNIT,
                             _by_id={("signal", room.primary_id): room for room in rooms})
    return scenario


async def _say_privately(world: Any, talk: str, **fields: Any) -> None:
    await world.exchange(talk, platform=PORTAL, room=OTHER, origin_room=f"{PORTAL}:{OTHER}",
                         person=OTHER, dm=True, **fields)


class Model:
    """Answers each request with what `names` says of a text, and keeps what it was asked."""

    def __init__(self, names: Callable[[str], Sequence[str]]) -> None:
        self._names = names
        self.prompts: list[str] = []

    def texts(self) -> list[list[str]]:
        return [re.findall(r'<text n="\d+">(.*?)</text>', prompt, re.S) for prompt in self.prompts]

    async def complete(self, *, system: str, prompt: str) -> Any:
        self.prompts.append(prompt)
        return self.answer({"items": [
            {"n": n, "things": [{"kind": "subject", "name": name} for name in self._names(text)]}
            for n, text in enumerate(self.texts()[-1], 1)]})

    @staticmethod
    def answer(said: object, finish_reason: str = "stop") -> Any:
        return SimpleNamespace(content=json.dumps(said), finish_reason=finish_reason,
                               input_tokens=None, output_tokens=None)


async def _name(
    world: Any, model: Any, *came_in: str, private: bool = False, **context: Any,
) -> dict[str, float]:
    """What the step after a wake over the unit does, or after one in the private chat."""
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    wire.tell_acquaintances(world.engine, access)
    lineage, metrics = LineagePolicy.from_policy(world.policy, access=access), Metrics()
    naming = wire.thing_naming(world.engine, access, lineage, world.policy,
                               service(world, slots(world), access=access), model, metrics,
                               lambda text: "secret" if "fixture-secret" in text else None)
    room = f"{PORTAL}:{OTHER}" if private else None
    await naming.name(
        replace(WAKE, room=room, room_is_dm=private, **context), PRIVATE if private else ALONE,
        came_in, instruction="Generated instruction", now=AT + timedelta(days=1))
    return {outcome: count for outcome in ("named", "nothing", "unreadable", "failed")
            if (count := metrics.get("nora_thing_naming_total", outcome=outcome))}


async def _about(world: Any, source: str) -> dict[str, str]:
    """What a talk, picture or post is joined to now: the ids by name."""
    e, n = EDGE.c, ENTITY.c
    async with world.engine.connect() as conn:
        return dict((await conn.execute(sa.select(n.name, n.id).join(EDGE, sa.and_(
            e.unit == n.unit, e.dst_id == n.id)).where(
            e.src_id == source, e.type == "about", e.basis == "inferred", e.state == "live",
        ).order_by(e.asserted_at))).tuples().all())


async def _linked(world: Any, source: str, *names: str, **where: Any) -> list[str]:
    """The ids of the things `source` is joined to once it was named so."""
    before = await _about(world, source)
    # What is joined already is asked about again only once it has gone on.
    model = Model(lambda _: names)
    if before:
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(EDGE).where(EDGE.c.src_id == source).values(
                asserted_at=AT - timedelta(days=1)))
    await _name(world, model, source, **where)
    assert len(model.prompts) == 1
    return list((await _about(world, source)).values())[-len(names):]


async def _told(world: Any, source: str, thing: str, *, private: bool = False) -> str:
    """A claim about `thing` that rests on `source`, from a pass over the unit or a private one."""
    context = replace(WAKE, room=f"{PORTAL}:{OTHER}" if private else None)
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    with act_pass(ActAuthority(UNIT, pass_context=context), shown=frozenset({source, thing})):
        answer = await propose(
            world, [claim_payload(citations=[source], about=[about(thing)])],
            replace(SCOPE, room=PRIVATE if private else ALONE), access=access)
    [entry] = answer["operations"]
    assert entry["status"] == "admitted", entry
    return entry["id"]


async def _reached(world: Any, start: str, room: ReadingRoom = GROUP, **bounds: Any) -> set[str]:
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    wire.tell_acquaintances(world.engine, access)
    result = await world.service(access=access).retrieve(
        room, references(start), replace(BOUNDS, **bounds))
    assert result.status in ("ok", "partial"), result
    return {row.graph_id for row in result.rows}


async def _written(world: Any) -> dict[str, list[Any]]:
    async with world.engine.connect() as conn:
        return {table.name: list(map(tuple, await conn.execute(sa.select(table).order_by(
            table.c.id)))) for table in (ENTITY, EDGE, REGISTRY)}


async def _state(world: Any, table: sa.Table, *where: Any) -> set[str]:
    async with world.engine.connect() as conn:
        return set(await conn.scalars(sa.select(table.c.state).where(*where)))


async def test_two_talks_of_different_people_are_joined_by_the_thing_both_name(world) -> None:
    await world.exchange("first-talk", "Pizza at Cedar Hall?", person=PERSON)
    await world.exchange("second-talk", "Cedar Hall was full.", person=OTHER)
    assert await _reached(world, "first-talk") & {"first-talk", "second-talk"} == {"first-talk"}
    [hall] = await _linked(world, "first-talk", HALL)
    assert await _linked(world, "second-talk", HALL) == [hall]
    for start, other in (("first-talk", "second-talk"), ("second-talk", "first-talk")):
        assert {hall, other} <= await _reached(world, start)


async def test_a_message_stands_for_the_talk_it_is_in(world) -> None:
    said = await world.exchange("first-talk", "Pizza at Cedar Hall?")
    await _name(world, Model(lambda _: [HALL]), said, "first-talk")
    async with world.engine.connect() as conn:
        assert list(await conn.scalars(sa.select(EDGE.c.src_id).join(
            ENTITY, ENTITY.c.id == EDGE.c.dst_id).where(ENTITY.c.name == HALL))) == ["first-talk"]


async def test_a_thing_is_found_whatever_its_case_quotes_and_spaces(world) -> None:
    await world.exchange("first-talk")
    await world.exchange("second-talk")
    held = await _linked(world, "first-talk", HALL)
    assert await _linked(world, "second-talk", "“cedar \u3000HALL”") == held


async def test_what_is_joined_is_asked_about_again_only_once_it_goes_on(world) -> None:
    said = await world.exchange("first-talk")
    await world.exchange("quiet-talk", at=AT - timedelta(hours=1))
    model = Model(lambda _: [HALL, "The new logo"])
    assert await _name(world, model, said, "quiet-talk") == {"named": 1}
    before = await _written(world)
    assert await _name(world, model, said, "quiet-talk") == {}
    async with world.engine.begin() as conn:
        later = sa.func.now() + timedelta(minutes=1)
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == "first-talk").values(asserted_at=later))
    # Asked again, it is written once all the same.
    assert await _name(world, model, said, "quiet-talk") == {"nothing": 1}
    assert [len(asked) for asked in model.texts()] == [2, 1]
    assert await _written(world) == before


async def test_a_new_thing_has_the_limits_of_its_talk_and_rests_on_it(world) -> None:
    await world.exchange("small-talk", room=SMALL)
    [hall] = await _linked(world, "small-talk", HALL)
    async with world.engine.connect() as conn:
        row = (await conn.execute(sa.select(ENTITY).where(ENTITY.c.id == hall))).one()
        assert list(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == hall, EDGE.c.type == "cites"))) == ["small-talk"]
    assert (row.origin_room, row.basis, row.name) == (f"signal:{SMALL}", "inferred", "Cedar Hall")
    assert set(Lineage.from_json(row.lineage).entries()) == {said_in(f"signal:{SMALL}")}


async def test_what_two_groups_name_meets_for_whoever_may_know_of_both(world) -> None:
    await world.exchange("group-talk")
    await world.exchange("small-talk", room=SMALL)
    [ours], [theirs] = [await _linked(world, talk, HALL) for talk in ("group-talk", "small-talk")]
    assert ours != theirs
    for start, others in (("group-talk", {theirs, "small-talk"}), (theirs, {ours, "group-talk"})):
        assert others <= await _reached(world, start, FEW)
        assert others <= await _reached(world, start, ALONE)
    # The group learns nothing of the smaller room, and those of a third room of neither.
    assert not {theirs, "small-talk"} & await _reached(world, "group-talk")
    third = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))
    await world.exchange("third-talk", room=OTHER_ROOM, person=OTHER)
    await _linked(world, "third-talk", HALL)
    assert not {theirs, "small-talk"} & await _reached(world, "third-talk", third)


async def test_what_is_named_in_a_private_chat_meets_the_group_for_its_holder_alone(world) -> None:
    await _say_privately(world, "private-talk")
    for talk in ("group-talk", "late-talk"):
        await world.exchange(talk)
    [theirs] = await _linked(world, "private-talk", HALL, private=True)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == theirs).values(
            aliases=["the hideout"]))
    [hall] = await _linked(world, "group-talk", HALL)
    [hideout] = await _linked(world, "late-talk", "the hideout")
    for start in ("group-talk", hall, "late-talk", hideout):
        for reader in (GROUP, ALONE):
            reached = await _reached(world, start, reader, depth=4)
            assert not {theirs, "private-talk"} & reached
            # That both are one place only the private chat says.
            assert not {"group-talk", "late-talk"} <= reached
    assert {theirs, "private-talk"} <= await _reached(world, "group-talk", PRIVATE)
    assert {"group-talk", "late-talk"} <= await _reached(world, "private-talk", PRIVATE)


async def _talk(world: Any, *messages: str, hour: int = 0) -> str:
    """One real exchange of these messages."""
    for index, key in enumerate(messages):
        await world.item(key, f"Generated {key}", at=AT + timedelta(hours=hour, minutes=index),
                         origin_room=f"signal:{ROOM}")
    async with world.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
        return (await conn.scalars(sa.select(GRAPH_EXCHANGE.c.graph_id).where(
            GRAPH_EXCHANGE.c.members.contains([messages[0]])))).one()


async def _forget(world: Any, key: str, *, delete_now: bool = False) -> None:
    await SqlMemoryIntake(world.engine, _registration(), world.graph).forget(
        unit=UNIT, author=PERSON, targets=(key,), at=AT, delete_now=delete_now)


async def _withdraw(world: Any, key: str) -> None:
    async with world.engine.begin() as conn:
        id_ = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == key))
        assert await hide_message_in(
            conn, id_, int(AT.timestamp() * 1000), exchanges=SqlExchanges(),
            on_evidence_revoked=wire.claim_support(world.engine).rebuild_revoked)


@pytest.mark.parametrize("gone", ["m1", "m2"], ids=["its-first-message", "another-message"])
@pytest.mark.parametrize("take", [_forget, _withdraw])
async def test_what_only_a_forgotten_talk_named_goes_with_it(world, take, gone) -> None:
    talk = await _talk(world, "m1", "m2")
    other = await _talk(world, "n1", hour=1)
    [hall, court] = await _linked(world, talk, HALL, COURT)
    assert await _linked(world, other, COURT) == [court]
    await take(world, gone)
    assert await _state(world, ENTITY, ENTITY.c.id == hall) == {"tombstoned"}
    assert await _state(world, ENTITY, ENTITY.c.id == court) == {"admitted"}
    assert await _state(world, EDGE, EDGE.c.src_id == talk, EDGE.c.basis == "inferred") == {
        "retired"}
    assert await _reached(world, court) == {court, other, "n1"}
    # Its name is gone with it, and the next to name it finds nothing.
    async with world.engine.connect() as conn:
        assert await conn.scalar(sa.select(ENTITY.c.name).where(ENTITY.c.id == hall)) is None
    assert await _linked(world, other, HALL) != [hall]


async def test_what_others_name_or_tell_of_a_thing_does_not_keep_it_in_the_group(world) -> None:
    """The group's talk is forgotten: a private chat and a smaller room that go on naming the thing
    keep their own, and nothing the group may not know keeps the group's."""
    talk = await _talk(world, "m1")
    await world.exchange("small-talk", room=SMALL)
    await _say_privately(world, "private-talk")
    [ours], [few], [private] = [
        await _linked(world, talk, HALL), await _linked(world, "small-talk", HALL),
        await _linked(world, "private-talk", HALL, private=True)]
    await _told(world, "small-talk", ours)
    await _told(world, "private-talk", ours, private=True)
    await _forget(world, "m1")
    assert await _state(world, ENTITY, ENTITY.c.id == ours) == {"tombstoned"}
    assert await _state(world, ENTITY, ENTITY.c.id.in_((few, private))) == {"admitted"}
    assert "private-talk" in await _reached(world, private, PRIVATE)


async def test_what_the_group_itself_tells_of_a_thing_keeps_it(world) -> None:
    talk = await _talk(world, "m1")
    await world.exchange("other-talk")
    [hall] = await _linked(world, talk, HALL)
    told = await _told(world, "other-talk", hall)
    await _forget(world, "m1")
    assert await _state(world, ENTITY, ENTITY.c.id == hall) == {"admitted"}
    assert told in await _reached(world, hall)


@pytest.mark.parametrize("how", ["retired", "replaced", "merged"])
async def test_only_the_entry_that_holds_now_is_used(world, how) -> None:
    await world.exchange("first-talk")
    await world.exchange("second-talk")
    [hall] = await _linked(world, "first-talk", HALL)
    fields = {**INFERRED, "name": "Cedar Hall", "lineage": Lineage.of(
        {ROW: (said_in(f"signal:{SMALL}"),)}).to_json(), "origin_room": f"signal:{SMALL}"}
    if how == "retired":
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == hall).values(state=how))
    elif how == "replaced":
        await world.entity("now", **fields, replaces=hall)
    else:
        await world.entity("now", **fields)
        await write_edge(world, hall, "now", "merged_into")
    [new] = await _linked(world, "second-talk", HALL)
    assert new not in (hall, "now")
    # Nor does the walk go on to one that holds no more.
    assert hall not in await _reached(world, new)


async def _picture(world: Any, key: str, said: str) -> None:
    async with world.engine.begin() as conn:
        message = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.graph_id == said))).mappings().one()
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256="0" * 64, media_type="image/png", source="inbound", created_at_ms=0,
            description="Generated tables under a tree"))
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="item", table_name="media_item"))
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            graph_id=key, unit=UNIT, message_id=message["id"], sha256="0" * 64,
            media_type="image/png", role="attachment", origin_room=f"signal:{ROOM}",
            identities=[PERSON], occurred_at=AT, asserted_at=AT,
            lineage=Lineage.of({ROW: (said_in(f"signal:{ROOM}"),)}).to_json()))


@pytest.mark.parametrize("delete_now", [False, True], ids=["hidden", "deleted"])
async def test_a_picture_is_joined_and_goes_with_its_message(world, delete_now) -> None:
    await world.item("its-message")
    await _picture(world, "a-picture", "its-message")
    await world.exchange("first-talk")
    [hall, court] = await _linked(world, "a-picture", HALL, COURT)
    assert await _linked(world, "first-talk", HALL) == [hall]
    assert "a-picture" in await _reached(world, hall)
    await _forget(world, "its-message", delete_now=delete_now)
    assert await _state(world, ENTITY, ENTITY.c.id == court) == {"tombstoned"}
    assert await _reached(world, hall) == {hall, "first-talk", "first-talk-message"}


async def test_a_post_meets_a_talk_until_its_author_wants_no_posts_read(world) -> None:
    await world.social("their-post", OTHER)
    await world.exchange("first-talk")
    [theirs], [ours] = [await _linked(world, source, HALL)
                        for source in ("their-post", "first-talk")]
    assert {theirs, "their-post"} <= await _reached(world, "first-talk")
    assert not {theirs, "their-post"} & await _reached(world, "first-talk", WITH_A_GUEST)
    world.persons = replace(world.persons, _social_off=frozenset({OTHER}))
    assert not {theirs, "their-post"} & await _reached(world, ours)


@pytest.mark.parametrize("state", ["gone", "hidden"])
async def test_what_only_a_removed_post_named_goes_with_it(world, state) -> None:
    for post in ("a-post", "another-post"):
        await world.social(post, PERSON)
    [hall, court] = await _linked(world, "a-post", HALL, COURT)
    assert await _linked(world, "another-post", COURT) == [court]
    await SqlSocialStreamStore(world.engine, registration=_registration()).record_state(
        network="instagram", item_id="a-post", state=state)
    assert await _state(world, ENTITY, ENTITY.c.id == hall) == {"tombstoned"}
    assert await _state(world, ENTITY, ENTITY.c.id == court) == {"admitted"}


async def test_a_thing_that_tells_where_somebody_was_is_met_only_where_that_is_told(world) -> None:
    where = Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)})
    await world.entity("their-place", name="Cedar Hall", **INFERRED, lineage=where.to_json())
    await world.social("their-post", PERSON, location="Cedar Hall")
    await write_edge(world, "their-post", "their-place", "about")
    await world.exchange("first-talk")
    [hall] = await _linked(world, "first-talk", HALL)
    assert hall != "their-place"
    assert "their-place" not in await _reached(world, "first-talk")
    assert "their-place" in await _reached(world, "first-talk", ALONE)


async def test_the_name_of_a_member_is_left_out_and_the_rest_is_kept(world) -> None:
    await world.exchange("first-talk")
    await _name(world, Model(lambda _: ["fixture OTHER reader", HALL]), "first-talk")
    assert list(await _about(world, "first-talk")) == [HALL]


async def test_somebody_who_is_no_member_is_no_thing_of_that_name(world) -> None:
    told = Lineage.of({ROW: (said_in(f"signal:{ROOM}"), LineageEntry(ACQUAINTANCE, "entity:paul"))})
    await world.entity("entity:paul", name="Paul", **INFERRED, lineage=told.to_json())
    await world.exchange("first-talk")
    await world.exchange("of-paul", "Paul comes on Sunday")
    await write_edge(world, "of-paul", "entity:paul", "about")
    assert "entity:paul" in await _reached(world, "of-paul")
    [boat] = await _linked(world, "first-talk", "Paul")
    assert boat != "entity:paul"
    assert not {"entity:paul", "of-paul"} & await _reached(world, boat)


async def _played(world: Any, person: str, title: str) -> str:
    """A game somebody of the unit played, as the store of play records it."""
    persons = replace(world.persons, index={**world.persons.index, ("ea", person): person})
    clock = {"now": AT}
    store = SqlActivityStore(world.engine, Registration(
        RegistrationScope(world.policy, persons), RuntimeRevisions({}, world.policy, persons),
        clock=lambda: clock["now"]))
    for second in range(0, 1200, 60):
        clock["now"] = AT + timedelta(seconds=second)
        await store.record(ActivityObservation(
            "ea", person, clock["now"], "observed", "online", (Activity("playing", title),), ()))
    async with world.engine.connect() as conn:
        return (await conn.scalars(sa.select(ENTITY.c.id).where(
            ENTITY.c.pointer_kind == "source"))).one()


async def test_a_game_that_is_played_meets_what_names_it_and_never_before_a_guest(world) -> None:
    game = await _played(world, PERSON, "Lantern  Bay")
    said = await world.exchange("first-talk")
    await _picture(world, "a-picture", said)
    named = "lantern bay"
    [bay] = await _linked(world, "first-talk", named)
    assert await _linked(world, "a-picture", named) == [bay] and bay != game
    assert game in await _reached(world, "first-talk")
    assert {bay, "first-talk", "a-picture"} <= await _reached(world, game)
    # That somebody plays it is nothing for a guest, and neither is that it is known at all.
    assert game not in await _reached(world, "first-talk", WITH_A_GUEST)


async def test_a_picture_leads_to_nobody_it_is_from(world) -> None:
    """The guard stands: a walk that comes to an item does not go on to its people and rooms."""
    await world.entity("somebody", pointer_kind="identity", pointer_ref=PERSON)
    await world.item("its-message")
    await _picture(world, "a-picture", "its-message")
    await write_edge(world, "a-picture", "somebody", "about")
    [hall] = await _linked(world, "a-picture", HALL)
    reached = await _reached(world, "a-picture")
    assert hall in reached and "somebody" not in reached


@pytest.fixture
async def alike(world: Any) -> Any:
    """What the step by name brings from one thing, as `reader` may see it."""
    async def step(thing: str, reader: ReadingRoom, cap: int) -> set[str]:
        lineage = world.service()._reader
        async with lineage.open_retrieval(reader, frozenset(), None, BOUNDS, AT) as graph:
            onward, _ = await read_alike(graph._read, (thing,), cap)
            return onward[thing]
    return step


async def test_the_step_by_name_brings_the_newest_talks_and_no_more_than_it_may(
    world, alike,
) -> None:
    talks = [f"talk-{index}" for index in range(6)]
    for index, talk in enumerate(talks):
        await world.exchange(talk, at=AT + timedelta(minutes=index))
    # The one that was linked first is the newest: its own time counts.
    for talk in reversed(talks):
        [hall] = await _linked(world, talk, HALL)
    assert await alike(hall, GROUP, 2) == {hall, *talks[4:]}
    assert await _reached(world, hall, fan_out=3, depth=1) == {hall, *talks[3:]}
    # What a reader may not know of takes no place of what they may.
    for index in range(4):
        await world.exchange(f"small-{index}", room=SMALL, at=AT + timedelta(hours=1 + index))
        [few] = await _linked(world, f"small-{index}", HALL)
    assert await alike(hall, GROUP, 2) == {hall, *talks[4:]}
    assert await alike(hall, FEW, 2) == {few, "small-2", "small-3"}


async def test_a_walk_that_meets_no_thing_asks_for_none(world, monkeypatch) -> None:
    asked: list[tuple[str, ...]] = []

    async def counted(read: Any, things: tuple[str, ...], cap: int) -> Any:
        asked.append(things)
        return await read_alike(read, things, cap)

    monkeypatch.setattr(retrieval_store, "read_alike", counted)
    await world.entity("somebody", pointer_kind="identity", pointer_ref=PERSON)
    await world.exchange("first-talk")
    await write_edge(world, "first-talk", "somebody", "about")
    await _reached(world, "somebody")
    await _reached(world, "first-talk")
    assert not asked
    [hall] = await _linked(world, "first-talk", HALL)
    await _reached(world, "first-talk")
    assert asked == [(hall,)]


async def test_a_busy_person_beside_a_thing_does_not_hide_what_names_it(world) -> None:
    """Both are reached at once, and the edges of a person alone would fill the read."""
    await world.entity("somebody", pointer_kind="identity", pointer_ref=PERSON)
    for talk in ("first-talk", "second-talk"):
        await world.exchange(talk)
        await _linked(world, talk, HALL)
    await write_edge(world, "first-talk", "somebody", "about")
    async with world.engine.begin() as conn:
        rows = [{"id": f"post-{index:03}", "unit": UNIT} for index in range(90)]
        await conn.execute(sa.insert(REGISTRY), [
            {**row, "kind": "item", "table_name": "social_item"} for row in rows])
        edges = [{"id": f"a-edge-{index:03}", "unit": UNIT, "kind": "edge", "basis": "computed",
                  "state": "live", "exposure": "internal", "writer": "fixture", "type": "about",
                  "src_id": row["id"], "dst_id": "somebody", "asserted_at": AT}
                 for index, row in enumerate(rows)]
        await conn.execute(sa.insert(REGISTRY), [
            {"id": edge["id"], "unit": UNIT, "kind": "edge", "table_name": "edge"}
            for edge in edges])
        await conn.execute(sa.insert(EDGE), edges)
        await conn.execute(sa.insert(SOCIAL_ITEM), [{
            "graph_id": row["id"], "unit": UNIT, "network": "instagram", "item_id": row["id"],
            "account": "fixture", "source_kind": "post", "person": PERSON, "identities": [PERSON],
            "origin": "poll", "taken_at": AT, "seen_at": AT, "occurred_at": AT, "asserted_at": AT,
        } for row in rows])
    assert "second-talk" in await _reached(world, "first-talk", rows=16, fan_out=4)


async def test_a_request_holds_one_groups_talks_and_the_names_of_that_group_alone(world) -> None:
    await _say_privately(world, "private-talk", body="The surprise at Elm Court")
    await world.exchange("small-talk", "Our plan for Birch House", room=SMALL)
    await world.exchange("old-talk", "Again at Cedar Hall")
    await _linked(world, "private-talk", COURT, private=True)
    await _linked(world, "small-talk", "Birch House")
    await _linked(world, "old-talk", HALL)
    await _say_privately(world, "private-late", body="Something for the holder alone")
    for talk, room in (("group-late", ROOM), ("small-late", SMALL)):
        await world.exchange(talk, f"Generated words of {talk}", room=room)
    model = Model(lambda _: [])
    await _name(world, model, "group-late", "small-late", "private-late")
    group, small = sorted(model.prompts, key=lambda prompt: "small-late" in prompt)
    assert "group-late" in group and f'name="{HALL}"' in group
    assert "small-late" in small and 'name="Birch House"' in small
    for prompt, others in ((group, ("small-late", "Birch House")), (small, ("group-late", HALL))):
        assert not [word for word in (*others, COURT, "holder alone", "surprise")
                    if word in prompt]
    # The holder's own chat is asked about by itself.
    await _name(world, model, "private-late", private=True)
    assert f'name="{COURT}"' in model.prompts[-1] and HALL not in model.prompts[-1]


async def test_what_is_too_short_or_a_sticker_or_holds_a_secret_is_not_asked_about(world) -> None:
    await world.exchange("secret-talk", "The key is fixture-secret", room=SMALL)
    said = await world.exchange("short-talk", f"ok! [sticker {'0' * 6}]",
                                sender_name="Generated Sender")
    await _picture(world, "a-sticker", said)
    model = Model(lambda _: [HALL])
    assert await _name(world, model, "short-talk", said, "a-sticker", "secret-talk") == {}
    assert not model.prompts


async def test_a_run_asks_so_much_and_no_more_and_a_groups_first_before_anothers_second(
    world, monkeypatch,
) -> None:
    monkeypatch.setattr(named_things, "MOST_ITEMS", 2)
    monkeypatch.setattr(named_things, "MOST_REQUESTS", 2)
    for index in range(5):
        await world.exchange(f"talk-{index}", f"group {index}", at=AT + timedelta(hours=index))
    await world.exchange("small-talk", "small one", room=SMALL)
    model = Model(lambda _: [])
    assert await _name(world, model, *(f"talk-{n}" for n in range(5)), "small-talk") == {
        "nothing": 2}
    # The newest are asked about first.
    assert [[text.partition(": ")[2] for text in asked] for asked in model.texts()] == [
        ["group 4", "group 3"], ["small one"]]


@pytest.mark.parametrize(("said", "outcome"), [
    ("no list", "unreadable"),
    ({"items": [{"n": 7, "things": [{"kind": "place", "name": HALL}]}]}, "nothing"),
    ({"items": [{"n": 1, "things": "Cedar Hall"}]}, "nothing"),
    ({"items": [{"n": 1, "things": [
        {"kind": "person", "name": "Paul"}, {"kind": "place", "name": "「」"}, "Cedar Hall",
        {"kind": "place", "name": 3}, {"kind": "place", "name": "x" * 90}]}]}, "nothing"),
    (ConnectionError("generated"), "failed"),
], ids=["no-answer", "no-such-text", "no-names", "no-things", "away"])
async def test_an_answer_that_says_nothing_of_use_writes_nothing(world, said, outcome) -> None:
    await world.exchange("first-talk")
    before = await _written(world)

    class Odd(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            self.prompts.append(prompt)
            if isinstance(said, Exception):
                raise said
            return self.answer(said)

    model = Odd(lambda _: [])
    assert await _name(world, model, "first-talk") == {outcome: 1}
    assert len(model.prompts) == 1 and await _written(world) == before


@pytest.mark.parametrize("what", ["forgotten", "gone-on"])
async def test_what_changed_while_the_model_thought_is_not_named_by_what_it_said(
    world, what,
) -> None:
    talk = await _talk(world, "m1", "m2")

    class Slow(Model):
        async def complete(self, *, system: str, prompt: str) -> Any:
            if what == "forgotten":
                await _forget(world, "m2")
            else:
                await _talk(world, "m3")
            return await super().complete(system=system, prompt=prompt)

    assert await _name(world, Slow(lambda _: [HALL]), talk) == {"nothing": 1}
    assert not await _about(world, talk)


async def test_no_more_than_four_names_of_one_text_are_kept(world) -> None:
    await world.exchange("first-talk")
    assert len(await _linked(world, "first-talk", *(f"Thing {n}" for n in range(6)))) == 4


async def test_only_what_came_in_with_a_wake_is_named(world) -> None:
    """The write asks for a wake's authority again, as for any other write."""
    await world.exchange("first-talk")
    model = Model(lambda _: [HALL])
    assert await _name(world, model, "first-talk", occasion="proactive") == {}
    assert not model.prompts and not await _about(world, "first-talk")


async def test_a_wake_that_ends_well_leaves_its_talk_joined_to_what_it_is_about(world) -> None:
    said = await world.exchange("first-talk", "Pizza at Cedar Hall?")
    wake = claim(observation(said))
    closed = await runner(world, WakeModel([])).run(wake)
    model, metrics = Model(lambda _: [HALL]), Metrics()
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    naming = wire.thing_naming(
        world.engine, access, LineagePolicy.from_policy(world.policy, access=access),
        world.policy, service(world, slots(world), access=access), model, metrics, lambda _: None)
    instructions = DreamerInstructions(Path("nora/prompts/reflection"), metrics=metrics)
    await WakeThings(naming, instructions, metrics).name(wake, closed)
    [hall] = (await _about(world, "first-talk")).values()
    async with world.engine.connect() as conn:
        row = (await conn.execute(sa.select(ENTITY).where(ENTITY.c.id == hall))).one()
    # It is the wake's write, by an instruction of its own.
    assert row._mapping["pass"] == wake.pass_id
    assert row.rev_instruction == instruction_sha256(instructions.objective_body("name-things"))
