"""A note names the places, games and subjects it is about, and its write links it to them. What a
name may mean is read first, and whoever writes the note says. Through `graph_propose`, as a
reflection over the whole unit writes, on real Postgres. People, rooms and vectors are invented."""

from __future__ import annotations

import asyncio
import math
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.domain.lineage import LiveRoom
from nora.domain.models import PersonRef
from nora.domain.resource_registry import Conversation
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, GRAPH_SEARCH
from nora.infra.sql.schema import EMBEDDING_DIMENSIONS
from nora.memory import ActAuthority, ReadingRoom, act_pass, wire
from nora.memory.adapters.tools import search
from nora.memory.app.act_scope import pass_shown, resolve_graph_handle
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Policy
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.infra.test_graph_propose import SCOPE, WAKE, about, claim_payload, topic
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    SPOKEN,
    UNIT,
    Scenario,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import service, slots
from tests.test_room_tools import _call

ALONE = replace(SCOPE, room=ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
INSIDE, THIRD = "fixture-inside", "fixture-third-member"
#: Two groups that share a member, a group inside the first, and a private chat.
PEOPLE = {ROOM: {PERSON, THIRD}, OTHER_ROOM: {PERSON, OTHER}, INSIDE: {PERSON}, DM: {OTHER}}
CITES = {ROOM: "in-group", OTHER_ROOM: "in-other", INSIDE: "in-inside", DM: "in-private"}
SHOWN = frozenset({*CITES.values(), "later", "ben", "herself"})
MODEL = "fixture-model"
HELD = {"basis": "inferred", "reasoning": "deduced", "confidence": "high", "exposure": "external",
        "origin_room": f"signal:{ROOM}", "lineage": SPOKEN}


@pytest.fixture
async def world(scenario: Any) -> Any:
    rooms = tuple(Conversation("signal", frozenset({key}), frozenset(people), primary_id=key,
                               unit=UNIT) for key, people in PEOPLE.items())
    names = {PERSON: "Ben Fixture", OTHER: "Cat Fixture", THIRD: "Dan Fixture"}
    world = Scenario(
        scenario.engine, Persons({key: PersonRef(key, name) for key, name in names.items()},
                                 {("signal", DM): OTHER}),
        Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms}))
    for room, key in CITES.items():
        await world.item(key, room=room, dm=room == DM, origin_room=f"signal:{room}",
                         person=OTHER if room == DM else PERSON)
    await world.item("later", origin_room=f"signal:{ROOM}")
    await world.entity("ben", pointer_kind="identity", pointer_ref=PERSON)
    await world.entity("herself", pointer_kind="nora", pointer_ref="nora", name="nora")
    return world


def _at(likeness: float) -> list[float]:
    """A vector that has this cosine with the first axis."""
    vector = [0.0] * EMBEDDING_DIMENSIONS
    vector[0], vector[1] = likeness, math.sqrt(1 - likeness**2)
    return vector


NEAR, FAR = _at(0.51), _at(0.49)


class _Far(FakeQueryEmbedder):
    """Every text without a vector of its own lies far from all that is held."""

    async def embed_query(self, text: str) -> list[float]:
        await super().embed_query(text)
        return self.vectors.get(text, FAR)


class Pass:
    """One reflection: what it was shown and asked stays, call after call."""

    def __init__(self, world: Any, *shown: str, embedder: Any = None, scope: Any = ALONE,
                 **context: Any) -> None:
        access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
        wire.tell_acquaintances(world.engine, access)
        lineage = LineagePolicy.from_policy(world.policy, access=access)
        surface = wire.WakeToolSurface(
            service(world, slots(world)),
            wire.graph_read_tools(world.engine, access, lineage, embedder or _Far(), MODEL),
            lambda platform, id_: Room(platform=platform, conversation_id=id_,
                                       roster_source=None, access=access),
            Metrics(), content_checks=False, offered=wire.WAKE_TOOLS,
            allowed_operations=wire.WAKE_OPERATIONS)
        self.shown, self.answer = {*SHOWN, *shown}, {}
        self._world, self._surface, self._scope, self._tool = world, surface, scope, None
        self._context = replace(WAKE, room=None, **context)

    async def write(self, *notes: dict[str, Any]) -> list[dict[str, Any]]:
        now = await self._world.now()
        if self._tool is None:
            [self._tool] = [tool for tool in self._surface.bind(self._scope, now, lambda: None)
                            if tool.tool_name == "graph_propose"]
        with act_pass(ActAuthority(UNIT, pass_context=self._context),
                      shown=frozenset(self.shown)):
            self.answer = await _call(self._tool, operations=[*notes])
            self.shown |= pass_shown() or set()
            for entry in self.answer["operations"]:
                for key in entry.get("neighbourhood", {}).get("keys", ()):
                    key[1] = resolve_graph_handle(key[1])
        return self.answer["operations"]

    async def write_at_once(self, *notes: dict[str, Any]) -> list[dict[str, Any]]:
        """Each note in a call of its own, as calls of one turn run."""
        return [entry for entries in await asyncio.gather(*map(self.write, notes))
                for entry in entries]


