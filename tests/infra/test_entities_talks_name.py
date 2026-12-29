"""Before a wake reads, a talk, a picture and a post are joined to the things they name, one for
each group of people, and a wake finds what else names them. With a scripted model, through
admission and the ordinary retrieval, on real Postgres. People, rooms and things are invented."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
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
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.activity_schema import EVENT, SESSION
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
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory import ActAuthority, ReadingRoom, act_pass, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.wake_questions import SqlWakeQuestions
from nora.memory.domain.retrieval import RetrievalResult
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

SMALL = "retrieval-small"
#: As the reflection runs: over the whole unit, with nobody there.
ALONE = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
GROUP = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON, OTHER})))
WITH_A_GUEST = replace(GROUP, live=LiveRoom(frozenset({PERSON, OTHER}), unnamed=1))
FEW = ReadingRoom("signal", SMALL, LiveRoom(frozenset({PERSON})))
#: The one private chat with Nora that a unit holds.
PRIVATE = ReadingRoom(PORTAL, OTHER, LiveRoom(frozenset({OTHER})))
HALL, COURT, ASKS = "Cedar Hall", "Elm Court", "Generated instruction"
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
    """Answers each request with what `names` says of a text, and keeps what it was asked. What
    follows the first name in `Cedar Hall|the hall` is what else the thing is called."""

    def __init__(self, names: Callable[[str], Sequence[str]]) -> None:
        self._names = names
        self.prompts: list[str] = []
        self.systems: set[str] = set()

    def texts(self) -> list[list[str]]:
        return [re.findall(r'<text n="\d+">(.*?)</text>', prompt, re.S) for prompt in self.prompts]

    async def complete(self, *, system: str, prompt: str) -> Any:
        self.prompts.append(prompt)
        self.systems.add(system)
        return self.answer({"items": [
            {"n": n, "entities": [
                {"kind": "subject", "name": name, **({"also": also} if also else {})}
                for name, *also in (called.split("|") for called in self._names(text))]}
            for n, text in enumerate(self.texts()[-1], 1)]})

    @staticmethod
    def answer(said: object, finish_reason: str = "stop") -> Any:
        return SimpleNamespace(content=json.dumps(said), finish_reason=finish_reason,
                               input_tokens=None, output_tokens=None)


def _naming(world: Any, model: Any, metrics: Metrics) -> Any:
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    wire.tell_acquaintances(world.engine, access)
    return wire.entity_naming(
        world.engine, access, LineagePolicy.from_policy(world.policy, access=access),
        world.policy, service(world, slots(world), access=access), model, metrics,
        lambda text: "secret" if "fixture-secret" in text else None, lambda: ASKS)


def _went(metrics: Metrics) -> dict[str, float]:
    return {outcome: count for outcome in ("named", "nothing", "unreadable", "failed", "timeout")
            if (count := metrics.get("nora_entity_naming_total", outcome=outcome))}


async def _name(
    world: Any, model: Any, *came_in: str, private: bool = False, most: int = 8,
    at: datetime = AT + timedelta(days=1), **context: Any,
) -> dict[str, float]:
    """What the step does in a pass over the unit, or in one of the private chat."""
    metrics = Metrics()
    room = f"{PORTAL}:{OTHER}" if private else None
    await _naming(world, model, metrics).name(
        replace(WAKE, room=room, room_is_dm=private, **context), PRIVATE if private else ALONE,
        came_in, now=at, most=most)
    return _went(metrics)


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


async def _met(
    world: Any, source: str, room: ReadingRoom = GROUP, *, ceiling: datetime | None = None,
    message: str = "", **bounds: Any,
) -> list[str]:
    """What a wake finds beside its walk when `source` came in: nothing here has a vector."""
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    wire.tell_acquaintances(world.engine, access)
    questions = SqlWakeQuestions(
        world.engine, access, LineagePolicy.from_policy(world.policy, access=access), "no-model")
    came_in = source if source.endswith(("post", "picture")) else message or f"{source}-message"
    result = await questions.add_to(
        RetrievalResult("ok", replace(BOUNDS, ceiling=ceiling, **bounds)), (came_in,), room,
        frozenset(), None, AT + timedelta(days=1), asyncio.get_running_loop().time() + 10)
    assert result.cause == "question_without_vector"
    return [row.graph_id for row in result.rows]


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
    for reader in (FEW, ALONE):
        assert await _met(world, "group-talk", reader) == ["small-talk"]
        assert await _met(world, "small-talk", reader) == ["group-talk"]
    # The group learns nothing of the smaller room, and those of a third room of neither.
    assert await _met(world, "group-talk") == []
    third = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))
    await world.exchange("third-talk", room=OTHER_ROOM, person=OTHER)
    await _linked(world, "third-talk", HALL)
    assert "small-talk" not in await _met(world, "third-talk", third)
    assert "small-talk" not in await _met(world, "group-talk", PRIVATE)


async def test_what_is_named_in_a_private_chat_meets_the_group_for_its_holder_alone(world) -> None:
    await _say_privately(world, "private-talk")
    for talk in ("group-talk", "late-talk"):
        await world.exchange(talk)
    [theirs] = await _linked(world, "private-talk", HALL, private=True)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == theirs).values(
            aliases=["the hideout"]))
    await _linked(world, "group-talk", HALL)
    await _linked(world, "late-talk", "the hideout")
    # That both are one place only the private chat says.
    for reader in (GROUP, ALONE):
        for talk in ("group-talk", "late-talk"):
            assert await _met(world, talk, reader) == []
    assert await _met(world, "group-talk", PRIVATE) == ["private-talk"]
    assert set(await _met(world, "private-talk", PRIVATE)) == {"group-talk", "late-talk"}


async def test_a_link_only_a_private_chat_made_leads_nowhere_for_the_group(world) -> None:
    """Talk and thing are the group's, but that the one is about the other it does not know."""
    for talk in ("group-talk", "late-talk"):
        await world.exchange(talk)
    [hall] = await _linked(world, "group-talk", HALL)
    await write_edge(world, "late-talk", hall, "about", origin_room=f"{PORTAL}:{OTHER}",
                     exposure="internal", identities=[OTHER], lineage=Lineage.of(
                         {ROW: (said_in(f"{PORTAL}:{OTHER}"),)}).to_json())
    for talk in ("group-talk", "late-talk"):
        assert await _met(world, talk) == await _met(world, talk, ALONE) == []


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
    assert await _met(world, other, message="n1") == [talk]
    await take(world, gone)
    assert await _state(world, ENTITY, ENTITY.c.id == hall) == {"tombstoned"}
    assert await _state(world, ENTITY, ENTITY.c.id == court) == {"admitted"}
    assert await _state(world, EDGE, EDGE.c.src_id == talk, EDGE.c.basis == "inferred") == {
        "retired"}
    assert await _reached(world, court) == {court, other, "n1"}
    # The talk goes on without the message, and what it named is no way to it any more.
    assert await _met(world, other, message="n1") == []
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
    assert await _met(world, "second-talk") == []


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
    for source in ("their-post", "first-talk"):
        await _linked(world, source, HALL)
    assert await _met(world, "first-talk") == ["their-post"]
    assert await _met(world, "their-post") == ["first-talk"]
    assert await _met(world, "first-talk", WITH_A_GUEST) == []
    world.persons = replace(world.persons, _social_off=frozenset({OTHER}))
    assert await _met(world, "first-talk") == []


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
    assert await _met(world, "first-talk") == []
    assert await _met(world, "first-talk", ALONE) == ["their-post"]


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
    assert await _met(world, "first-talk") == []


