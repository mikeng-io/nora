"""Whoever writes a note says only that an entry is a person who is no member; code marks what
tells something of them, so that it can be closed to them one day. Through `graph_propose`, on real
Postgres."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ACQUAINTANCE, Lineage
from nora.infra.sql.cognitive_graph_schema import CLAIM, ENTITY
from nora.memory.app.act_scope import resolve_graph_handle
from tests.infra.test_graph_propose import PERSON, about, claim_payload, propose, topic, wake_scope
from tests.infra.test_graph_propose import scenario as scenario

SHOWN = ("observed-source", "later-source", "entity-person")


@pytest.fixture
async def world(scenario: Any) -> Any:
    for source in ("observed-source", "later-source"):
        await scenario.item(source)
    await scenario.entity("entity-person", pointer_kind="identity", pointer_ref=PERSON)
    return scenario


async def _told_of(world: Any, table: sa.Table, key: str) -> set[str | None]:
    async with world.engine.connect() as conn:
        raw = await conn.scalar(sa.select(table.c.lineage).where(table.c.id == key))
    return {entry.subject for entry in Lineage.from_json(raw).entries()
            if entry.kind == ACQUAINTANCE}


async def _written(world: Any, *operations: dict[str, Any]) -> list[str]:
    answer = await propose(world, list(operations))
    assert {entry["status"] for entry in answer["operations"]} == {"admitted"}, answer
    return [resolve_graph_handle(entry["id"]) for entry in answer["operations"]]


async def _full(world: Any, table: sa.Table) -> list[str]:
    async with world.engine.connect() as conn:
        return list(await conn.scalars(sa.select(table.c.id)))


def _of(sort: str = "noticed", **changes: Any) -> dict[str, Any]:
    return claim_payload(**{"part": "situation", "sort": sort, "about": [about()], **changes})


async def test_what_tells_of_a_person_says_so_and_what_is_made_from_it_too(world) -> None:
    with wake_scope(*SHOWN):
        who, note = await _written(world, topic(what="person"), claim_payload(
            about=[about(), about("entity-person")], content="A former colleague."))
        drawn, = await _written(world, claim_payload(
            content="They worked together.", citations=["later-source"], about=[
                about("entity-person")]))
        await _written(world, {"op": "add_edge", "type": "draws_on", "source": drawn,
                               "target": note, "citations": [], "reasoning": "deduced",
                               "confidence": "high"})
        revised, = await _written(world, claim_payload(
            op="revise", base=note, content="A former colleague, now abroad.",
            citations=["later-source"]))
    assert await _told_of(world, ENTITY, who) == await _told_of(world, CLAIM, note) == {who}
    assert await _told_of(world, CLAIM, revised) == {who}
    assert await _told_of(world, CLAIM, drawn) == set(), "a later edge changes no words"


@pytest.mark.parametrize("what", ["place", "game", "subject"])
async def test_what_is_no_person_marks_nothing(world, what: str) -> None:
    with wake_scope(*SHOWN):
        await _written(world, topic(what=what), _of())
    for table in (ENTITY, CLAIM):
        for key in await _full(world, table):
            assert await _told_of(world, table, key) == set()


async def test_a_plan_tells_nothing_of_who_is_part_of_it_until_it_is_told_how_it_went(
    world,
) -> None:
    with wake_scope(*SHOWN):
        who, plan = await _written(
            world, topic(what="person"), _of("plan", content="Dinner with them."))
        moved, = await _written(world, claim_payload(
            op="revise", base=plan, part="situation", content="Dinner at eight.",
            citations=["later-source"]))
        assert await _told_of(world, CLAIM, plan) == await _told_of(world, CLAIM, moved) == set()
        held, = await _written(world, claim_payload(
            op="revise", base=moved, part="situation", sort="noticed",
            content="At dinner they said they are ill.", citations=["later-source"]))
    assert await _told_of(world, CLAIM, held) == {who}


@pytest.mark.parametrize("what", [None, "member", ""])
async def test_an_entry_that_does_not_say_what_it_is_for_is_not_made(world, what) -> None:
    asked = topic() if what is None else topic(what=what)
    if what is None:
        del asked["what"]
    with wake_scope(*SHOWN):
        answer = await propose(world, [asked, _of()])
    refused = answer["operations"][0]
    assert refused["status"] == "refused" and "person for somebody who is no member" in (
        refused["note"])
    assert await _full(world, ENTITY) == ["entity-person"] and not await _full(world, CLAIM)
