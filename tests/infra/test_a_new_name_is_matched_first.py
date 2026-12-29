"""Before a note makes an entity of a new name, whoever writes it is shown what is held like it, and
says whether it is that. With invented vectors, on real Postgres, as a reflection writes."""

from __future__ import annotations

import asyncio
import math
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.infra.sql.cognitive_graph_schema import CLAIM, ENTITY, GRAPH_SEARCH
from nora.infra.sql.schema import EMBEDDING_DIMENSIONS
from nora.memory import ActAuthority, act_pass, wire
from nora.memory.adapters.tools import search
from nora.memory.app.act_scope import pass_shown, resolve_graph_handle
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.row_header import DO_NOT_SHARE
from nora.obs.metrics import Metrics
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.infra.test_graph_propose import WAKE, claim_payload, topic
from tests.infra.test_notes_name_their_entities import (
    ALONE,
    HELD,
    SHOWN,
    _all,
    _ids,
    _note,
    _thing,
    _things,
    _write,
)
from tests.infra.test_notes_name_their_entities import scenario as scenario
from tests.infra.test_notes_name_their_entities import world as world
from tests.infra.test_retrieval_scope import PERSON, ROOM, UNIT, write_edge
from tests.infra.test_room_busy import service, slots
from tests.test_room_tools import _call

MODEL = "fixture-model"


def _at(likeness: float, axis: int = 1) -> list[float]:
    """A vector that has this cosine with the first axis."""
    vector = [0.0] * EMBEDDING_DIMENSIONS
    vector[0], vector[axis] = likeness, math.sqrt(1 - likeness**2)
    return vector


NEAR, FAR = _at(0.51), _at(0.49)


async def _embedded(world: Any, *names: str) -> None:
    """Each of these entities lies on the first axis, as the worker would have embedded it."""
    s = GRAPH_SEARCH.c
    ids = [id_ for id_, row in (await _things(world)).items() if row.name in names]
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(s.graph_id.in_(ids)).values(
            embedding=_at(1.0), embedding_model=MODEL))


class Pass:
    """One reflection pass: what it was shown stays, call after call."""

    def __init__(self, world: Any, embedder: Any) -> None:
        access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
        wire.tell_acquaintances(world.engine, access)
        lineage = LineagePolicy.from_policy(world.policy, access=access)
        self._world, self.shown = world, set(SHOWN)
        self._surface = wire.WakeToolSurface(
            service(world, slots(world)),
            wire.graph_read_tools(world.engine, access, lineage, embedder, MODEL),
            lambda platform, id_: Room(platform=platform, conversation_id=id_,
                                       roster_source=None, access=access),
            Metrics(), content_checks=False, offered=wire.WAKE_TOOLS,
            allowed_operations=wire.WAKE_OPERATIONS)
        self._tool: Any = None

    async def write(self, *notes: dict[str, Any]) -> dict[str, Any]:
        if self._tool is None:
            now = await self._world.now()
            [self._tool] = [tool for tool in self._surface.bind(ALONE, now, lambda: None)
                            if tool.tool_name == "graph_propose"]
        everywhere = ActAuthority(UNIT, pass_context=replace(WAKE, room=None))
        with act_pass(everywhere, shown=frozenset(self.shown)):
            answer = await _call(self._tool, operations=[*notes])
            self.shown |= pass_shown() or set()
            for entry in answer["operations"]:
                for key in entry.get("neighbourhood", {}).get("keys", ()):
                    key[1] = resolve_graph_handle(key[1])
        return answer


async def _notes(world: Any) -> int:
    return len(await _all(world, sa.select(CLAIM.c.id)))


def _listed(entry: dict[str, Any]) -> list[str]:
    """The held things that a refused note is asked about, in the order of the answer."""
    assert (entry["status"], entry["reason"]) == ("refused", "entity_like"), entry
    kinds, ids = zip(*entry["neighbourhood"]["keys"], strict=True)
    held = kinds.count("entity")
    assert kinds[:held] == ("entity",) * held, "these are told before the notes about them"
    return [*ids[:held]]


@pytest.fixture
async def pot(world: Any) -> str:
    """The hotpot that people of the group spoke of before."""
    [first, _] = await _write(
        world, _note(_thing("hotpot", "火鍋"), content="Cooked at the table."),
        _note(_thing("hotpot"), cites="later"))
    await _embedded(world, "hotpot")
    return _ids(first)["hotpot"]