def _thing(name: str, *aliases: str, **more: Any) -> dict[str, Any]:
    return {"what": "subject", "name": name, **({"aliases": [*aliases]} if aliases else {}), **more}


def _note(*things: dict[str, Any], cites: str = "in-group", **more: Any) -> dict[str, Any]:
    return claim_payload(**{"part": "situation", "sort": "noticed", "title": "Dinner",
                            "summary": "They ate.", "citations": [cites],
                            "entities": [*things], **more})


def _plan(*names: str, **more: Any) -> dict[str, Any]:
    return _note(sort="plan", places=[{"name": name} for name in names], **more)


async def _all(world: Any, statement: Any) -> list[Any]:
    async with world.engine.connect() as conn:
        return list((await conn.execute(statement)).all())


async def _things(world: Any) -> dict[str, Any]:
    """Each entity that is no pointer, by its ID."""
    return {row.id: row for row in await _all(world, sa.select(ENTITY).where(
        ENTITY.c.pointer_kind.is_(None)).order_by(ENTITY.c.asserted_at))}


async def _about(world: Any, entry: dict[str, Any]) -> list[str]:
    assert entry["status"] == "admitted", entry
    return [row.dst_id for row in await _all(world, sa.select(EDGE.c.dst_id).where(
        EDGE.c.src_id == entry["id"], EDGE.c.type == "about", EDGE.c.state == "live"))]


async def _made(world: Any, note: dict[str, Any], **how: Any) -> str:
    """Write a note that names one new thing. What the thing is by its ID."""
    [entry] = await Pass(world, **how).write(note)
    [id_] = await _about(world, entry)
    return id_


def _listed(entry: dict[str, Any]) -> list[str]:
    """The held things that a refused note is asked about, in the order of the answer."""
    assert (entry["status"], entry["reason"]) == ("refused", "entity_like"), entry
    kinds, ids = zip(*entry["neighbourhood"]["keys"], strict=True)
    return [*ids[:kinds.count("entity")]]


@pytest.fixture
async def pot(world: Any) -> str:
    """The hotpot that people of the group spoke of before, embedded on the first axis."""
    id_ = await _made(world, _note(_thing("hotpot", "火鍋"), content="Cooked at the table."))
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(GRAPH_SEARCH.c.graph_id == id_).values(
            embedding=_at(1.0), embedding_model=MODEL))
    return id_


# The write.

async def test_a_note_makes_what_it_names_with_its_own_limits_and_links_it(world):
    [entry] = await Pass(world).write(_plan(
        "「Cedar  Hall」", entities=[_thing("hotpot", "火鍋"), _thing("cedar hall"),
                                   _thing("火鍋")], cites="in-other"))
    things = await _things(world)
    assert {row.name: row.aliases for row in things.values()} == {
        "hotpot": ["火鍋"], "cedar hall": []}, "each once, whatever names it is given by"
    assert sorted(await _about(world, entry)) == sorted(things)
    [note] = await _all(world, sa.select(CLAIM).where(CLAIM.c.id == entry["id"]))
    for id_, row in things.items():
        assert (row.origin_room, row.exposure, row.lineage) == (
            note.origin_room, note.exposure, note.lineage)
        assert [link.dst_id for link in await _all(world, sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == id_, EDGE.c.type == "cites"))] == ["in-other"]
    assert [*note.places[0]] == ["name"], "a place holds no ID"


