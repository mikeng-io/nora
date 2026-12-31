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
from nora.domain.lineage import ROW, Lineage, message
from nora.domain.spoken import call_hold, camera_on, spoken_state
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


def _ago(**time: int) -> int:
    return int((datetime.now(UTC) - timedelta(**time)).timestamp() * 1000)


async def test_a_call_opens_with_what_is_remembered_since_yesterday(calls):
    await owe(calls.world, "Fixture errand of last week", at_ms=_ago(days=5))
    await owe(calls.world, SUPPER, at_ms=_ago(hours=3))
    call, opening = await calls.open()
    said = opening.instructions
    assert "</connected_records>" in said
    lately = said[said.index("<connected_records"):said.index("</connected_records>")]
    assert SUPPER in lately and "last week" not in lately
    await calls.passes.end(call)
    # It is the pass's own context and no look, so the deed tells of none.
    assert "graph_search" not in json.dumps(await calls.rows(NORA_PASS_OUTPUT), default=str)


async def test_a_call_takes_its_tone_from_how_people_talk_in_the_rooms_of_its_person(calls):
    """Learned in one room and held about it and its unit; nothing from a room they are not in."""
    graph, unit = SqlCognitiveGraph(calls.world.engine), pointer_id(UNIT, "unit", UNIT)
    row = {"unit": UNIT, "exposure": "external", "writer": "fixture",
           "asserted_at": datetime.now(UTC) - timedelta(days=1)}
    await graph.create(ENTITY, {
        **row, "id": unit, "kind": "entity", "basis": "computed", "state": "admitted",
        "name": UNIT, "pointer_kind": "unit", "pointer_ref": UNIT})
    for key, room, text in (("theirs", GROUP, "Fixture banter in short lines"),
                            ("elsewhere", "fixture-elsewhere", "Fixture manner of others")):
        await graph.create(CLAIM, {
            **row, "id": key, "kind": "claim", "basis": "inferred", "state": "live",
            "part": "trait", "reasoning": "deduced", "confidence": "high",
            "content": {"text": text},
            "lineage": Lineage.of({ROW: (message(f"signal:{room}"),)}).to_json()})
        await graph.create(EDGE, {
            **row, "id": f"about-{key}", "kind": "edge", "basis": "computed", "state": "live",
            "type": "about", "src_id": key, "dst_id": unit})
    call, opening = await calls.open()
    said = opening.instructions
    assert "Fixture banter" in said[said.index("<profiles"):said.index("</profiles>")]
    assert "Fixture manner of others" not in said and LIVE_HEADER in said
    # Said last, after all that it refers to.
    assert said.rindex("connected_records") < said.index(LIVE_HEADER)
    assert said.index(LIVE_HEADER) < said.index("<message_to_consider ")
    await calls.passes.end(call)


async def test_what_both_said_is_kept_in_order_and_leaves_one_stimulus(calls):
    call, _ = await calls.open()
    asked, _ = call.begin_line("person", "When is")
    call.hear(asked, "When is supper?")
    call.settle_line(asked, said=None, cut_off=False)
    told, _ = call.begin_line("nora", "At seven")
    call.hear(told, "At seven, by the quay, and bring")
    await call.recorded()
    assert _states(await portal_lines(calls.world))[1] == ("At seven", "open", "pending")
    call.settle_line(told, said="At seven, by the quay", cut_off=True)
    unheard, _ = call.begin_line("nora", "Never")
    call.settle_line(unheard, said="", cut_off=True, heard=False)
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


async def test_a_calls_lines_say_later_what_was_known_of_the_camera_wherever_they_are_read(calls):
    call, _ = await calls.open()
    for by, text, camera in (("person", "Fixture hello lanternword", False),
                             ("nora", "Fixture sight lanternword", True),
                             ("person", "Fixture reply lanternword", None)):
        # The camera comes on, where it does, once the line has begun.
        line, _ = call.begin_line(by, "Fixture", camera=False if camera else camera)
        call.hear(line, text, camera=camera)
        call.settle_line(line, said=None, cut_off=False)
    await calls.passes.end(call)
    said = ("[live call, camera off] {}Fixture hello lanternword",
            "[live call, camera on] {}Fixture sight lanternword",
            "[live call] {}Fixture reply lanternword")
    assert ["camera" in json.loads(row["raw_json"])["spoken"]
            for row in await portal_lines(calls.world)] == [True, True, False]
    [deed] = await calls.rows(GRAPH_DEED)
    assert deed["text"].startswith("Live call, camera on at some time: ")

    later, opening = await calls.open()
    context = opening.instructions
    transcript = context[context.index("<transcript"):context.index("</transcript>")]
    assert all(line.format("") in transcript for line in said)
    remembered = context[
        context.index("<connected_records"):context.index("</connected_records>")]
    assert all(line.format("“") in remembered for line in said)
    searched = await later.look("look-1", "graph_search", {"query": "lanternword"})
    assert all(line.format("“") in searched.said for line in said), searched.said
    exact = await later.look("look-2", "transcript_search", {"words": "lanternword"})
    assert all(line.format("") in exact.said for line in said), exact.said
    await calls.passes.end(later)


async def test_a_call_that_is_lost_keeps_of_her_line_only_what_was_heard(calls):
    call, _ = await calls.open()
    theirs, _ = call.begin_line("person", "When is")
    call.hear(theirs, "When is supper?")
    told, _ = call.begin_line("nora", "At seven")
    call.hear(told, "At seven, by the quay, and bring a coat")
    call.heard_so_far(told, "At")
    call.heard_so_far(told, "At seven, by")
    call.begin_line("nora", "Nobody heard this")
    await calls.passes.end(call, failed="cut_off")
    assert _states(await portal_lines(calls.world)) == [
        ("When is supper?", "cut_off", "sent"), ("At seven, by", "cut_off", "sent"),
        ("Nobody heard this", "cut_off", "withheld")]


async def test_words_that_may_not_be_said_stop_the_line_and_are_not_kept(calls):
    call, _ = await calls.open()
    canary = calls.world.cfg.doctrine.canary
    _, refused = call.begin_line("nora", f"It is {canary}")
    assert refused is not None
    told, _ = call.begin_line("nora", "Well,")
    assert call.hear(told, f"Well, {canary}") is not None
    call.settle_line(told, said=f"Well, {canary}", cut_off=True)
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
    heard, _ = call.begin_line("nora", "I was", camera=True)
    call.hear(heard, "I was just about to say")
    call.heard_so_far(heard, "I was just")
    unheard, _ = call.begin_line("nora", "Nobody heard this", camera=False)
    call.hear(unheard, "Nobody heard this, with the camera on by now", camera=True)
    await call.recorded()
    await calls.recover()
    assert await calls.rows(GRAPH_DEED) == []  # it is still held, so it may still run
    await _died(calls, call)
    await calls.recover()
    await calls.recover()
    assert _states(await portal_lines(calls.world)) == [
        ("I was just", "cut_off", "sent"), ("Nobody heard this", "cut_off", "withheld")]
    # It was off when the second began and nothing later was kept: that is not known to be off.
    assert [camera_on(row["raw_json"]) for row in await portal_lines(calls.world)] == [True, None]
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