async def test_a_second_name_is_answered_with_what_is_held_and_nothing_is_stored(world, pot):
    reflection = Pass(world, FakeQueryEmbedder({"binlo": NEAR}))
    before = await _notes(world)
    answer = await reflection.write(_note(_thing("binlo"), cites="later"))
    [entry] = answer["operations"]
    assert _listed(entry) == [pot]
    told = entry["neighbourhood"]["rows"]
    assert "hotpot is also called 火鍋." in told and "Cooked at the table." in told
    assert "as same_as beside the name, in entities or in places" in entry["note"]
    assert (await _notes(world), len(await _things(world))) == (before, 1)
    assert pot in reflection.shown
    # With its ID the note joins it, and the entity learns the name.
    [joined] = (await reflection.write(
        _note(_thing("binlo", same_as=pot), cites="later")))["operations"]
    assert _ids(joined) == {"binlo": pot}
    assert (await _things(world))[pot].aliases == ["火鍋", "binlo"]


async def test_a_place_that_was_asked_about_is_joined_with_the_id_beside_its_name(world, pot):
    reflection = Pass(world, FakeQueryEmbedder({"The pot house": NEAR}))
    plan = _note(sort="plan", places=[{"name": "The pot house"}], cites="later")
    [entry] = (await reflection.write(plan))["operations"]
    assert _listed(entry) == [pot]
    [joined] = (await reflection.write(
        {**plan, "places": [{"name": "The pot house", "same_as": pot}]}))["operations"]
    assert _ids(joined) == {"The pot house": pot} and [*await _things(world)] == [pot]


async def test_the_same_note_sent_again_makes_an_entry_of_its_own(world, pot):
    others = "noodles", "dumplings", "congee", "pizza"
    for name in others:  # More than one answer lists, so some are still not shown.
        [other] = await _write(world, _note(_thing(name)))
        assert other["status"] == "admitted"
    await _embedded(world, *others, "hotpot")
    reflection = Pass(world, FakeQueryEmbedder({"barbecue": NEAR}))
    note = _note(_thing("barbecue"), cites="later")
    [asked] = (await reflection.write(note))["operations"]
    assert len(_listed(asked)) == 3
    [stored] = (await reflection.write(note))["operations"]
    assert _ids(stored)["barbecue"] not in {pot, *_listed(asked)}
    assert len(await _things(world)) == 6


@pytest.mark.parametrize("vector, name, asked", [
    (FAR, "binlo", False), (NEAR, "binlo", True), (FAR, "hotpot party", True),
], ids=["far", "near", "by its words"])
async def test_only_what_lies_near_or_has_the_words_is_asked_about(
    world, pot, vector, name, asked,
):
    [entry] = (await Pass(world, FakeQueryEmbedder({name: vector})).write(
        _note(_thing(name), cites="later")))["operations"]
    assert entry["status"] == ("refused" if asked else "admitted")


async def test_a_known_name_is_not_asked_about_and_what_was_shown_before_is_once(world, pot):
    embedder = FakeQueryEmbedder({"hotpot": NEAR, "binlo": NEAR})
    await _write(world, _note(_thing("noodles")))
    await _embedded(world, "noodles", "hotpot")
    known = await Pass(world, embedder).write(_note(_thing("hotpot"), cites="later"))
    assert _ids(known["operations"][0]) == {"hotpot": pot}
    reflection, looked_up = Pass(world, embedder), len(embedder.calls)
    reflection.shown |= {*await _things(world)}
    [by_id] = (await reflection.write(
        _note(_thing("shabu", same_as=pot), cites="later")))["operations"]
    assert _ids(by_id) == {"shabu": pot} and len(embedder.calls) == looked_up
    await _embedded(world, "hotpot")  # It learned a name.
    note = _note(_thing("binlo"), cites="later")
    [entry] = (await reflection.write(note))["operations"]
    assert pot in _listed(entry), "it was shown, and may not have been noticed"
    [stored] = (await reflection.write(_note(_thing("Binlo"), cites="later")))["operations"]
    assert _ids(stored)["Binlo"] != pot


@pytest.mark.parametrize("beside", [
    {"entities": [_thing("Binlo")]}, {"entities": [], "sort": "plan", "places": [{
        "name": "BINLO"}]}, {"entities": [], "sort": "plan", "places": [{"name": "the pot"}]},
], ids=["another note", "a place", "a place by another name"])
async def test_a_name_given_with_an_id_in_the_call_is_not_asked_about(world, pot, beside):
    embedder = FakeQueryEmbedder({"binlo": NEAR, "Binlo": NEAR, "BINLO": NEAR, "the pot": NEAR})
    answer = await Pass(world, embedder).write(
        _note(cites="in-other") | beside,
        _note(_thing("binlo", "the pot", same_as=pot), cites="later"))
    assert [entry["status"] for entry in answer["operations"]] == ["admitted"] * 2
    assert not embedder.calls