async def test_who_may_know_both_is_led_from_the_note_to_the_thing_and_nobody_else(world):
    """Groups that overlap, a group inside another and a private chat, each way round."""
    things = {room: await _made(world, _note(_thing(f"secret{n}"), cites=CITES[room]))
              for n, room in enumerate(PEOPLE)}
    notes, before = {}, await _things(world)
    for room in PEOPLE:
        [plain] = await Pass(world).write(_note(cites=CITES[room]))
        for held, id_ in things.items():
            [entry] = await Pass(world, id_).write(
                _note(_thing("the same", same_as=id_), cites=CITES[room]))
            assert await _about(world, entry) == [id_]
            notes[room, held] = entry["id"], id_, plain["id"]
            [link] = await _all(world, sa.select(EDGE.c.lineage).where(
                EDGE.c.src_id == entry["id"], EDGE.c.dst_id == id_))
            assert {origin for _, _, origin in link.lineage} == {
                f"signal:{room}", f"signal:{held}"}, "the link itself has the limits of both"
    planes = {row.id: (row.origin_room, row.exposure, row.lineage, row.identities)
              for row in await _all(world, sa.select(CLAIM))}
    assert await _things(world) == before, "no thing learns a name or changes"
    reads = world.service()

    async def seen(reader: str, id_: str) -> str:
        live = LiveRoom(frozenset(PEOPLE[reader]))
        result = await reads.retrieve(ReadingRoom("signal", reader, live), references(id_), BOUNDS)
        return repr(result.rows)

    told = 0
    for (room, held), (note, thing, plain) in notes.items():
        assert planes[note] == planes[plain], "the link takes nothing from the note"
        for reader in PEOPLE:
            name = before[thing].name
            text, both = await seen(reader, note), name in await seen(reader, thing)
            assert (note in text) == (plain in await seen(reader, plain))
            assert (thing in text) == (name in text) == (both and note in text), (
                room, held, reader)
            told += thing in text
    assert told > len(PEOPLE), "the control: some are led there, also from another room"


@pytest.mark.parametrize("why", ["not shown", "merged", "retired", "a pointer", "an acquaintance"])
async def test_an_id_that_is_no_current_thing_links_nothing_and_the_note_is_stored(world, why):
    await world.entity("old", **HELD, name="flatbread")
    if why == "merged":
        await world.entity("new", **HELD, name="pizza")
        await write_edge(world, "old", "new", "merged_into", **{
            key: HELD[key] for key in ("basis", "reasoning", "confidence", "lineage")})
    if why in ("merged", "retired"):
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "old").values(state=why))
    id_ = "ben" if why == "a pointer" else "old"
    if why == "an acquaintance":  # Told of in the private chat.
        [paul, _] = await Pass(world).write(
            {**topic("paul", "person"), "name": "Paul"},
            claim_payload(citations=["in-private"], entities=[], about=[about("paul")]))
        id_ = paul["id"]
    before = await _things(world)
    run = Pass(world, *(() if why == "not shown" else (id_,)))
    [entry] = await run.write(_note(_thing("the bakery", same_as=id_), cites="in-other"))
    assert await _about(world, entry) == [] and await _things(world) == before
    assert "not linked to the bakery" in entry["note"]
    assert why != "not shown" or ("old" not in run.shown and "flatbread" not in str(run.answer))


async def test_members_and_nora_are_no_things(world):
    [entry] = await Pass(world).write(_note(
        _thing("ben fixture"), _thing("Nora"), _thing("binlo", "Cat Fixture")))
    [made] = (await _things(world)).values()
    assert (made.name, made.aliases) == ("binlo", [])
    assert "not linked to ben fixture" in entry["note"]


