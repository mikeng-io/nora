"""A live call's pass on real Postgres: what it opens with, its looks, its lines, and the one deed
it leaves however it ends (docs/design/voice/live-call.md). A script stands in for the speech
model. Generated placeholders."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.framing import LIVE_HEADER
from nora.domain.spoken import call_hold, spoken_state
from nora.engagement.live import CallRefused, LiveCall
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_DEED,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id
from nora.infra.sql.schema import ROOM_HOLD
from tests.integration.live_call_world import Calls, live_calls
from tests.integration.portal_world import (
    GROUP,
    OTHER,
    PERSON,
    UNIT,
    owe,
    portal_lines,
)

pytestmark = pytest.mark.integration

_ROW = {"unit": UNIT, "exposure": "external", "writer": "fixture",
        "asserted_at": datetime(2026, 11, 1, tzinfo=UTC)}
SUPPER = "Fixture supper at the quayside on Friday at seven"


@pytest.fixture
async def calls(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[Calls]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    async with live_calls(clean_pg_url, tmp_path) as world:
        yield world


def _states(rows: list[dict[str, Any]]) -> list[tuple[str, str | None, str]]:
    return [(row["body"], spoken_state(row["raw_json"]), row["delivery_status"]) for row in rows]


async def test_a_call_opens_with_her_doctrine_its_context_and_only_looks(calls):
    call, opening = await calls.open()
    assert "# You are on a call" in opening.instructions
    assert PERSON in opening.instructions or f"Fixture {PERSON}" in opening.instructions
    names = {look["name"] for look in opening.looks}
    assert "graph_search" in names
    assert not {"message_send", "graph_commit", "silence"} & names
    assert all(look["schema"]["type"] == "object" for look in opening.looks)
    await calls.passes.end(call)


async def test_a_look_answers_from_the_graph_and_belongs_to_the_calls_deed(calls):
    await owe(calls.world, SUPPER, at_ms=int(
        (datetime.now(UTC) - timedelta(hours=3)).timestamp() * 1000))
    call, _ = await calls.open()
    look = await call.look("look-1", "graph_search", {"exact_terms": ["quayside"]})
    assert look.outcome == "found" and SUPPER in look.said
    assert (await call.look("look-2", "message_send", {"text": "x"})).outcome == "unavailable"
    await calls.passes.end(call)
    [deed] = await calls.rows(GRAPH_DEED)
    looked = [row for row in await calls.rows(NORA_PASS_OUTPUT) if "graph_search" in
              json.dumps(row, default=str)]
    assert deed["pass"] == call.pass_id and {row["pass"] for row in looked} == {call.pass_id}


async def test_a_call_opens_with_what_is_remembered_of_its_person_since_yesterday(calls):
    await owe(calls.world, SUPPER, at_ms=int(
        (datetime.now(UTC) - timedelta(hours=3)).timestamp() * 1000))
    call, opening = await calls.open()
    _, _, lately = opening.instructions.partition(
        "What you found when you looked at their yesterday and today:")
    looked, closed, _ = lately.partition("</graph_search>")
    assert closed and SUPPER in looked
    await calls.passes.end(call)


async def test_how_her_unit_talks_is_known_in_a_call_and_is_what_it_opens_on(calls):
    """Learned in the group, it holds in the call, and is asked for after everything it is in."""
    graph, unit = SqlCognitiveGraph(calls.world.engine), pointer_id(UNIT, "unit", UNIT)
    await graph.create(ENTITY, {
        **_ROW, "id": unit, "kind": "entity", "basis": "computed", "state": "admitted",
        "name": UNIT, "pointer_kind": "unit", "pointer_ref": UNIT})
    await graph.create(CLAIM, {
        **_ROW, "id": "how-they-talk", "kind": "claim", "basis": "inferred", "state": "live",
        "part": "trait", "reasoning": "deduced", "confidence": "high",
        "origin_room": f"signal:{GROUP}", "content": {"text": "Fixture banter, never formal"}})
    await graph.create(EDGE, {
        **_ROW, "id": "about-unit", "kind": "edge", "basis": "computed", "state": "live",
        "type": "about", "src_id": "how-they-talk", "dst_id": unit})
    call, opening = await calls.open()
    said = opening.instructions
    assert "Fixture banter" in said[said.index("<profiles"):said.index("</profiles>")]
    assert said.index("</profiles>") < said.index(LIVE_HEADER) < said.index("<message_to_consider ")
    assert said.index("What you found when you looked") < said.index(LIVE_HEADER)
    await calls.passes.end(call)


async def test_what_both_said_is_kept_in_order_and_leaves_one_stimulus(calls):
    call, _ = await calls.open()
    asked, _ = await call.begin_line("person", "When is")
    call.hear(asked, "When is supper?")
    await call.settle_line(asked, said=None, cut_off=False)
    told, _ = await call.begin_line("nora", "At seven")
    call.hear(told, "At seven, by the quay, and bring")
    assert _states(await portal_lines(calls.world))[1] == ("At seven", "open", "pending")
    await call.settle_line(told, said="At seven, by the quay", cut_off=True)
    unheard, _ = await call.begin_line("nora", "Never")
    await call.settle_line(unheard, said="", cut_off=True, heard=False)
    await calls.passes.end(call)

    lines = await portal_lines(calls.world)
    assert _states(lines)[:2] == [("When is supper?", "settled", "sent"),
                                 ("At seven, by the quay", "cut_off", "sent")]
    assert lines[2]["delivery_status"] == "withheld"
    [stimulus] = await calls.stimuli()
    assert stimulus["kind"] == "leftovers"
    [deed] = await calls.rows(GRAPH_DEED)
    kept = json.dumps(deed, default=str)
    assert all(line["graph_id"] in kept for line in lines[:2])
    assert lines[2]["graph_id"] is None or lines[2]["graph_id"] not in kept


async def test_a_call_that_is_lost_keeps_of_her_line_only_what_was_heard(calls):
    call, _ = await calls.open()
    theirs, _ = await call.begin_line("person", "When is")
    call.hear(theirs, "When is supper?")
    told, _ = await call.begin_line("nora", "At seven")
    call.hear(told, "At seven, by the quay, and bring a coat")
    await call.heard_so_far(told, "At")
    await call.heard_so_far(told, "At seven, by")
    await call.begin_line("nora", "Nobody heard this")
    await calls.passes.end(call, failed="cut_off")
    assert _states(await portal_lines(calls.world)) == [
        ("When is supper?", "cut_off", "sent"), ("At seven, by", "cut_off", "sent"),
        ("Nobody heard this", "cut_off", "withheld")]


async def test_words_that_may_not_be_said_stop_the_line_and_are_not_kept(calls):
    call, _ = await calls.open()
    canary = calls.world.cfg.doctrine.canary
    _, refused = await call.begin_line("nora", f"It is {canary}")
    assert refused is not None
    told, _ = await call.begin_line("nora", "Well,")
    assert call.hear(told, f"Well, {canary}") is not None
    await call.settle_line(told, said=f"Well, {canary}", cut_off=True)
    await calls.passes.end(call)
    assert [row["body"] for row in await portal_lines(calls.world)] == ["Well,"]


async def _died(calls: Calls, call: LiveCall) -> None:
    """The process that ran `call` is gone: nobody ends it and its hold runs out."""
    calls.passes._calls.clear()
    async with calls.world.engine.begin() as conn:
        await conn.execute(sa.update(ROOM_HOLD).where(
            ROOM_HOLD.c.room == call_hold(call.person_id),
        ).values(held_until=sa.func.now() - sa.text("interval '1 second'")))


async def test_a_call_whose_process_died_is_closed_as_cut_off_with_one_deed(calls):
    call, _ = await calls.open()
    heard, _ = await call.begin_line("nora", "I was")
    call.hear(heard, "I was just about to say")
    await call.heard_so_far(heard, "I was just")
    await call.begin_line("nora", "Nobody heard this")
    await calls.recover()
    assert await calls.rows(GRAPH_DEED) == []  # it is still held, so it may still run
    await _died(calls, call)
    await calls.recover()
    await calls.recover()
    assert _states(await portal_lines(calls.world)) == [
        ("I was just", "cut_off", "sent"), ("Nobody heard this", "cut_off", "withheld")]
    assert len(await calls.rows(GRAPH_DEED)) == 1
    assert [row["kind"] for row in await calls.stimuli()] == ["leftovers"]


async def test_a_person_has_one_call_and_the_later_ends_the_earlier(calls):
    first, _ = await calls.open()
    second, _ = await calls.open()
    assert first.ended.is_set() and calls.passes.call(first.pass_id) is None
    assert calls.passes.call(second.pass_id) is second
    await calls.passes.end(second)
    assert len(await calls.rows(GRAPH_DEED)) == 2


@pytest.mark.parametrize(("answer", "reason"), [(False, "denied"), (None, "unavailable")])
async def test_nobody_else_is_let_in_and_doubt_is_not_a_yes(calls, answer, reason):
    calls.may[OTHER] = answer
    with pytest.raises(CallRefused) as refused:
        await calls.open(OTHER)
    assert refused.value.reason == reason
    assert await portal_lines(calls.world, OTHER) == []