async def test_nor_is_one_whose_id_is_given_with_a_place(world, pot):
    embedder = FakeQueryEmbedder({"Binlo": NEAR})
    answer = await Pass(world, embedder).write(
        _note(_thing("Binlo"), cites="in-other"), _note(
            sort="plan", cites="later", places=[{"name": "binlo", "same_as": pot}]))
    assert [entry["status"] for entry in answer["operations"]] == ["admitted"] * 2
    assert not embedder.calls


@pytest.mark.parametrize("how", ["merged", "retired", "replaced"])
async def test_what_holds_no_more_is_never_listed(world, pot, how):
    if how == "retired":
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == pot).values(state="retired"))
    else:
        await world.entity("new", replaces=pot if how == "replaced" else None, **HELD | {
            "name": "flatbread"})
    if how == "merged":
        await write_edge(world, pot, "new", "merged_into", basis="inferred",
                         reasoning="deduced", confidence="high")
    await _embedded(world, "hotpot")
    [entry] = (await Pass(world, FakeQueryEmbedder({"hotpot party": NEAR})).write(
        _note(_thing("hotpot party"), cites="later")))["operations"]
    assert set(_ids(entry)) == {"hotpot party"}


async def test_the_notes_about_it_are_told_as_everywhere_else(world, pot):
    """Without a position or an ID in their words, and marked where they may not be told on."""
    await world.item("inside", person=PERSON, origin_room=f"signal:{ROOM}", exposure="internal")
    await _write(world, _note(_thing("hotpot"), cites="inside", content=(
        f"They met at 22.27834, 114.17469 for {pot}.")), shown=SHOWN | {"inside"})
    [entry] = (await Pass(world, FakeQueryEmbedder({"binlo": NEAR})).write(
        _note(_thing("binlo"), cites="later")))["operations"]
    [line] = [line for line in entry["neighbourhood"]["rows"].split("\n") if "They met" in line]
    assert "22.27" not in line and pot not in line and DO_NOT_SHARE in line


async def test_the_title_of_a_private_note_about_it_is_not_told(world, pot):
    await _write(world, _note(content="A secret dinner", cites="in-private", about=[{
        "target": pot, "reasoning": "told", "confidence": "high"}]), shown=SHOWN | {pot})
    [entry] = (await Pass(world, FakeQueryEmbedder({"binlo": NEAR})).write(
        _note(_thing("binlo"), cites="later")))["operations"]
    assert _listed(entry) == [pot] and "secret" not in str(entry)


async def test_what_a_private_chat_names_is_never_listed_and_nor_is_anybody(world):
    """A person who is no member is named the same as the thing."""
    await _write(world, _note(_thing("hotpot"), cites="in-private", content="A secret dinner"),
                 _note(_thing("hot pot"), cites="in-other"),
                 {**topic("sam", "person"), "name": "Sam Hotpot"},
                 claim_payload(citations=["in-group"], about=[{
                     "target": "sam", "reasoning": "told", "confidence": "high"}]))
    await _embedded(world, "hotpot", "hot pot", "Sam Hotpot")
    [entry] = (await Pass(world, FakeQueryEmbedder({"hotpot tonight": NEAR})).write(
        _note(_thing("hotpot tonight"))))["operations"]
    [other] = [id_ for id_, row in (await _things(world)).items() if row.name == "hot pot"]
    assert _listed(entry) == [other], "the reflection may know what a group names"
    assert "secret" not in str(entry)


async def test_the_very_name_in_another_room_is_asked_about_and_joined_by_nora_alone(world):
    """It is told first, before what only lies nearer, and has no vector yet."""
    others = "noodles", "dumplings", "congee"
    [first, *_] = await _write(
        world, _note(_thing("火鍋"), title="Dinner in May"),
        *(_note(_thing(name), cites="in-other") for name in others))
    pot = _ids(first)["火鍋"]
    await _embedded(world, *others)
    note = _note(_thing("火鍋"), cites="in-other")
    reflection = Pass(world, FakeQueryEmbedder({"火鍋": NEAR}))
    [entry] = (await reflection.write(note))["operations"]
    listed = _listed(entry)
    assert listed[0] == pot and len(listed) == 3
    [joined] = (await reflection.write(
        {**note, "entities": [_thing("火鍋", same_as=pot)]}))["operations"]
    own, given = (one["id"] for one in joined["entities"])
    assert given == pot != own
    # The room has its own now, so another pass asks nothing and joins nothing across rooms.
    again = await Pass(world, FakeQueryEmbedder({"火鍋": NEAR})).write(note)
    assert [one["id"] for one in again["operations"][0]["entities"]] == [own]