async def test_what_a_note_that_tells_of_an_acquaintance_names_is_a_thing(world):
    """It is closed to that person as the note is, and is not shown as a person."""
    [paul, entry] = await Pass(world).write(
        {**topic("paul", "person"), "name": "Paul"},
        _note(_thing("the bakery"), about=[about("paul")]))
    [bakery] = set(await _about(world, entry)) - {paul["id"]}
    assert ["acquaintance", paul["id"], None] in (await _things(world))[bakery].lineage
    [line] = [line for line in entry["neighbourhood"]["rows"].split("\n") if "bakery" in line]
    assert "no member" not in line
    [again] = await Pass(world, bakery).write(_note(_thing("bakery", same_as=bakery)))
    assert await _about(world, again) == [bakery]


@pytest.mark.parametrize("change", [
    {}, {"entities": []}, {"entities": None}, {"about": []}, {"about": [about("ben")]},
    {"places": [{"name": "cedar hall"}]}, {"entities": "the hotpot, by its ID"},
    {"content": "They met for something else."},
], ids=str)
async def test_a_revision_keeps_every_thing(world, change):
    """`about` says whom it is about anew, and nothing of the things."""
    [first] = await Pass(world).write(
        _plan("Cedar Hall", entities=[_thing("hotpot")], about=[about("ben")]))
    things = await _things(world)
    if isinstance(change.get("entities"), str):
        [pot] = [id_ for id_, row in things.items() if row.name == "hotpot"]
        change = {"entities": [_thing("binlo", same_as=pot)]}
    revise = {key: said for key, said in ({**_note(op="revise", base=first["id"]), **change}
                                          ).items() if said is not None}
    [second] = await Pass(world, first["id"], *things).write(revise)
    links = await _about(world, second)
    assert sorted({*links} - {"ben"}) == sorted(things) == sorted(await _things(world))
    assert len(links) == len({*links})
    assert ("ben" in links) == (change.get("about") != [])


async def test_a_revision_adds_what_it_names_and_a_place_that_is_new(world):
    [first] = await Pass(world).write(_plan("Cedar Hall", entities=[_thing("hotpot")]))
    before = await _about(world, first)
    [second] = await Pass(world, first["id"]).write(_plan(
        "Cedar Hall", "The old mill", entities=[_thing("wine")], op="revise", base=first["id"]))
    after = await _about(world, second)
    things = await _things(world)
    assert {things[id_].name for id_ in {*after} - {*before}} == {"The old mill", "wine"}
    assert {*before} < {*after} and len(after) == 4


async def test_a_note_from_before_that_has_no_links_is_revised_as_it_is(world):
    [old] = await Pass(world).write(_plan("Cedar Hall"))
    async with world.engine.begin() as conn:
        await conn.execute(sa.delete(EDGE).where(EDGE.c.src_id == old["id"],
                                                 EDGE.c.type == "about"))
    held = await _things(world)
    [kept] = await Pass(world, old["id"]).write(
        _plan("Cedar Hall", op="revise", base=old["id"], entities=[]))
    assert await _about(world, kept) == [] and await _things(world) == held
    assert "not linked" not in kept["note"]


async def test_the_field_is_asked_for_and_a_note_without_it_is_stored(world):
    run = Pass(world)
    note = _note()
    del note["entities"]
    [entry] = await run.write(note)
    assert entry["status"] == "admitted" and not await _things(world)
    definitions = run._tool.tool_spec["inputSchema"]["json"]["$defs"]
    for name in ("ClaimInput", "ReviseClaimInput"):
        assert "entities" in definitions[name]["required"]


@pytest.mark.parametrize("order", [1, -1], ids=["first", "last"])
@pytest.mark.parametrize("given", [True, False], ids=["with an ID", "new"])
async def test_one_name_in_one_call_is_one_thing(world, given, order):
    if given:
        await world.entity("pan", **HELD, name="frying pan")
    notes = [_note(_thing("wok", **({"same_as": "pan"} if given else {}))),
             _note(_thing("Wok"), cites="in-other"), _plan("WOK")]
    entries = await Pass(world, "pan").write(*notes[::order])
    [thing] = await _things(world)
    assert [await _about(world, entry) for entry in entries] == [[thing]] * 3


# The question before a new entity.

