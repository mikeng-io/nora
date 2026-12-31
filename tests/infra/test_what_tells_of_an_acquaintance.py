"""Whoever writes a note says only that an entry is a person who is no member; code marks what
tells something of them, so that it can be closed to them one day. Through `graph_propose`, on real
Postgres."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import links_in
from nora.domain.acquaintances import closed_to
from nora.domain.lineage import ACQUAINTANCE, Lineage
from nora.infra.sql.cognitive_graph_schema import CLAIM, ENTITY
from nora.memory import ActAuthority, ReadingRoom, act_pass, wire
from nora.memory.app.act_scope import resolve_graph_handle
from tests.infra.test_graph_propose import (
    PERSON,
    SCOPE,
    WAKE,
    about,
    claim_payload,
    propose,
    topic,
    wake_scope,
)
from tests.infra.test_graph_propose import scenario as scenario
from tests.infra.test_retrieval_scope import UNIT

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


async def _written(world: Any, *operations: dict[str, Any], scope: Any = SCOPE) -> list[str]:
    answer = await propose(world, list(operations), scope)
    assert {entry["status"] for entry in answer["operations"]} == {"admitted"}, answer
    return [resolve_graph_handle(entry["id"]) for entry in answer["operations"]]


async def _full(world: Any, table: sa.Table) -> list[str]:
    async with world.engine.connect() as conn:
        return list(await conn.scalars(sa.select(table.c.id)))


def _of(sort: str = "noticed", **changes: Any) -> dict[str, Any]:
    return claim_payload(**{"part": "situation", "sort": sort, "about": [about()], **changes})


def _is_a_member(**changes: Any) -> dict[str, Any]:
    return claim_payload(**{"content": "They are the member.", "attribute": "Same_person",
                            "about": [about(), about("entity-person")], **changes})


async def _closed(world: Any) -> frozenset[str]:
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    wire.tell_acquaintances(world.engine, access)
    before = closed_to(await links_in(access, UNIT), frozenset({PERSON}))
    assert not before.unread
    return before.records


async def test_what_tells_of_a_person_says_so_and_what_is_made_from_it_too(world) -> None:
    with wake_scope(*SHOWN):
        who, note = await _written(world, topic(what="person"), claim_payload(
            about=[about(), about("entity-person")], content="A former colleague."))
        drawn, = await _written(world, claim_payload(
            content="They worked together.", citations=["later-source"], about=[
                about("entity-person")]))
        made_from = {"op": "add_edge", "type": "draws_on", "source": drawn, "target": note,
                     "citations": [], "reasoning": "deduced", "confidence": "high"}
        refused, = (await propose(world, [made_from]))["operations"]
        assert (refused["reason"], refused["field"]) == ("scope_widening", "source")
        assert "revise the source first so that it is about them too" in refused["note"]
        drawn, = await _written(world, claim_payload(
            op="revise", base=drawn, content="They worked together.", citations=["later-source"],
            about=[about(who), about("entity-person")]))
        await _written(world, {**made_from, "source": drawn})
        revised, = await _written(world, claim_payload(
            op="revise", base=note, content="A former colleague, now abroad.",
            citations=["later-source"]))
    assert await _told_of(world, ENTITY, who) == await _told_of(world, CLAIM, note) == {who}
    assert await _told_of(world, CLAIM, revised) == {who}
    assert await _told_of(world, CLAIM, drawn) == {who}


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


async def test_what_she_wrote_is_closed_to_the_person_once_they_are_linked(world) -> None:
    """The writer and the readers agree: what is marked here is what a link closes."""
    # As she runs: over the whole unit. In a room with them the link would be closed to her too.
    alone = replace(SCOPE, room=ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
    everywhere = ActAuthority(WAKE.unit, pass_context=replace(WAKE, room=None))
    with act_pass(everywhere, shown=frozenset(SHOWN)):
        who, note, plan, link = await _written(
            world, topic(what="person"), _of(content="They are divorced."),
            _of("plan", content="Dinner with them.", citations=["later-source"]),
            _is_a_member(), scope=alone)
        assert {who, note, link, "observed-source"} <= await _closed(world)
        assert not {plan, "later-source"} & await _closed(world)
        nobody, = (await propose(world, [claim_payload(
            op="revise", base=link, content="Still them.", about=[])], alone))["operations"]
        assert (nobody["status"], nobody["field"]) == ("refused", "attribute")
        assert note in await _closed(world)
        doubted, = await _written(world, claim_payload(
            op="revise", base=link, content="Perhaps they are the member.",
            confidence="low"), scope=alone)
        assert not await _closed(world), "she no longer thinks it likely"
        await _written(world, claim_payload(op="revise", base=doubted, content="It is them.",
            confidence="high"), scope=alone)
        assert note in await _closed(world)


@pytest.mark.parametrize("ends", [
    [], [about()], [about("entity-person")], [about("other-topic"), about("entity-person")],
    [about(), about("other-person")], [about(), about("other-topic")],
    [about(), about("entity-person"), about("other-topic")],
], ids=["nobody", "no member", "no entry", "a thing", "two entries", "an entry and a thing",
        "a third"])
async def test_a_link_is_between_one_entry_and_one_member(world, ends) -> None:
    with wake_scope(*SHOWN):
        answer = await propose(world, [
            topic(what="person"), topic("other-person", "person"), topic("other-topic"),
            _of(), _of(about=[about("other-person"), about("other-topic")]),
            _is_a_member(about=ends)])
    assert [one["status"] for one in answer["operations"]] == ["admitted"] * 5 + ["refused"]
    assert "one entry of a person who is no member and one member" in answer["operations"][-1][
        "note"]
    assert not await _closed(world)


async def test_she_is_shown_that_somebody_is_no_member(world) -> None:
    with wake_scope(*SHOWN):
        answer = await propose(world, [topic(what="person"), _of()])
        rows = answer["operations"][0]["neighbourhood"]["rows"]
        assert "Generated subject. A person who is no member." in rows, rows
        other = await propose(world, [topic(), _of(citations=["later-source"])])
    assert "no member" not in other["operations"][0]["neighbourhood"]["rows"]
