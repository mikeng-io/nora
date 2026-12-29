"""A note gives the places, games and subjects it is about by name, and its write finds or makes
their entities. Through `graph_propose`, as a reflection over the whole unit writes, on real
Postgres. People, rooms and things are invented."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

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
from tests.infra.test_graph_propose import (
    PERSON,
    SCOPE,
    WAKE,
    about,
    claim_payload,
    propose,
    topic,
)
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    ROOM,
    SPOKEN,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario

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


async def _write(world: Any, *notes: dict[str, Any], shown: Any = SHOWN) -> list[dict[str, Any]]:
    everywhere = ActAuthority(UNIT, pass_context=replace(WAKE, room=None))
    with act_pass(everywhere, shown=frozenset(shown)):
        answer = (await propose(world, [*notes], ALONE))["operations"]
        named = {one["id"] for entry in answer for one in entry.get("entities", ())}
        assert named <= pass_shown()
    return answer


def _ids(entry: dict[str, Any]) -> dict[str, str]:
    assert entry["status"] == "admitted", entry
    return {one["name"]: one["id"] for one in entry.get("entities", ())}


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


@pytest.mark.parametrize("cites, room", [("in-other", OTHER_ROOM), ("in-private", DM)])
async def test_a_note_of_another_room_makes_its_own_and_learns_nothing(world, cites, room):
    [first] = await _write(world, _note(_thing("pizza", "the usual")))
    pizza = _ids(first)["pizza"]
    [by_name, by_id] = await _write(
        world, _note(_thing("pizza", "slices"), cites=cites),
        _note(_thing("皮薩", same_as=pizza), cites=cites), shown=SHOWN | {pizza})
    things = await _things(world)
    own, other = _ids(by_name)["pizza"], _ids(by_id)["皮薩"]
    assert len({pizza, own, other}) == len(things) == 3
    assert {id_: (row.name, row.aliases) for id_, row in things.items()} == {
        pizza: ("pizza", ["the usual"]), own: ("pizza", ["slices"]), other: ("皮薩", [])}
    assert {things[own].origin_room, things[other].origin_room} == {f"signal:{room}"}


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


@pytest.mark.parametrize("other", [
    {"origin_room": None}, {"exposure": "internal"},
    {"lineage": [*SPOKEN, ["message", None, f"signal:{OTHER_ROOM}"]]},
], ids=["room", "exposure", "lineage"])
async def test_an_entry_that_differs_in_one_limit_alone_is_another_one(world, other):
    await world.entity("other", **{**HELD, **other})
    [note] = await _write(
        world, _note(_thing("pizza", "slices", same_as="other")), shown=SHOWN | {"other"})
    things = await _things(world)
    assert len(things) == 2 and _ids(note)["pizza"] != "other"
    assert things["other"].aliases is None


@pytest.mark.parametrize("how", ["replaced", "merged", "retired", "forgotten"])
async def test_an_entry_that_holds_no_more_is_not_used(world, how):
    await world.entity("old", **HELD)
    [used] = await _write(world, _note(_thing("pizza")))
    assert _ids(used) == {"pizza": "old"}, "the control: as it stands, it is used"
    if how == "replaced":
        await world.entity("new", replaces="old", **{**HELD, "name": "flatbread"})
    elif how == "merged":
        await world.entity("new", **{**HELD, "name": "flatbread"})
        await write_edge(world, "old", "new", "merged_into", basis="inferred",
                         reasoning="deduced", confidence="high")
    elif how == "retired":
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "old").values(
                state="retired"))
    else:
        await SqlMemoryIntake(world.engine, _registration(), world.graph).forget(
            unit=UNIT, author=PERSON, targets=("old",), at=AT)
    [note] = await _write(world, _note(_thing("pizza"), cites="later"), shown=SHOWN | {"old"})
    assert _ids(note)["pizza"] not in ("old", "new")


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
    ({"entities": []}, {"Cedar Hall", "ben"}),
    ({"places": [{"name": "Elm Court"}]}, {"noodles", "Elm Court", "ben"}),
    ({"places": []}, {"noodles", "ben"}),
    ({"about": [about("herself")]}, {"noodles", "Cedar Hall", "herself"}),
    ({"about": [about("noodles")]}, {"noodles", "Cedar Hall"}),
    ({"citations": []}, {"noodles", "Cedar Hall", "ben"}),
], ids=["nothing", "other things", "no things", "another place", "no place", "other people",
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
