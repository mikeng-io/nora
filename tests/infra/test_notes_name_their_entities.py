"""A note gives the places, games and subjects it is about by name, and its write finds or makes
their entities. Through `graph_propose`, as a reflection over the whole unit writes, on real
Postgres. People, rooms and things are invented."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.lineage import LiveRoom
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_DEED,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory import ActAuthority, ReadingRoom, act_pass
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.app.act_scope import pass_shown
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.infra.test_graph_propose import (
    NOW,
    PERSON,
    SCOPE,
    WAKE,
    about,
    claim_payload,
    surface,
    topic,
)
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    ROOM,
    SPOKEN,
    UNIT,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.test_room_tools import _call

ALONE = replace(SCOPE, room=ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
SHOWN = frozenset({"in-group", "later", "in-other", "in-private", "ben"})
HALL = {"name": "Cedar Hall", "town": "Kyoto"}


@pytest.fixture
async def world(scenario: Any) -> Any:
    for key, room, who in (("in-group", ROOM, PERSON), ("later", ROOM, PERSON),
                           ("in-other", OTHER_ROOM, OTHER)):
        await scenario.item(key, room=room, person=who, origin_room=f"signal:{room}")
    await scenario.item(
        "in-private", room=DM, person=OTHER, dm=True, origin_room=f"signal:{DM}")
    await scenario.entity("ben", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.entity("herself", pointer_kind="nora", pointer_ref="nora", name="nora")
    return scenario


def _thing(name: str, *aliases: str, **more: Any) -> dict[str, Any]:
    return {"what": "subject", "name": name, **({"aliases": [*aliases]} if aliases else {}), **more}


def _note(*things: dict[str, Any], cites: str = "in-group", **more: Any) -> dict[str, Any]:
    return claim_payload(**{"part": "situation", "sort": "noticed", "title": "Dinner",
                            "summary": "They ate.", "citations": [cites],
                            "entities": [*things], **more})


async def _write(
    world: Any, *notes: dict[str, Any], shown: Any = SHOWN, scope: Any = ALONE, **context: Any,
) -> list[dict[str, Any]]:
    everywhere = ActAuthority(UNIT, pass_context=replace(WAKE, room=None, **context))
    with act_pass(everywhere, shown=frozenset(shown)):
        [tool] = [one for one in surface(world).bind(scope, NOW, lambda: None)
                  if one.tool_name == "graph_propose"]
        answer = (await _call(tool, operations=[*notes]))["operations"]
        while asked := [n for n, one in enumerate(answer) if one.get("reason") == "entity_like"]:
            # What is listed is something else, so the note is sent again as it is.
            again = await _call(tool, operations=[notes[n] for n in asked])
            for n, entry in zip(asked, again["operations"], strict=True):
                answer[n] = entry
        named = {one["id"] for entry in answer for one in entry.get("entities", ())}
        assert named <= pass_shown()
    return answer


def _ids(entry: dict[str, Any]) -> dict[str, str]:
    assert entry["status"] == "admitted", entry
    return {one["name"]: one["id"] for one in entry.get("entities", ())}


def _both(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """Name and ID of each entity in the answer, where one name may stand for two."""
    assert entry["status"] == "admitted", entry
    return [(one["name"], one["id"]) for one in entry["entities"]]


async def _all(world: Any, statement: Any) -> list[Any]:
    async with world.engine.connect() as conn:
        return list((await conn.execute(statement)).all())


async def _things(world: Any) -> dict[str, Any]:
    """Each entity that is no pointer, by its ID."""
    return {row.id: row for row in await _all(world, sa.select(ENTITY).where(
        ENTITY.c.pointer_kind.is_(None)))}


async def _about(world: Any, note: str) -> list[str]:
    return sorted(row.dst_id for row in await _all(world, sa.select(EDGE.c.dst_id).where(
        EDGE.c.src_id == note, EDGE.c.type == "about", EDGE.c.state == "live")))


async def test_a_note_about_a_dinner_is_linked_to_its_place_and_its_dish_in_one_write(world):
    [note] = await _write(world, _note(
        _thing("noodles"), about=[about("ben")], sort="plan", places=[HALL]))
    ids = _ids(note)
    assert set(ids) == {"noodles", "Cedar Hall"}
    assert await _about(world, note["id"]) == sorted([*ids.values(), "ben"])
    things = await _things(world)
    [claim] = await _all(world, sa.select(CLAIM))
    for id_ in ids.values():
        made = things[id_]
        assert (made.origin_room, made.exposure, made.lineage, made.confidence, made.writer) == (
            claim.origin_room, claim.exposure, claim.lineage, claim.confidence, claim.writer)
        cited = await _all(world, sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == id_, EDGE.c.type == "cites"))
        assert [row.dst_id for row in cited] == ["in-group"]
    assert claim.identities == [PERSON]


async def test_places_alone_are_enough_and_said_twice_are_one(world):
    alone = _note(sort="plan", places=[HALL])
    del alone["entities"]
    [first] = await _write(world, alone)
    [again] = await _write(world, _note(
        _thing("cedar  hall", what="place"), places=[HALL], cites="later"))
    assert set(_ids(first).values()) == set(_ids(again).values()) == set(await _things(world))
    assert await _about(world, again["id"]) == [*await _things(world)]


async def test_the_same_name_and_another_name_of_it_find_the_same_entity(world):
    first, second, third = await _write(
        world, _note(_thing("the logo", "標誌")), _note(_thing("“The Logo”"), cites="later"),
        _note(_thing("標誌"), cites="later"))
    [id_] = await _things(world)
    assert [*_ids(first).values(), *_ids(second).values(), *_ids(third).values()] == [id_] * 3


async def test_two_entries_for_one_thing_are_one_link(world):
    [first] = await _write(world, _note(_thing("pizza", "皮薩")))
    [note] = await _write(world, _note(_thing("pizza"), _thing("皮薩"), cites="later"))
    assert await _about(world, note["id"]) == [*_ids(first).values()] == [
        row.dst_id for row in await _all(world, sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == note["id"], EDGE.c.type == "about"))]


async def test_an_id_says_that_two_names_are_one_thing(world):
    [first] = await _write(world, _note(_thing("pizza")))
    pizza = _ids(first)["pizza"]
    [second] = await _write(
        world, _note(_thing("皮薩", same_as=pizza), cites="later"), shown=SHOWN | {pizza})
    [third] = await _write(world, _note(_thing("皮薩"), cites="later"))
    assert _ids(second) == _ids(third) == {"皮薩": pizza}
    assert {id_: (row.name, row.aliases) for id_, row in (await _things(world)).items()} == {
        pizza: ("pizza", ["皮薩"])}


async def test_a_name_an_entity_lacks_is_added_and_it_is_searched_by_all_of_them(world):
    [first] = await _write(world, _note(_thing("hotpot", "火鍋")))
    pot = _ids(first)["hotpot"]
    s, h = GRAPH_SEARCH.c, ROW_HISTORY.c
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(s.graph_id == pot).values(
            embedded_at=1, embed_attempts=1, embed_error="fixture"))
    await _write(world, _note(_thing("邊爐", "binlo", "火鍋", same_as=pot), cites="later"),
                 shown=SHOWN | {pot})
    # Known by its name alone, it learns another one too, and none twice.
    await _write(world, _note(_thing("Hotpot", "打邊爐", "Binlo"), cites="later"))
    names = ["火鍋", "邊爐", "binlo", "打邊爐"]
    assert (await _things(world))[pot].aliases == names
    [found] = await _all(world, sa.select(
        s.text, s.embedding, s.embedded_at, s.embed_attempts).where(s.graph_id == pot))
    assert all(name in found.text for name in ("hotpot", *names))
    assert tuple(found)[1:] == (None, None, 0)  # To be embedded anew.
    kept = await _all(world, sa.select(h.image).where(h.table_name == "entity"))
    assert ["火鍋"] in [row.image.get("aliases") for row in kept]


PLACES = {"in-group": ROOM, "in-other": OTHER_ROOM, "in-private": DM}


@pytest.mark.parametrize("held, cites", [
    ("in-group", "in-other"), ("in-group", "in-private"), ("in-private", "in-group"),
])
async def test_a_note_of_another_room_makes_its_own_and_learns_nothing(world, held, cites):
    [first] = await _write(world, _note(_thing("pizza", "the usual"), cites=held))
    pizza = _ids(first)["pizza"]
    [note] = await _write(world, _note(_thing("pizza", "slices"), cites=cites))
    things, own = await _things(world), _ids(note)["pizza"]
    assert {id_: (row.aliases, row.origin_room) for id_, row in things.items()} == {
        pizza: (["the usual"], f"signal:{PLACES[held]}"),
        own: (["slices"], f"signal:{PLACES[cites]}")}
    assert await _about(world, note["id"]) == [own]


async def test_a_note_on_two_rooms_uses_the_entry_of_one_and_tells_it_no_name(world):
    [first] = await _write(world, _note(_thing("pizza")))
    pizza = _ids(first)["pizza"]
    wide = _note(_thing("pizza", "the secret order"), citations=["in-group", "in-other"])
    [by_name] = await _write(world, wide)
    [by_id] = await _write(world, {**wide, "entities": [_thing("皮薩", same_as=pizza)]},
                           shown=SHOWN | {pizza})
    assert _both(by_name) == [("pizza", pizza)] and _both(by_id) == [("皮薩", pizza)]
    things = await _things(world)
    assert [*things] == [pizza] and not things[pizza].aliases
    # The other way round, what is known of both rooms is not for one of them.
    [both] = await _write(world, {**wide, "entities": [_thing("wine")]})
    [alone] = await _write(world, _note(_thing("wine"), cites="later"))
    assert _ids(both)["wine"] != _ids(alone)["wine"]


async def test_an_id_from_another_room_links_the_note_to_both(world):
    """Nobody but who may know both follows the second link, and no name leaves its room."""
    [first] = await _write(world, _note(_thing("hotpot", "steamboat")))
    pot = _ids(first)["hotpot"]
    [note] = await _write(world, _note(
        _thing("火鍋", same_as=pot), cites="in-other", summary="They cooked at the table."),
        shown=SHOWN | {pot})
    [(name, own), (again, other)] = _both(note)
    assert (name, again, other) == ("火鍋", "火鍋", pot) and own != pot
    assert await _about(world, note["id"]) == sorted([own, pot])
    assert {id_: (row.name, row.aliases) for id_, row in (await _things(world)).items()} == {
        pot: ("hotpot", ["steamboat"]), own: ("火鍋", [])}
    here, there = (["message", None, f"signal:{room}"] for room in (ROOM, OTHER_ROOM))
    links = {row.dst_id: row.lineage for row in await _all(world, sa.select(EDGE).where(
        EDGE.c.src_id == note["id"], EDGE.c.type == "about"))}
    assert links[own] == [there] and sorted(links[pot]) == sorted([here, there])

    service = world.service()

    async def seen(reader: ReadingRoom, asked: RetrievalAnchors, how: str) -> tuple[set[str], str]:
        more = {} if how == "retrieve" else {
            "concerns": frozenset(), "as_of": None, "already_shown": frozenset(), "now": AT}
        result = await getattr(service, how)(reader, asked, BOUNDS, **more)
        return {row.graph_id for row in result.rows}, repr(result)

    group = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON})))
    others = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))
    for reader, mine, not_mine, words in (
        (others, {note["id"], own}, pot, ("hotpot", "steamboat")),
        (group, {first["id"], pot}, own, ("火鍋",)),
    ):
        walked, text = await seen(reader, references(*mine), "retrieve")
        assert mine <= walked and not_mine not in walked
        assert not any(word in text for word in (*words, not_mine))
        assert (await seen(reader, references(not_mine), "retrieve"))[0] == set()
        found, _ = await seen(reader, RetrievalAnchors(exact_terms=words[:1]), "search")
        assert not_mine not in found
    # A pass that reads for the other room alone is answered with nothing of the group.
    [answer] = await _write(
        world, _note(_thing("火鍋", same_as=pot), cites="in-other"),
        shown={"in-other", pot}, scope=replace(SCOPE, room=others))
    assert len(_both(answer)) == 2 and "火鍋" in str(answer["neighbourhood"])
    assert "hotpot" in str(note["neighbourhood"]), "the control: the whole unit may know both"
    assert not any(word in str(answer) for word in ("hotpot", "steamboat"))
    walked, _ = await seen(ALONE.room, references(note["id"]), "retrieve")
    assert {own, pot} <= walked, "the control: who may know both is led from one to the other"


@pytest.mark.parametrize("says, stays", [({}, 2), ({"entities": [_thing("wine")]}, 0)])
async def test_a_revision_keeps_both_or_gives_up_both(world, says, stays):
    [first] = await _write(world, _note(_thing("hotpot")))
    pot = _ids(first)["hotpot"]
    [note] = await _write(world, _note(_thing("火鍋", same_as=pot), cites="in-other"),
                          shown=SHOWN | {pot})
    change = _note(op="revise", base=note["id"], cites="in-other")
    del change["entities"]
    [again] = await _write(world, {**change, **says}, shown=SHOWN | {note["id"]})
    links = await _all(world, sa.select(EDGE).where(
        EDGE.c.src_id == again["id"], EDGE.c.type == "about",
        EDGE.c.dst_id.not_in([*_ids(again).values()])))
    assert len(links) == stays
    assert [len(row.lineage) for row in links if row.dst_id == pot] == [2] * (stays // 2)


async def test_what_a_private_note_is_said_to_be_about_later_stays_private(world):
    """The note keeps its private limits when a line of the group revises it, and so does what it
    names then."""
    [first] = await _write(world, _note(cites="in-private"))
    [second] = await _write(world, _note(
        _thing("the surprise"), op="revise", base=first["id"]), shown=SHOWN | {first["id"]})
    [made] = (await _things(world)).values()
    assert _ids(second) == {"the surprise": made.id}
    assert made.origin_room == f"signal:{DM}"


async def test_an_id_that_was_not_shown_is_refused_for_that_entry_alone(world):
    [first] = await _write(world, _note(_thing("pizza")))
    [second] = await _write(world, _note(
        _thing("pizza", same_as=_ids(first)["pizza"]), _thing("wine"), cites="later"))
    assert set(_ids(second)) == {"wine"}
    assert "not linked to pizza" in second["note"] and "you were shown" in second["note"]
    assert len(await _things(world)) == 2


HELD = {"name": "pizza", "basis": "inferred", "reasoning": "deduced", "confidence": "high",
        "exposure": "external", "origin_room": f"signal:{ROOM}", "lineage": SPOKEN}


@pytest.mark.parametrize("other, used", [
    ({"origin_room": None}, True),
    ({"origin_room": f"signal:{OTHER_ROOM}"}, False),
    ({"exposure": "internal"}, False),
    ({"lineage": [*SPOKEN, ["message", None, f"signal:{OTHER_ROOM}"]]}, False),
    ({"origin_room": None, "lineage": []}, False),
], ids=["no room", "another room", "exposure", "lineage", "no source"])
async def test_an_entry_is_used_where_no_limit_of_it_is_stricter(world, other, used):
    await world.entity("other", **{**HELD, **other})
    [note] = await _write(world, _note(_thing("pizza", "slices")))
    things = await _things(world)
    assert (_ids(note)["pizza"] == "other") is used and len(things) == 2 - used
    assert things["other"].aliases is None, "only one with the very same limits learns a name"


async def test_an_internal_note_uses_an_entry_that_may_be_told_and_not_the_reverse(world):
    await world.item("inside", person=PERSON, origin_room=f"signal:{ROOM}", exposure="internal")
    [told] = await _write(world, _note(_thing("pizza")))
    [inside] = await _write(world, _note(_thing("pizza"), _thing("wine"), cites="inside"),
                            shown=SHOWN | {"inside"})
    [again] = await _write(world, _note(_thing("wine"), cites="later"))
    things = await _things(world)
    assert _ids(inside)["pizza"] == _ids(told)["pizza"]
    assert things[_ids(inside)["wine"]].exposure == "internal"
    assert _ids(again)["wine"] != _ids(inside)["wine"]


async def test_of_several_the_equal_one_is_taken_and_else_the_oldest(world):
    for id_, days, more in (("b-older", 3, {"origin_room": None}), ("a-old", 2, {
            "origin_room": None}), ("equal", 1, {})):
        await world.entity(id_, **{**HELD, "asserted_at": AT - timedelta(days=days), **more})
    [note] = await _write(world, _note(_thing("pizza")))
    [wide] = await _write(world, _note(_thing("pizza"), citations=["in-group", "in-other"]))
    assert _ids(note) == {"pizza": "equal"} and _ids(wide) == {"pizza": "b-older"}


async def test_the_id_decides_before_the_name_and_the_name_before_another_name(world):
    await world.entity("by-alias", **{**HELD, "name": "flatbread", "aliases": ["pizza"],
                                      "asserted_at": AT - timedelta(days=1)})
    await world.entity("by-name", **HELD)
    [named] = await _write(world, _note(_thing("pizza")))
    [given] = await _write(world, _note(_thing("pizza", same_as="by-alias")),
                           shown=SHOWN | {"by-alias"})
    assert (_both(named), _both(given)) == ([("pizza", "by-name")], [("pizza", "by-alias")])


@pytest.mark.parametrize("given", [{}, {"same_as": "old"}], ids=["by name", "by ID"])
@pytest.mark.parametrize("how", ["replaced", "merged", "retired", "forgotten"])
async def test_an_entry_that_holds_no_more_leads_to_what_it_is_now_or_nowhere(world, how, given):
    """By its name, a new entry is made where nothing is left of the old one. By its ID nothing is
    made without a word, and the note is stored."""
    await world.entity("old", **HELD)
    [used] = await _write(world, _note(_thing("pizza")))
    assert _ids(used) == {"pizza": "old"}, "the control: as it stands, it is used"
    if how == "replaced":
        await world.entity("newer", replaces="old", **{**HELD, "name": "flat bread"})
        await world.entity("new", replaces="newer", **{**HELD, "name": "flatbread"})
    elif how == "merged":
        await world.entity("new", **{**HELD, "name": "flatbread"})
        await write_edge(world, "old", "new", "merged_into", basis="inferred", lineage=SPOKEN,
                         reasoning="deduced", confidence="high", exposure="external")
    elif how == "retired":
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "old").values(
                state="retired"))
    else:
        await SqlMemoryIntake(world.engine, _registration(), world.graph).forget(
            unit=UNIT, author=PERSON, targets=("old",), at=AT)
    was = await _things(world)
    [note] = await _write(world, _note(_thing("pizza", **given), cites="later"),
                          shown=SHOWN | {"old"})
    if how in ("replaced", "merged"):
        assert _ids(note) == {"pizza": "new"} and was.keys() == (await _things(world)).keys()
    elif given:
        assert _ids(note) == {} and was.keys() == (await _things(world)).keys()
        assert "not linked to pizza" in note["note"] and "still holds" in note["note"]
    else:
        assert _ids(note)["pizza"] not in was


async def test_a_name_that_something_has_now_is_not_that_of_something_that_was(world):
    await world.entity("old", **HELD)
    await world.entity("new", replaces="old", **{**HELD, "name": "flatbread"})
    await world.entity("other", **{**HELD, "name": "pie", "aliases": ["pizza"]})
    [note] = await _write(world, _note(_thing("pizza")))
    assert _ids(note) == {"pizza": "other"}


@pytest.mark.parametrize("step", [
    {"lineage": [*SPOKEN, ["message", None, f"signal:{DM}"]]}, {"exposure": "internal"},
], ids=["said in private", "internal"])
async def test_what_an_entry_became_is_not_told_where_a_step_of_it_is_not_known(world, step):
    await world.entity("old", **HELD)
    await world.entity("new", **{**HELD, "name": "flatbread"})
    await write_edge(world, "old", "new", "merged_into", basis="inferred", reasoning="deduced",
                     confidence="high", **{"lineage": SPOKEN, "exposure": "external", **step})
    [note] = await _write(world, _note(_thing("pizza", same_as="old")), shown=SHOWN | {"old"})
    assert _ids(note) == {} and "new" not in str(note.get("entities"))


@pytest.mark.parametrize("given", [{}, {"same_as": "pizza"}], ids=["by name", "by ID"])
async def test_a_pass_over_the_past_knows_nothing_that_came_after_its_clock(world, given):
    clock, later = AT + timedelta(minutes=30), {"asserted_at": AT + timedelta(hours=1)}
    await world.entity("pizza", **HELD)
    await world.entity("new", **{**HELD, "name": "flatbread", **later})
    await world.entity("wine", **{**HELD, "name": "wine", **later})
    await write_edge(world, "pizza", "new", "merged_into", basis="inferred", reasoning="deduced",
                     confidence="high", lineage=SPOKEN, exposure="external", **later)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "pizza").values(state="merged"))
    note = _note(_thing("pizza", **given), _thing("wine"))
    [past] = await _write(world, note, shown=SHOWN | {"pizza"}, clock=clock, ceiling=clock)
    ids = _ids(past)
    assert ids["pizza"] == "pizza" and ids["wine"] != "wine"
    [now] = await _write(world, _note(_thing("pizza", **given)), shown=SHOWN | {"pizza"})
    assert _ids(now) == {"pizza": "new"}, "the control"


@pytest.mark.parametrize("kind", ["claim", "in-group", "ben", "herself"])
async def test_an_id_of_anything_but_a_thing_makes_nothing_without_a_word(world, kind):
    [first] = await _write(world, _note())
    id_ = first["id"] if kind == "claim" else kind
    [note] = await _write(world, _note(_thing("pizza", same_as=id_)), shown=SHOWN | {id_})
    assert not await _things(world) and "not linked to pizza" in note["note"]
    [note] = await _write(world, _note(_thing("pizza", same_as=" ")))
    assert set(_ids(note)) == {"pizza"}, "an ID left empty is not said"


async def test_nobody_known_only_from_a_private_chat_is_matched_or_mentioned(world):
    """In a group a bakery has the name of somebody who is no member and whom only a private chat
    told of. Where the group told of them itself, the test above holds."""
    [paul, _] = await _write(
        world, {**topic("paul", "person"), "name": "Paul", "citations": ["in-private"]},
        claim_payload(citations=["in-private"], about=[about("paul")]))
    [first] = await _write(world, _note(sort="plan", places=[{"name": "Paul"}]))
    [bakery] = _ids(first).values()
    assert bakery != paul["id"] and "not linked" not in first["note"]
    [again] = await _write(world, _note(_thing("the bakery", "Paul"), cites="later"))
    assert _ids(again) == {"the bakery": bakery}


async def test_somebody_with_a_record_but_not_of_the_unit_is_not_mentioned_either(world):
    await world.entity("guest", pointer_kind="identity", pointer_ref="somebody-else", name="Sam")
    [note] = await _write(world, _note(_thing("Sam")))
    assert set(_ids(note)) == {"Sam"} and "not linked" not in note["note"]


@pytest.mark.parametrize("name", ["Fixture reader", "Paul", "Nora"])
async def test_an_id_that_was_given_comes_before_the_name_of_anybody(world, name):
    """And the thing does not learn the name of a person, nor is it made with one."""
    await _write(world, {**topic("paul", "person"), "name": "Paul"}, claim_payload(
        citations=["in-group"], about=[about("paul")]))
    await world.entity("bakery", **{**HELD, "name": "the bakery"})
    await world.entity("elsewhere", **{**HELD, "name": "the shop", "origin_room": None, "lineage": [
        ["message", None, f"signal:{OTHER_ROOM}"]]})
    here, there, new = await _write(
        world, _note(_thing(name, same_as="bakery")), _note(_thing(name, same_as="elsewhere")),
        _note(_thing("oven", name)), shown=SHOWN | {"bakery", "elsewhere"})
    assert _both(here) == [(name, "bakery")] and _both(there) == [(name, "elsewhere")]
    things = await _things(world)
    assert not things["bakery"].aliases and not things[_ids(new)["oven"]].aliases


async def test_the_link_to_an_entry_of_another_room_carries_that_room_too(world):
    """Also where the entry says nothing of where it is from but its room."""
    for id_, lineage in (("bare", []), ("social", [["social", OTHER, None]])):
        await world.entity(id_, **{**HELD, "name": id_, "origin_room": f"signal:{OTHER_ROOM}",
                                   "lineage": lineage})
    [note] = await _write(world, _note(
        _thing("one", same_as="bare"), _thing("two", same_as="social")),
        shown=SHOWN | {"bare", "social"})
    links = {row.dst_id: row.lineage for row in await _all(world, sa.select(EDGE).where(
        EDGE.c.src_id == note["id"], EDGE.c.type == "about"))}
    for id_ in ("bare", "social"):
        assert ["message", None, f"signal:{OTHER_ROOM}"] in links[id_]


@pytest.mark.parametrize("name", ["Fixture reader", "“fixture  READER”", "Nora", "Paul", "「」"])
async def test_whoever_is_a_person_here_is_made_no_entity_and_the_note_is_stored(world, name):
    [paul, _] = await _write(world, {**topic("paul", "person"), "name": "Paul"}, claim_payload(
        citations=["in-group"], about=[about("paul"), about("ben")]))
    [note] = await _write(world, _note(_thing(name), _thing("chess", "Fixture reader")))
    assert set(_ids(note)) == {"chess"}
    assert f"not linked to {' '.join(name.split())}. Link a person by ID in about" in note["note"]
    assert {row.name: row.aliases for id_, row in (await _things(world)).items()
            if id_ != paul["id"]} == {"chess": []}


async def test_every_entity_a_full_note_names_may_be_used_by_the_next_one(world):
    [note] = await _write(world, _note(
        *(_thing(f"thing {n}") for n in range(4)), about=[about("ben")], sort="plan",
        places=[{"name": f"Hall {n}"} for n in range(8)]))
    assert len(_ids(note)) == 12


async def test_a_note_names_a_few_things_with_a_few_names_each(world):
    names = [f"other {n}" for n in range(7)]
    [note] = await _write(world, _note(
        {"what": "person", "name": "Someone"}, _thing("thing 0", *names),
        *(_thing(f"thing {n}") for n in range(1, 6))))
    ids = _ids(note)
    assert [*ids] == [f"thing {n}" for n in range(4)]
    assert (await _things(world))[ids["thing 0"]].aliases == names[:5]


@pytest.mark.parametrize("fault", ["refused", "failed"])
async def test_a_note_that_is_not_stored_leaves_no_entity_and_no_name(world, fault):
    [first] = await _write(world, _note(_thing("pizza")))
    before = await _things(world)
    note = _note(_thing("pizza", "皮薩"), _thing("wine"), cites="later")
    if fault == "refused":
        note["citations"] = ["never-shown"]
    else:  # The link to the second fails, when all before it is written.
        async with world.engine.begin() as conn:
            await conn.exec_driver_sql("""
                CREATE FUNCTION fixture_fails() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.type = 'about' AND EXISTS (SELECT FROM entity
                            WHERE id = NEW.dst_id AND name = 'wine')
                    THEN RAISE EXCEPTION 'fixture'; END IF;
                    RETURN NEW;
                END $$""")
            await conn.exec_driver_sql("CREATE TRIGGER fixture_fails BEFORE INSERT ON edge "
                                       "FOR EACH ROW EXECUTE FUNCTION fixture_fails()")
    [entry] = await _write(world, note)
    assert entry["status"] == ("refused" if fault == "refused" else "unavailable")
    assert "entities" not in entry
    assert await _things(world) == before
    assert [row.id for row in await _all(world, sa.select(CLAIM.c.id))] == [first["id"]]


@pytest.mark.parametrize("says, stays", [
    ({}, {"noodles", "Cedar Hall", "ben"}),
    ({"entities": [_thing("wine")]}, {"wine", "Cedar Hall", "ben"}),
    ({"entities": []}, {"noodles", "Cedar Hall", "ben"}),
    ({"places": [{"name": "Elm Court"}]}, {"noodles", "Elm Court", "ben"}),
    ({"places": []}, {"noodles", "ben"}),
    ({"about": [about("herself")]}, {"noodles", "Cedar Hall", "herself"}),
    ({"about": [about("noodles")]}, {"noodles", "Cedar Hall"}),
    ({"citations": []}, {"noodles", "Cedar Hall", "ben"}),
], ids=["nothing", "other things", "an empty list", "another place", "no place", "other people",
        "a thing by its ID", "no new record"])
async def test_a_revision_keeps_what_it_does_not_say_and_sets_anew_what_it_does(
    world, says, stays,
):
    [first] = await _write(world, _note(
        _thing("noodles"), about=[about("ben")], sort="plan", places=[HALL]))
    change = _note(op="revise", base=first["id"], cites="later", sort="plan")
    del change["entities"]
    ids = _ids(first)
    if "about" in says:
        says = {"about": [{**one, "target": ids.get(one["target"], one["target"])}
                          for one in says["about"]]}
    [second] = await _write(
        world, {**change, **says}, shown=SHOWN | {first["id"], "herself", *ids.values()})
    assert second["status"] == "admitted", second
    called = {id_: row.name for id_, row in (await _things(world)).items()}
    links = [called.get(id_, id_) for id_ in await _about(world, second["id"])]
    assert sorted(links) == sorted(stays)


@pytest.mark.parametrize("given", [{}, {"entities": []}, {"entities": [{"what": "subject"}]}],
                         ids=["not said", "empty", "nothing that fits"])
@pytest.mark.parametrize("before, after, kept", [
    ("They ate  Noodles.", "They ate rice.", False),
    ("They ate Noodles.", "The noodles were good.", True),
    ("They ate “ramyeon”.", "They ate rice.", False),
    ("They ate.", "They ate rice.", True),
    ("They ate supernoodles.", "They ate rice.", True),
], ids=["no longer named", "still named", "its other name", "never named", "in another word"])
async def test_a_revision_without_a_list_gives_up_only_what_its_text_no_longer_names(
    world, given, before, after, kept,
):
    [first] = await _write(world, _note(_thing("noodles", "ramyeon"), summary=before))
    change = _note(op="revise", base=first["id"], cites="later", summary=after)
    del change["entities"]
    [second] = await _write(world, {**change, **given}, shown=SHOWN | {first["id"]})
    assert second["status"] == "admitted", second
    assert await _about(world, second["id"]) == ([*_ids(first).values()] if kept else [])


@pytest.mark.parametrize("name, more", [("Cedar Hall", ()), ("cedar  HALL", ()),
                                        ("The hall", ("Cedar Hall",))])
async def test_a_place_given_with_an_id_too_is_joined_once_and_stays_so(world, name, more):
    """Also in a revision that only keeps the place, where the entity may not learn its name."""
    [first] = await _write(world, _note(_thing("the old hall", what="place")))
    hall = _ids(first)["the old hall"]
    plan = _note(_thing(name, *more, what="place", same_as=hall), sort="plan", places=[HALL],
                 citations=["in-group", "in-other"])
    [note] = await _write(world, plan, shown=SHOWN | {hall})
    assert [id_ for _, id_ in _both(note)] == [hall] == [*await _things(world)]
    change = _note(op="revise", base=note["id"], cites="in-other", sort="plan")
    for says in ({}, {"places": [HALL]}):
        [note] = await _write(world, {**change, **says, "base": note["id"]},
                              shown=SHOWN | {note["id"]})
        assert "entities" not in note and "not linked" not in note["note"]
        assert await _about(world, note["id"]) == [hall] == [*await _things(world)]


async def test_a_place_given_with_its_id_alone_uses_the_one_that_is_held(world):
    """By the short handle of the answer before, as the model reads it."""
    [first] = await _write(world, _note(_thing("the old hall", what="place")))
    hall = _ids(first)["the old hall"]
    [handle] = [key for kind, key in first["neighbourhood"]["keys"] if kind == "entity"]
    assert handle != hall
    plan = _note(sort="plan", places=[{**HALL, "same_as": handle}], cites="later")
    [note] = await _write(world, plan, shown=SHOWN | {hall})
    assert _both(note) == [("Cedar Hall", hall)] and [*await _things(world)] == [hall]
    assert await _about(world, note["id"]) == [hall]


#: What a revision says of the place it had, whether it still has it, and what is new beside it.
PLACES_SAID = {
    "not said": ({}, True, set()),
    "the same": ({"places": [{"name": "“cedar  hall”"}]}, True, set()),
    "with its town": ({"places": [HALL]}, True, set()),
    "one more": ({"places": [{"name": "Cedar Hall"}, {"name": "Elm Court"}]}, True, {"Elm Court"}),
    "another": ({"places": [{"name": "Elm Court"}]}, False, {"Elm Court"}),
    "none": ({"places": []}, False, set()),
    "another ID": ({"places": [{"name": "Cedar Hall", "same_as": "annex"}]}, False, {"the annex"}),
}
#: What it says of the other things it had, whether it still has them, and what is new.
THINGS_SAID = {
    "not said": (None, True, set()), "empty": ([], True, set()),
    "others": ([_thing("wine")], False, {"wine"}),
    "the place by its name": ([_thing("Cedar Hall")], False, set()),
}


@pytest.mark.parametrize("linked, retired", [
    ("by name", False), ("by ID", False), ("by an ID of another room", False), ("by ID", True),
], ids=["by name", "by ID", "by an ID of another room", "by ID, and retired since"])
@pytest.mark.parametrize("place", PLACES_SAID)
async def test_a_place_keeps_what_it_was_linked_as_as_long_as_it_is_kept(
    world, place, linked, retired,
):
    """For every way to say, or not, the places and the other things, twice in a row. A place
    speaks for its links, the list for all others, and neither for those of the other."""
    where = f"signal:{OTHER_ROOM}" if linked == "by an ID of another room" else None
    said = [["message", None, where or f"signal:{ROOM}"]]
    for id_, name in (("hall", "the old hall"), ("annex", "the annex"), ("pot", "hotpot")):
        await world.entity(id_, **{**HELD, "name": name, "origin_room": where, "lineage": said})
    shown = SHOWN | {"hall", "annex", "pot"}
    first = _note(_thing("supper", same_as="pot"), sort="plan", places=[
        {"name": "Cedar Hall", **({} if linked == "by name" else {"same_as": "hall"})}])
    says, stays, beside = PLACES_SAID[place]
    for named, (things, keeps, new) in THINGS_SAID.items():
        [base] = await _write(world, first, shown=shown)
        held = {one["name"]: {it["id"] for it in base["entities"] if it["name"] == one["name"]}
                for one in base["entities"]}
        assert ("hall" in held["Cedar Hall"]) is (linked != "by name") and "pot" in held["supper"]
        if retired:
            async with world.engine.begin() as conn:
                await conn.execute(sa.update(ENTITY).where(
                    ENTITY.c.id.in_(held["Cedar Hall"])).values(state="retired"))
        change = _note(op="revise", cites="later", sort="plan")
        del change["entities"]
        for turn in ("once", "twice"):
            [base] = await _write(world, {
                **change, **says, **({} if things is None else {"entities": things}),
                "base": base["id"]}, shown=shown | {base["id"]})
            about = {*await _about(world, base["id"])}
            # What is named is linked: as a thing of its own, or beside an ID of another room.
            named_yet = named == "the place by its name" or (place == "another ID" and where)
            gone = held["Cedar Hall"] - ({*held["Cedar Hall"]} - {"hall"} if named_yet else set())
            assert about >= held["Cedar Hall"] if stays else not about & gone, (named, turn)
            assert about >= held["supper"] if keeps else not about & held["supper"], (named, turn)
            called = {row.name for id_, row in (await _things(world)).items()
                      if id_ in about - held["Cedar Hall"] - held["supper"]}
            if stays or named != "the place by its name":
                assert called - {"Cedar Hall"} == beside | new, (named, turn)
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(ENTITY).where(ENTITY.c.state == "retired").values(
                state="admitted"))


async def test_a_revision_without_a_title_and_summary_loses_nothing_these_named(world):
    [first] = await _write(world, _note(_thing("noodles"), title="Supper", summary="Noodles."))
    change = _note(op="revise", base=first["id"], cites="later", content="They were happy.")
    for name in ("title", "summary", "entities"):
        del change[name]
    [second] = await _write(world, change, shown=SHOWN | {first["id"]})
    assert await _about(world, second["id"]) == [*_ids(first).values()]


async def test_a_kept_place_that_cannot_be_linked_is_told_of_once(world):
    [first] = await _write(world, _note(sort="plan", places=[{"name": "Fixture reader"}]))
    assert "not linked to Fixture reader" in first["note"]
    [second] = await _write(world, _note(op="revise", base=first["id"], cites="later",
                                         sort="plan"), shown=SHOWN | {first["id"]})
    assert second["status"] == "admitted" and "not linked" not in second["note"]


async def test_a_kept_place_that_was_never_linked_is_linked_by_a_revision(world):
    [first] = await _write(world, _note(sort="plan", places=[HALL]))
    async with world.engine.begin() as conn:
        await conn.execute(sa.delete(EDGE).where(EDGE.c.type == "about"))
        await conn.execute(sa.update(CLAIM).values(places=[HALL]))
        await conn.execute(sa.update(ENTITY).values(state="retired"))
    change = _note(op="revise", base=first["id"], cites="later", sort="plan")
    [second] = await _write(world, change, shown=SHOWN | {first["id"]})
    assert await _about(world, second["id"]) == [_ids(second)["Cedar Hall"]]


async def test_what_nora_did_grounds_no_entity_and_its_note_stays_hers(world):
    """The note of something she did names a place that people named, but makes none of its own."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="deed", unit=UNIT, kind="aggregate", table_name="graph_deed"))
        await conn.execute(sa.insert(GRAPH_DEED).values(
            graph_id="deed", unit=UNIT, kind="aggregate", basis="computed", writer="fixture",
            origin_room=f"signal:{ROOM}", identities=[], lineage=SPOKEN,
            pass_id="fixture-pass",  # noqa: S106
            text="Booked a table.", outcome="answered", occurred_at=AT, asserted_at=AT))
    mine = _note(_thing("Cedar Hall", what="place"), cites="deed", about=[about("herself")])
    shown = SHOWN | {"deed", "herself"}
    [alone] = await _write(world, mine, shown=shown)
    assert not _ids(alone) and "cite a record that names it" in alone["note"]
    [both] = await _write(world, {**mine, "citations": ["deed", "in-group"]}, shown=shown)
    [id_] = _ids(both).values()
    cited = await _all(world, sa.select(EDGE.c.dst_id).where(
        EDGE.c.src_id == id_, EDGE.c.type == "cites"))
    assert [row.dst_id for row in cited] == ["in-group"]
    revised = {key: value for key, value in mine.items() if key not in ("about", "entities")}
    [again] = await _write(world, {**revised, "op": "revise", "base": both["id"]},
                           shown=shown | {both["id"]})
    assert again["status"] == "admitted", again
