"""The tools and the search of memory, asked about the same rows in the database with the people of
docs/design/principles.md: a message of another room, and what is kept of a tool's answer."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.identity import room_handle
from nora.domain.lineage import LiveRoom, said
from nora.infra.sql.cognitive_graph_schema import NORA_PASS_OUTPUT, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema_social import SOCIAL_ITEM
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    act_pass,
    before_the_model,
    begin_pass_tool,
    looked_up,
    record_pass_tool,
    settle_pass,
    wire,
)
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import Scenario
from tests.unit.test_before_sending import ANNA, CARL, DORA, FRIENDS, GAMES, PEOPLE, F, G, _pass
from tests.unit.test_tools_ask_clearance import COLUMNS, NOW, QUESTIONS, Tools

SAID = {F: "the picnic is on Sunday", G: "the picnic is a surprise"}


@pytest.fixture
async def world(clean_pg_url) -> AsyncIterator[Any]:
    world = Tools()
    engine = create_sql_engine(clean_pg_url)
    world.db = Scenario(engine, world.persons, world.policy)
    world.records = SqlRecordStore(engine)
    world.graph = wire.graph_read_tools(
        engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG)
    for room, body in SAID.items():
        await world.db.item(f"said:{room}", body, unit="unit", room=room.partition(":")[2],
                            origin_room=room, person=ANNA, at=NOW - timedelta(hours=1),
                            typed_words=True)
    yield world
    await engine.dispose()


async def _both(world: Any, place: str, room: str) -> tuple[bool, bool]:
    """Whether the tool that reads a room, and whether search, shows what was said there."""
    read = await world.ask(place, "transcript_read", room=room_handle(room))
    found = await world.ask(place, "graph_search", exact_terms=["picnic"], kind="message")
    assert {read["status"], found["status"]} <= {"ok", "nothing_found"}, (read, found)
    return SAID[room] in str(read), SAID[room] in str(found)


async def test_a_message_opens_in_the_tool_where_it_opens_in_search(world) -> None:
    async def opened() -> dict[tuple[str, str], bool]:
        found = {}
        for place in COLUMNS:
            for room in SAID:
                tool, search = await _both(world, place, room)
                assert tool is search, (place, room)
                found[place, room] = tool
        return found

    before = {(FRIENDS, F): True, (FRIENDS, G): False, (GAMES, F): True, (GAMES, G): True,
              (ANNA, F): True, (ANNA, G): True, (CARL, F): True, (CARL, G): False}
    assert await opened() == before
    world.joins(DORA, GAMES)
    assert await opened() == {**before, (GAMES, F): False}
    world.leaves(DORA, GAMES)
    assert await opened() == before


async def test_the_place_of_a_post_is_told_by_the_tool_where_search_tells_it(world) -> None:
    async with world.db.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="a-post", unit="unit", kind="item"))
        at = NOW - timedelta(hours=2)
        await conn.execute(sa.insert(SOCIAL_ITEM).values(
            graph_id="a-post", unit="unit", network="instagram", item_id="1", account="anna",
            source_kind="post", person=ANNA, identities=[ANNA], origin="poll", taken_at=at,
            seen_at=at, occurred_at=at, asserted_at=at, caption="our picnic",
            location="the harbour"))
    world.location = frozenset({GAMES})  # Only there do Anna and Ben tell where they are.
    world.graph = wire.graph_read_tools(
        world.db.engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG)
    for place, told in ((GAMES, True), (FRIENDS, False)):
        read = await world.ask(place, "social_read", **QUESTIONS["social_read"])
        found = await world.ask(place, "graph_search", exact_terms=["picnic"], kind="item")
        assert "a post of" in str(read) and "our picnic" in str(found), place
        assert ("the harbour" in str(read), "the harbour" in str(found)) == (told, told), place


async def test_what_a_search_or_a_read_shows_is_from_where_each_row_is(world) -> None:
    for tool, asked in (("graph_search", {"exact_terms": ["picnic"], "kind": "message"}),
                        ("graph_read", {"id": f"said:{F}"})):
        with _pass(G):
            answer = await world.ask(GAMES, tool, **asked)
            found, seen = looked_up({G}), before_the_model()
        assert SAID[F] in str(answer), answer
        assert found is not None and set(found.entries()) == {said(F)}
        assert seen is not None and not seen.untold


async def _kept(world: Any, pass_id: str, tool: str, **asked: Any) -> str:
    """A turn in Games that uses one tool; the id of what is kept of its answer."""
    _, acts = wiring(world.db, clock=lambda: NOW)
    context = replace(CONTEXT, unit="unit", room=G, pass_id=pass_id)
    use = {"name": tool, "toolUseId": pass_id, "input": asked}
    with act_pass(ActAuthority("unit", room=G, pass_context=context), ActEnvelope(acts)):
        begin_pass_tool(use, native=True)
        answer = await world.ask(GAMES, tool, **asked)
        await record_pass_tool(use, answer.get("status", "ok"), [{"text": json.dumps(answer)}])
        await settle_pass()
    out = NORA_PASS_OUTPUT.c
    async with world.db.engine.connect() as conn:
        return str(await conn.scalar(sa.select(out.graph_id).where(
            out["pass"] == pass_id, out.output_kind == "tool_call")))


async def _opened(world: Any, place: str, *kept: str, guest: bool = False) -> set[str]:
    reading = ReadingRoom("signal", place, LiveRoom(
        frozenset(PEOPLE[place]), unnamed=int(guest)), expected_unit="unit")
    async with wire.graph_query_engine(
        world.db.engine, world.access, world.lineage(), zone=HONG_KONG,
    ).open_audience(reading, frozenset(), GraphReadTime(NOW + timedelta(days=1)),
                    GraphReadBudget(32, 32, 32, 32, 10)) as read:
        page = await read.open_rows(kept)
    return {row.graph_id for row in page.values}


async def test_a_kept_answer_is_opened_only_where_what_it_was_made_from_is(world) -> None:
    here = await _kept(world, "of-games", "transcript_read")
    there = await _kept(world, "of-friends", "transcript_read", room=room_handle(F))
    play = await _kept(world, "of-play", "activity_read", names=["Carl"])
    sums = await _kept(world, "of-nothing", "math_run", expression="1+1")
    kept = (here, there, play, sums)
    assert SAID[F] in await _content(world, there)
    assert await _opened(world, GAMES, *kept) == set(kept)
    assert await _opened(world, GAMES, *kept, guest=True) == {here, sums}
    assert await _opened(world, FRIENDS, *kept) == set(), "Carl is not in Games"


async def _content(world: Any, kept: str) -> str:
    async with world.db.engine.connect() as conn:
        return str(await conn.scalar(sa.select(NORA_PASS_OUTPUT.c.content).where(
            NORA_PASS_OUTPUT.c.graph_id == kept)))