async def test_a_second_name_is_answered_with_what_is_held_and_nothing_is_stored(world, pot):
    run = Pass(world, embedder=_Far({"binlo": NEAR}))
    before = len(await _all(world, sa.select(CLAIM.c.id)))
    [asked] = await run.write(_note(_thing("binlo"), cites="later"))
    assert _listed(asked) == [pot]
    told = asked["neighbourhood"]["rows"]
    assert "hotpot is also called 火鍋." in told and "Cooked at the table." in told
    assert "same_as beside the name, in entities or in places" in asked["note"]
    assert len(await _all(world, sa.select(CLAIM.c.id))) == before
    # With its ID the note is linked to it, as a place too, and it stays as it was.
    held = await _things(world)
    [joined] = await run.write(_note(places=[{"name": "binlo", "same_as": pot}]))
    assert await _about(world, joined) == [pot] and await _things(world) == held


async def test_sent_again_as_it_is_the_note_makes_its_own_and_later_ones_are_asked(world, pot):
    run, note = Pass(world, pot, embedder=_Far({"binlo": NEAR})), _note(_thing("binlo"))
    [asked] = await run.write(note)
    assert _listed(asked) == [pot], "it was shown before, and may not have been noticed"
    [stored] = await run.write(note)
    [own] = await _about(world, stored)
    assert own != pot
    [later] = await run.write(_note(_thing("Binlo"), cites="later"))
    assert _listed(later)[0] == own, "an answer is good for one note, or this one made a third"


@pytest.mark.parametrize("name, vector, cites, asked", [
    ("binlo", FAR, "later", False), ("binlo", NEAR, "later", True),
    ("hotpot party", FAR, "later", True), ("「火鍋」", FAR, "in-other", True),
], ids=["far", "near", "its words", "its very name, in another room"])
async def test_what_a_name_may_mean(world, pot, name, vector, cites, asked):
    [entry] = await Pass(world, embedder=_Far({name: vector})).write(
        _note(_thing(name), cites=cites))
    assert entry["status"] == ("refused" if asked else "admitted")


async def test_the_very_name_comes_first_whatever_its_age_and_without_a_vector(world):
    for n, name in enumerate(("wine bar", "wine shop", "wine tasting")):
        await world.entity(f"b-{n}", **HELD, name=name)
    await world.entity("old", **HELD | {"asserted_at": AT - timedelta(days=900)}, name="vino",
                       aliases=["《Wine》"])
    [entry] = await Pass(world).write(_note(_thing("wine", "red")))
    assert len(_listed(entry)) == 3 and _listed(entry)[0] == "old"
    assert "vino" in entry["neighbourhood"]["rows"]
    [entry] = await Pass(world).write(_note(_thing("vino rosso")))
    assert _listed(entry) == ["old"], "so is what only shares its words"


async def test_a_name_that_only_a_note_used_leads_to_what_the_note_is_about(world, pot):
    """The entity is never told the name: it lies in the words of the note."""
    [learned] = await Pass(world, pot).write(
        _note(_thing("binlo", same_as=pot), content="Everybody wants binlo again."))
    assert await _about(world, learned) == [pot]
    [entry] = await Pass(world).write(_note(_thing("Binlo"), cites="later"))
    assert _listed(entry) == [pot]


@pytest.mark.parametrize("how", ["merged", "retired"])
async def test_only_what_still_holds_is_listed(world, how):
    await world.entity("old", **HELD, name="flatbread")
    await world.entity("new", **HELD, name="pizza")
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "old").values(state=how))
    if how == "merged":
        await write_edge(world, "old", "new", "merged_into", **{
            key: HELD[key] for key in ("basis", "reasoning", "confidence", "lineage", "exposure")})
    [entry] = await Pass(world).write(_note(_thing("flatbread")))
    if how == "merged":
        assert _listed(entry) == ["new"]
    else:
        assert len(await _about(world, entry)) == 1


async def test_what_is_private_and_who_is_no_member_is_never_listed(world):
    await _made(world, _note(_thing("wine"), cites="in-private", content="A secret wine."))
    await Pass(world).write(
        {**topic("sam", "person"), "name": "Wine Sam", "aliases": ["wine"]},
        claim_payload(citations=["in-group"], entities=[], about=[about("sam")]))
    run = Pass(world)
    [entry] = await run.write(_note(_thing("wine")))
    assert entry["status"] == "admitted" and "secret" not in str(run.answer).lower()