class _Slow:
    async def embed_query(self, text: str) -> list[float]:
        await asyncio.Event().wait()
        raise AssertionError


@pytest.mark.parametrize("embedder, cause", [
    (FakeQueryEmbedder(fail=ConnectionError("a fixture that is down")), "ConnectionError"),
    (_Slow(), "TimeoutError"),
], ids=["down", "slow"])
async def test_without_vectors_the_words_are_still_looked_for(
    world, pot, monkeypatch, embedder, cause,
):
    monkeypatch.setattr(search, "LIKE_SECONDS", 0.2)
    async with asyncio.timeout(10):
        answer = await Pass(world, embedder).write(
            _note(_thing("binlo"), cites="later"), _note(_thing("hotpot party"), cites="later"))
    stored, asked = answer["operations"]
    assert set(_ids(stored)) == {"binlo"} and _listed(asked) == [pot]
    assert answer["note"].endswith(f"compared by their words alone: {cause}.")
    assert "fixture" not in str(answer["note"])


@pytest.mark.parametrize("fault, cause", [
    (RetrievalUnavailableError("a_named_cause"), "a_named_cause"), (OSError("private"), "OSError"),
    (None, "TimeoutError"),
], ids=["unavailable", "failed", "slow"])
async def test_a_search_that_fails_or_is_slow_costs_no_note(
    world, pot, monkeypatch, fault, cause,
):
    async def ranked(*_, **__):
        await (asyncio.Event().wait() if fault is None else asyncio.sleep(0))
        raise fault

    monkeypatch.setattr(search, "LIKE_SECONDS", 0.2)
    monkeypatch.setattr(search, "ranked_matches", ranked)
    async with asyncio.timeout(10):
        answer = await Pass(world, FakeQueryEmbedder({"hotpot party": NEAR})).write(
            _note(_thing("hotpot party"), cites="later"))
    assert set(_ids(answer["operations"][0])) == {"hotpot party"}
    assert answer["note"].endswith(f"not compared with what is held: {cause}.")


async def test_no_connection_is_held_while_the_vectors_are_awaited(world, pot):
    held = []

    class Watching:
        async def embed_query(self, text: str) -> list[float]:
            await asyncio.sleep(0.05)
            held.append(world.engine.pool.checkedout())
            return NEAR

    [entry] = (await Pass(world, Watching()).write(
        _note(_thing("binlo"), _thing("wine"), cites="later")))["operations"]
    assert _listed(entry) == [pot] and held == [0, 0]


async def test_held_things_that_cannot_be_told_are_said_to_be_unread(world, pot, monkeypatch):
    reflection = Pass(world, FakeQueryEmbedder({"binlo": NEAR}))

    async def unread(*_, **__):
        raise RetrievalUnavailableError("a_named_cause")

    note = _note(_thing("binlo"), cites="later")
    with monkeypatch.context() as patch:
        patch.setattr(RetrievalService, "retrieve", unread)
        [entry] = (await reflection.write(note))["operations"]
    assert entry["reason"] == "entity_like" and entry["neighbourhood"]["status"] == "unavailable"
    assert "a_named_cause" in entry["neighbourhood"]["note"]
    [stored] = (await reflection.write(note))["operations"]
    assert _ids(stored)["binlo"] != pot


async def test_two_new_names_have_one_answer(world, pot):
    [other] = await _write(world, _note(_thing("the logo"), title="Colours of the logo"))
    embedder = FakeQueryEmbedder({"binlo": NEAR, "logo draft": FAR, "wine": _at(0.1)})
    reflection = Pass(world, embedder)
    note = _note(_thing("binlo"), _thing("wine"), places=[{"name": "logo draft"}], cites="later")
    [entry] = (await reflection.write(note))["operations"]
    assert set(_listed(entry)) == {pot, _ids(other)["the logo"]}
    [stored] = (await reflection.write(note))["operations"]
    assert set(_ids(stored)) == {"binlo", "wine", "logo draft"}
    assert sorted(embedder.calls) == ["binlo", "logo draft", "wine"], "each is looked up once"