async def _played(world: Any, person: str, title: str) -> dict[str, list[str]]:
    """Two rounds of a game somebody of the unit played, as the store of play records them."""
    persons = replace(world.persons, index={**world.persons.index, ("ea", person): person})
    clock = {"now": AT}
    store = SqlActivityStore(world.engine, Registration(
        RegistrationScope(world.policy, persons), RuntimeRevisions({}, world.policy, persons),
        clock=lambda: clock["now"]))
    for minute in range(140):
        clock["now"] = AT + timedelta(minutes=minute)
        plays = () if 20 <= minute < 120 else (Activity("playing", title),)
        await store.record(ActivityObservation(
            "ea", person, clock["now"], "observed", "online", plays, ()))
    async with world.engine.connect() as conn:
        return {table.name: list(await conn.scalars(sa.select(table.c.graph_id)))
                for table in (EVENT, SESSION)}


async def test_of_a_game_somebody_plays_the_last_is_met_and_never_before_a_guest(
    world,
) -> None:
    play = await _played(world, PERSON, "Lantern  Bay")
    assert {table: len(ids) for table, ids in play.items()} == {
        "activity_event": 3, "activity_session": 2}
    said = await world.exchange("first-talk")
    await _picture(world, "a-picture", said)
    for source in ("first-talk", "a-picture"):
        await _linked(world, source, "lantern bay")
    # Every start, end and round names the game, and would leave the talks no place.
    met = await _met(world, "first-talk")
    assert len(met) == 2 and "a-picture" in met
    assert set(met) - {"a-picture"} <= {id_ for ids in play.values() for id_ in ids}
    # That somebody plays it is nothing for a guest.
    assert await _met(world, "first-talk", WITH_A_GUEST) == ["a-picture"]


