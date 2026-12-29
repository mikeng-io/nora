"""Reflection joins a talk, a picture and a post to the things they name. Through `graph_propose`,
on real Postgres. The people, rooms and things are invented."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.domain.lineage import ACQUAINTANCE, PRESENCE, ROW, SOCIAL, Lineage, LineageEntry, LiveRoom
from nora.domain.lineage import message as said_in
from nora.infra.sql.activity import game_pointer
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_retention import hide_message_in
from nora.infra.sql.schema import MESSAGES, SOCIAL_ITEM
from nora.memory import ActAuthority, ReadingRoom, act_pass, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.app.act_scope import pass_shown
from nora.persons import Life360Membership
from nora.policy import Conversation, Policy
from tests.infra.test_graph_propose import WAKE, propose
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import SCOPE
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario

SMALL = "retrieval-small"
#: As the reflection runs: over the whole unit, with nobody there.
ALONE = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
GROUP = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON, OTHER})))
HALL = {"what": "place", "name": "Cedar Hall"}
INFERRED = {"basis": "inferred", "reasoning": "told", "confidence": "high"}


@pytest.fixture
def world(scenario: Any) -> Any:
    """`ROOM` holds both people, `SMALL` one of them, `OTHER_ROOM` the other, `DM` is private."""
    people = {ROOM: {PERSON, OTHER}, SMALL: {PERSON}, OTHER_ROOM: {OTHER}, DM: {OTHER}}
    rooms = tuple(
        Conversation("signal", frozenset({key}), frozenset(who), primary_id=key, unit=UNIT)
        for key, who in people.items())
    scenario.policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    return scenario


async def _answer(
    world: Any, source: str, *things: dict[str, Any], room: str | None = None,
) -> dict[str, Any]:
    """What `link_things` answers a pass over the unit, or one in a private chat."""
    place = ALONE if room is None else ReadingRoom("signal", room, LiveRoom(frozenset({OTHER})))
    context = replace(WAKE, room=None if room is None else f"signal:{room}")
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    wire.tell_acquaintances(world.engine, access)
    with act_pass(ActAuthority(UNIT, pass_context=context), shown=frozenset({source})):
        answer = await propose(world, [
            {"op": "link_things", "source": source, "things": list(things)},
        ], replace(SCOPE, room=place), access=access)
        [entry] = answer["operations"]
        assert {one["id"] for one in entry.get("things", ())} <= pass_shown()
    return entry


async def _linked(world: Any, source: str, *things: dict[str, Any], **where: Any) -> list[str]:
    entry = await _answer(world, source, *things, **where)
    assert entry["status"] == "admitted", entry
    assert [one["name"] for one in entry["things"]] == [one["name"] for one in things]
    return [one["id"] for one in entry["things"]]


async def _reached(world: Any, start: str, room: ReadingRoom = GROUP, **bounds: Any) -> set[str]:
    result = await world.service().retrieve(room, references(start), replace(BOUNDS, **bounds))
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


async def test_the_answer_shows_what_else_a_known_thing_is_in(world) -> None:
    await world.exchange("first-talk", person=PERSON)
    await world.exchange("second-talk", person=OTHER)
    assert "neighbourhood" not in await _answer(world, "first-talk", HALL)
    found = (await _answer(world, "second-talk", HALL))["neighbourhood"]
    assert {"first-talk", "second-talk"} <= {id_ for _, id_ in found["keys"]}


async def test_a_message_stands_for_the_talk_it_is_in(world) -> None:
    said = await world.exchange("first-talk", "Pizza at Cedar Hall?")
    [hall] = await _linked(world, said, HALL)
    assert await _linked(world, "first-talk", HALL) == [hall]
    async with world.engine.connect() as conn:
        assert list(await conn.scalars(sa.select(EDGE.c.src_id).where(
            EDGE.c.dst_id == hall, EDGE.c.type == "about"))) == ["first-talk"]


@pytest.mark.parametrize("again", [
    {"what": "place", "name": "cedar  HALL"},
    {"what": "place", "name": "the hall"},
    {"what": "subject", "name": "Our place", "aliases": ["Cedar Hall"]},
], ids=["other-letters", "its-alias", "an-alias-that-is-its-name"])
async def test_a_thing_is_found_by_any_of_its_names(world, again) -> None:
    await world.exchange("first-talk")
    await world.exchange("second-talk")
    held = await _linked(world, "first-talk", {**HALL, "aliases": ["The Hall"]})
    assert await _linked(world, "second-talk", again) == held


async def test_asked_twice_nothing_is_written(world) -> None:
    await world.exchange("first-talk")
    things = HALL, {"what": "subject", "name": "The new logo"}
    held = await _linked(world, "first-talk", *things)
    before = await _written(world)
    assert await _linked(world, "first-talk", *things, HALL) == [*held, held[0]]
    assert await _written(world) == before


@pytest.mark.parametrize("elsewhere", [DM, OTHER_ROOM], ids=["private-chat", "another-group"])
async def test_a_thing_known_where_the_talks_people_are_not_is_neither_used_nor_told_of(
    world, elsewhere,
) -> None:
    await world.exchange("their-talk", room=elsewhere, person=OTHER, dm=elsewhere == DM)
    await world.exchange("first-talk")
    await world.exchange("control-talk")
    [theirs] = await _linked(
        world, "their-talk", {**HALL, "aliases": ["the hideout"]},
        **({"room": DM} if elsewhere == DM else {}))
    ours, control = (await _answer(world, "first-talk", HALL),
                     await _answer(world, "control-talk", {"what": "place", "name": "Elm Court"}))
    [made] = [one["id"] for one in ours["things"]]
    assert made != theirs
    assert theirs not in str(ours) and "hideout" not in str(ours)
    # It reads as the answer about a thing that nobody named before.
    assert ours.keys() == control.keys() and ours["note"] == control["note"]
    here, there = await _reached(world, "first-talk"), await _reached(
        world, "their-talk", ReadingRoom("signal", elsewhere, LiveRoom(frozenset({OTHER}))))
    assert made in here and not {theirs, "their-talk"} & here
    assert theirs in there and "first-talk" not in there


async def test_a_thing_of_a_group_is_used_by_fewer_of_its_people_and_not_the_other_way(
    world,
) -> None:
    for talk, room in (("group-talk", ROOM), ("small-talk", SMALL), ("late-talk", ROOM)):
        await world.exchange(talk, room=room)
    [hall] = await _linked(world, "group-talk", HALL)
    assert await _linked(world, "small-talk", HALL) == [hall]
    [court] = await _linked(world, "small-talk", {"what": "place", "name": "Elm Court"})
    assert await _linked(world, "late-talk", {"what": "place", "name": "Elm Court"}) != [court]
    # The group learns nothing of the smaller room by the thing they share.
    assert "small-talk" not in await _reached(world, hall)
    assert "small-talk" in await _reached(
        world, hall, ReadingRoom("signal", SMALL, LiveRoom(frozenset({PERSON}))))


async def test_a_private_chat_joins_what_its_holder_may_know_and_shows_it_to_nobody(world) -> None:
    await world.exchange("group-talk")
    await world.exchange("private-talk", room=DM, dm=True, person=OTHER)
    [hall] = await _linked(world, "group-talk", HALL)
    assert await _linked(world, "private-talk", HALL, room=DM) == [hall]
    assert "private-talk" not in await _reached(world, hall)
    assert "private-talk" not in await _reached(world, hall, ALONE)
    assert "group-talk" in await _reached(
        world, "private-talk", ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))))


async def test_a_new_thing_has_the_limits_of_its_talk_and_rests_on_it(world) -> None:
    await world.exchange("small-talk", room=SMALL)
    [hall] = await _linked(world, "small-talk", HALL)
    async with world.engine.connect() as conn:
        row = (await conn.execute(sa.select(ENTITY).where(ENTITY.c.id == hall))).one()
        assert list(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == hall, EDGE.c.type == "cites"))) == ["small-talk"]
    assert (row.origin_room, row.basis, row.name) == (f"signal:{SMALL}", "inferred", "Cedar Hall")
    assert set(Lineage.from_json(row.lineage).entries()) == {said_in(f"signal:{SMALL}")}
    refused = await world.service().retrieve(GROUP, references(hall), BOUNDS)
    assert refused.status == "nothing_found"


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
    [hall, court] = await _linked(world, talk, HALL, {"what": "place", "name": "Elm Court"})
    assert await _linked(world, other, {"what": "place", "name": "Elm Court"}) == [court]
    await take(world, gone)
    assert await _state(world, ENTITY, ENTITY.c.id == hall) == {"retired"}
    assert await _state(world, ENTITY, ENTITY.c.id == court) == {"admitted"}
    assert await _state(world, EDGE, EDGE.c.src_id == talk, EDGE.c.basis == "inferred") == {
        "retired"}
    assert await _reached(world, court) == {court, other, "n1"}
    # The next to name it finds nothing of what is gone.
    assert await _linked(world, other, HALL) != [hall]


async def _picture(world: Any, key: str, said: str) -> None:
    async with world.engine.begin() as conn:
        message = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.graph_id == said))).mappings().one()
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
    [hall] = await _linked(world, "a-picture", HALL)
    assert "a-picture" in await _reached(world, hall)
    [court] = await _linked(world, "a-picture", {"what": "place", "name": "Elm Court"})
    await _linked(world, "first-talk", HALL)
    await _forget(world, "its-message", delete_now=delete_now)
    assert await _state(world, ENTITY, ENTITY.c.id == court) == {"retired"}
    assert await _reached(world, hall) == {hall, "first-talk", "first-talk-message"}


async def test_a_post_and_a_talk_share_a_thing_until_its_author_wants_no_posts_read(world) -> None:
    for post, who in (("their-post", OTHER), ("our-post", PERSON)):
        await world.social(post, who)
    for talk in ("first-talk", "second-talk"):
        await world.exchange(talk)
    [hall] = await _linked(world, "their-post", HALL)
    assert await _linked(world, "our-post", HALL) == [hall]
    assert await _linked(world, "first-talk", HALL) == [hall]
    world.persons = replace(world.persons, _social_off=frozenset({OTHER}))
    assert await _linked(world, "second-talk", HALL) != [hall]


async def test_a_thing_that_tells_where_somebody_was_is_not_used_for_a_talk(world) -> None:
    # They share where they are with this room; a smaller one that reads its talk may be told less.
    world.policy = Policy(tuple(replace(room, location=True) for room in world.policy.rooms()))
    world.persons = replace(world.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),))
    where = Lineage.of({ROW: (LineageEntry(SOCIAL, PERSON), LineageEntry(PRESENCE, PERSON))})
    await world.entity("their-place", name="Cedar Hall", **INFERRED,
                       lineage=where.to_json())
    await world.exchange("first-talk")
    assert await _linked(world, "first-talk", HALL) != ["their-place"]
    # The same person's next post from there tells no more than the first did.
    for post in ("first-post", "second-post"):
        await world.social(post, PERSON, location="Cedar Hall")
    assert await _linked(world, "first-post", HALL) == ["their-place"]
    assert await _linked(world, "second-post", HALL) == ["their-place"]


@pytest.mark.parametrize("named", [
    {"what": "subject", "name": "Fixture other reader"},
    {"what": "subject", "name": "The organiser", "aliases": ["fixture OTHER reader"]},
], ids=["by-name", "by-alias"])
async def test_the_name_of_a_person_is_refused_and_nothing_is_written(world, named) -> None:
    await world.exchange("first-talk")
    before = await _written(world)
    entry = await _answer(world, "first-talk", HALL, named)
    assert (entry["status"], entry["reason"]) == ("refused", "names_a_person")
    assert entry["note"].startswith(f"{named['name']} is a person here. Leave them out")
    assert await _written(world) == before


@pytest.mark.parametrize("room", [ROOM, OTHER_ROOM], ids=["known-here", "known-elsewhere"])
async def test_somebody_who_is_no_member_is_a_person_only_where_they_are_known(world, room) -> None:
    told = Lineage.of({ROW: (said_in(f"signal:{room}"), LineageEntry(ACQUAINTANCE, "entity:paul"))})
    await world.entity("entity:paul", name="Paul", **INFERRED, lineage=told.to_json())
    await world.exchange("first-talk")
    entry = await _answer(world, "first-talk", {"what": "subject", "name": "Paul"})
    if room == ROOM:
        assert entry["reason"] == "names_a_person"
    else:
        assert entry["status"] == "admitted" and "entity:paul" not in str(entry)


async def _game(world: Any, title: str) -> str:
    key = game_pointer(UNIT, title)
    await world.entity(key, pointer_kind="source", pointer_ref=key.partition("source:")[2])
    return key


async def test_a_game_that_code_knows_leads_to_what_names_it(world) -> None:
    game = await _game(world, "Lantern Bay")
    said = await world.exchange("first-talk")
    await world.exchange("second-talk")
    await _picture(world, "a-picture", said)
    named = {"what": "game", "name": "lantern bay"}
    for source in ("first-talk", "second-talk", "a-picture"):
        assert await _linked(world, source, named) == [game]
    assert {"first-talk", "second-talk", "a-picture"} <= await _reached(world, game)
    assert {game, "second-talk"} <= await _reached(world, "a-picture")
    # Only what is called a game is looked for among those that are played.
    assert await _linked(world, "first-talk", {**named, "what": "subject"}) != [game]


async def test_a_picture_leads_to_nobody_it_is_from(world) -> None:
    """The guard stands: a walk that comes to an item does not go on to its people and rooms."""
    await world.entity("somebody", pointer_kind="identity", pointer_ref=PERSON)
    await world.item("its-message")
    await _picture(world, "a-picture", "its-message")
    await write_edge(world, "a-picture", "somebody", "about")
    [hall] = await _linked(world, "a-picture", HALL)
    reached = await _reached(world, "a-picture")
    assert hall in reached and "somebody" not in reached


async def test_a_thing_brings_no_more_than_the_walk_may_fan_out(world) -> None:
    talks = [f"talk-{index}" for index in range(6)]
    for index, talk in enumerate(talks):
        await world.exchange(talk, at=AT + timedelta(minutes=index))
        await _linked(world, talk, HALL)
    async with world.engine.connect() as conn:
        hall = await conn.scalar(sa.select(ENTITY.c.id).where(ENTITY.c.name == "Cedar Hall"))
    # The newest come first.
    assert await _reached(world, hall, fan_out=3, depth=1) == {hall, *talks[3:]}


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


@pytest.mark.parametrize("things", [
    [], [HALL] * 9, [{"what": "person", "name": "Paul"}], [{"what": "place"}], ["Cedar Hall"],
    [{**HALL, "town": "Kyoto"}],
], ids=["none", "too-many", "a-person", "no-name", "no-kind", "unknown-field"])
async def test_things_that_cannot_be_read_are_sent_back_with_what_is_wanted(world, things) -> None:
    await world.exchange("first-talk")
    entry = await _answer(world, "first-talk", *things)
    assert (entry["status"], entry["field"]) == ("refused", "things")
    assert "each with what (place, game or subject)" in entry["note"]


async def test_only_what_people_said_or_showed_names_things(world) -> None:
    await world.claim("a-note")
    entry = await _answer(world, "a-note", HALL)
    assert (entry["status"], entry["field"]) == ("refused", "source")
    assert entry["note"] == "Give as source one talk, message, picture or post shown in this pass."
