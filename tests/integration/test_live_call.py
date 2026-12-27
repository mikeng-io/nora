"""A live call's pass on real Postgres: what it opens with, its looks, its lines, and the one deed
it leaves however it ends (docs/design/voice/live-call.md). A script stands in for the speech
model. Generated placeholders."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.domain.spoken import call_hold, spoken_state
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.live import CallRefused, LiveCall, LivePasses, Opening
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, GRAPH_STIMULUS, NORA_PASS_OUTPUT
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.schema import ROOM_HOLD
from nora.infra.sql.spoken_lines import SqlSpokenLines
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import wire as memory_wire
from nora.memory.adapters.act_store import recover_pass_stimuli
from nora.obs.metrics import Metrics
from nora.testing.memory_index import FakeQueryEmbedder
from tests.integration.portal_world import (
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    owe,
    portal_lines,
    process,
)

pytestmark = pytest.mark.integration

SUPPER = "Fixture supper at the quayside on Friday at seven"


@dataclass
class Calls:
    world: World
    passes: LivePasses
    metrics: Metrics
    may: dict[str, bool | None] = field(default_factory=dict)

    async def open(self, person: str = PERSON) -> tuple[LiveCall, Opening]:
        return await self.passes.open(person)

    async def rows(self, table: sa.Table, *order: Any) -> list[dict[str, Any]]:
        async with self.world.engine.connect() as conn:
            found = await conn.execute(sa.select(table).where(table.c.unit == UNIT)
                                       .order_by(*order))
            return [dict(row) for row in found.mappings()]

    async def stimuli(self) -> list[dict[str, Any]]:
        return [row for row in await self.rows(GRAPH_STIMULUS) if row["kind"] != "episode"]

    async def recover(self, *, after: timedelta = timedelta(hours=1)) -> None:
        async with self.world.engine.begin() as conn:
            await recover_pass_stimuli(conn, datetime.now(UTC) + after, UNIT)


@pytest.fixture
async def calls(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[Calls]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    world = await build_world(clean_pg_url, tmp_path)
    metrics, access, records = Metrics(), world.access(), world.record_store()
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    reads = (access, lineage)
    tools = memory_wire.graph_read_tools(world.engine, *reads, FakeQueryEmbedder(), None)
    history = SqlTranscriptHistory(world.engine)
    running = process(world, Echo())
    may: dict[str, bool | None] = {PERSON: True}

    async def may_call(person: str) -> bool | None:
        return may.get(person, False)

    yield Calls(world, LivePasses(
        access=access, policy=world.policy,
        assembler=running.runner._engagement._context,
        graph=EngagementGraph(access, memory_wire.message_graph_ids(world.engine, *reads),
                              memory_wire.pass_assembler(
                                  world.engine, *reads, FakeQueryEmbedder(), None)),
        registry=ToolRegistry(display_name="Nora", graph_retrieval=tools,
                              engagement_graph_retrieval=tools, content_checks=False),
        doctrine=world.doctrine, records=records, portal_lines=history,
        lines=SqlSpokenLines(records, world.engine, nora_sender="nora"),
        holds=SqlRoomHolds(world.engine), metrics=metrics, canary=world.cfg.doctrine.canary,
        display_name="Nora", model="fixture-live", context_window=30, may_call=may_call,
    ), metrics, may)
    await running.close()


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
    await call.begin_line("nora", "I was just")
    await calls.recover()
    assert await calls.rows(GRAPH_DEED) == []  # it is still held, so it may still run
    await _died(calls, call)
    await calls.recover()
    await calls.recover()
    assert _states(await portal_lines(calls.world)) == [("I was just", "cut_off", "sent")]
    assert len(await calls.rows(GRAPH_DEED)) == 1
    assert [row["kind"] for row in await calls.stimuli()] == ["leftovers"]


async def test_a_person_has_one_call_and_the_later_ends_the_earlier(calls):
    first, _ = await calls.open()
    second, _ = await calls.open()
    assert first.ended.is_set() and calls.passes.call(first.pass_id) is None
    assert calls.passes.call(second.pass_id) is second
    await calls.passes.end_all()
    assert len(await calls.rows(GRAPH_DEED)) == 2


@pytest.mark.parametrize(("answer", "reason"), [(False, "denied"), (None, "unavailable")])
async def test_nobody_else_is_let_in_and_doubt_is_not_a_yes(calls, answer, reason):
    calls.may[OTHER] = answer
    with pytest.raises(CallRefused) as refused:
        await calls.open(OTHER)
    assert refused.value.reason == reason
    assert await portal_lines(calls.world, OTHER) == []