async def test_a_pass_over_the_past_finds_only_what_was_held_then(world):
    await world.entity("then", **HELD, name="wine", asserted_at=AT - timedelta(days=2))
    for key, name in (("since", "Wine"), ("unheard", "beer")):
        await world.entity(key, **HELD, name=name)
    clock = AT - timedelta(days=1)
    await world.item("back-then", at=clock - timedelta(hours=1), origin_room=f"signal:{ROOM}")
    [entry, unasked] = await Pass(world, "back-then", ceiling=clock, clock=clock).write(
        *(_note(_thing(name), cites="back-then") for name in ("wine", "beer")))
    assert _listed(entry) == ["then"] and unasked["status"] == "admitted"


async def test_a_note_refused_for_something_else_was_not_asked_about(world, pot):
    run = Pass(world, embedder=_Far({"binlo": NEAR, "shabu": NEAR}))
    other = _note(_thing("shabu"))
    [asked, refused] = await run.write(
        _note(_thing("binlo")), other | {"citations": ["never-shown"]})
    assert _listed(asked) == [pot] and refused["reason"] == "citation_not_shown"
    [entry] = await run.write(other)
    assert _listed(entry) == [pot]


async def test_calls_of_one_turn_wait_for_each_other_and_are_each_asked(world, pot):
    """The second was written before the answer to the first was read."""
    run = Pass(world, embedder=_Far({"binlo": NEAR, "Binlo": NEAR}))
    notes = _note(_thing("binlo")), _note(_thing("Binlo"), cites="later")
    assert [_listed(entry) for entry in await run.write_at_once(*notes)] == [[pot], [pot]]
    # Sent again side by side, the second finds what the first made.
    second, first = sorted(await run.write_at_once(*notes), key=lambda entry: entry["status"],
                           reverse=True)
    [own] = await _about(world, first)
    assert _listed(second)[0] == own != pot


@pytest.mark.parametrize("at", ["vectors", "search", "answer"])
async def test_a_call_that_is_cancelled_lets_go_and_has_asked_nothing(world, pot, monkeypatch, at):
    reached = asyncio.Event()

    async def stuck(*_: Any, **__: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    embedder = _Far({"binlo": NEAR})
    run, note = Pass(world, embedder=embedder), _note(_thing("binlo"))
    with monkeypatch.context() as patch:
        patch.setattr(*{"vectors": (embedder, "embed_query"), "search": (search, "entities_like"),
                        "answer": (search.GraphReadTools, "read")}[at], stuck)
        call = asyncio.create_task(run.write(note))
        await reached.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    async with asyncio.timeout(10):
        [entry] = await run.write(note)
    assert _listed(entry) == [pot]


@pytest.mark.parametrize("fault, cause", [
    (RetrievalUnavailableError("a_named_cause"), "a_named_cause"), (OSError("private"), "OSError"),
    (None, "TimeoutError"),
], ids=["unavailable", "failed", "slow"])
@pytest.mark.parametrize("what", ["vectors", "search"])
async def test_a_look_up_that_fails_or_is_slow_costs_no_note(
    world, pot, monkeypatch, what, fault, cause,
):
    held = []

    async def broken(*_: Any, **__: Any) -> None:
        held.append(world.engine.pool.checkedout())
        if fault is None:
            await asyncio.Event().wait()
        raise fault

    embedder = _Far()
    monkeypatch.setattr(search, "LIKE_SECONDS", 0.3)
    monkeypatch.setattr(*{"vectors": (embedder, "embed_query"),
                          "search": (search, "entities_like")}[what], broken)
    run = Pass(world, embedder=embedder)
    async with asyncio.timeout(10):
        stored, worded = await run.write(_note(_thing("binlo")), _note(_thing("hotpot party")))
    assert stored["status"] == "admitted" and "private" not in run.answer["note"]
    if what == "vectors":
        assert _listed(worded) == [pot] and not any(held), "no connection waits for a vector"
        assert run.answer["note"].endswith(f"by their words alone: {cause}.")
    else:
        assert worded["status"] == "admitted"
        assert run.answer["note"].endswith(f"not compared with what is held: {cause}.")