async def test_a_picture_leads_to_nobody_it_is_from(world) -> None:
    """The guard stands: a walk that comes to an item does not go on to its people and rooms."""
    await world.entity("somebody", pointer_kind="identity", pointer_ref=PERSON)
    await world.item("its-message")
    await _picture(world, "a-picture", "its-message")
    await write_edge(world, "a-picture", "somebody", "about")
    [hall] = await _linked(world, "a-picture", HALL)
    reached = await _reached(world, "a-picture")
    assert hall in reached and "somebody" not in reached


async def test_the_newest_that_name_a_thing_are_found_and_no_more_than_the_bound(world) -> None:
    talks = [f"talk-{index}" for index in range(6)]
    for index, talk in enumerate(talks):
        await world.exchange(talk, at=AT + timedelta(minutes=index))
    # The one that was linked first is the newest: its own time counts.
    for talk in reversed(talks):
        await _linked(world, talk, HALL)
    assert await _met(world, "talk-0") == talks[:0:-1]
    assert await _met(world, "talk-0", fan_out=2) == talks[5:2:-1]
    # Nor does it take a place itself.
    assert await _met(world, "talk-5", fan_out=2) == talks[4:1:-1]
    # What a reader may not know of takes no place of what they may.
    for index in range(4):
        await world.exchange(f"small-{index}", room=SMALL, at=AT + timedelta(hours=1 + index))
        await _linked(world, f"small-{index}", HALL)
    assert await _met(world, "talk-0", fan_out=2) == talks[5:2:-1]
    assert await _met(world, "talk-0", FEW, fan_out=2) == ["small-3", "small-2", "small-1"]


async def test_a_read_at_a_clock_goes_by_the_links_of_that_time_alone(world) -> None:
    for talk, hours in (
            ("first-talk", 0), ("second-talk", 0), ("late-talk", 4), ("last-talk", 5)):
        await world.exchange(talk, at=AT + timedelta(hours=hours))
    for talk, hours in (("first-talk", 1), ("second-talk", 2), ("late-talk", 5),
                        ("last-talk", 5)):
        await _name(world, Model(lambda _: [HALL]), talk, at=AT + timedelta(hours=hours))
    # What came later takes no place either.
    for fan_out in (1, 8):
        assert await _met(world, "first-talk", ceiling=AT + timedelta(hours=3),
                          fan_out=fan_out) == ["second-talk"]
    assert len(await _met(world, "first-talk")) == 3
