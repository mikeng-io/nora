"""Several units backfill one clone in turn, and each ends as it would in a clone of its own."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.wake_debrief import WakeDebriefRetry
from nora.app.wake_rooms import WakeRoomSlots
from nora.domain.graph_stimuli import GraphStimulus
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    DEBRIEF_OBLIGATION,
    EDGE,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    INTENTION_VERDICT,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import MAX_SLOT_ATTEMPTS, WakeClaim, WakeClosed, WakeOutcome
from nora.policy import Conversation, Policy
from nora.subject import backfill_state as state
from nora.subject.backfill import EXIT_DONE, Checkpoints, Walk, _rulings, walk, windows
from nora.subject.obtain import moving_semantic_clock
from tests.conftest import _pg_database
from tests.infra.test_graph_debrief import CONTEXT, wiring
from tests.infra.test_retrieval_scope import AT, OTHER, ROOM, UNIT, Scenario
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_run import _config, _driver, _ScriptedWakePass

#: The backfill's state tables live in their own schema, so each case owns its database.
pytestmark = pytest.mark.fresh_database

A, B, B_ROOM = UNIT, "parity-b", "parity-b-room"
B_PARTIAL = "wake:b-partial"
SIZE = timedelta(minutes=20)
UNTIL = {A: AT + timedelta(minutes=40), B: AT + timedelta(minutes=120)}
#: A's inputs, one per window; B's input comes before A's, and B holds a review due later.
INPUTS = {A: {"a-first": AT + timedelta(minutes=5), "a-second": AT + timedelta(minutes=25)},
          B: {"b-input": AT + timedelta(minutes=2)}}
ROOMS = {A: ROOM, B: B_ROOM}
B_REVIEW = AT + timedelta(minutes=30)
#: A's wake opens an intention timed after A's last window and inside B's replay.
A_REVIEW, A_DEADLINE = AT + timedelta(minutes=80), AT + timedelta(minutes=90)


def _two_units(scenario: Scenario) -> Scenario:
    rooms = (*scenario.policy.rooms(), Conversation(
        "signal", frozenset({B_ROOM}), frozenset({OTHER}), primary_id=B_ROOM, unit=B))
    return replace(scenario, policy=Policy(
        rooms, _by_id={("signal", room.primary_id): room for room in rooms}))


def _intention(gid: str, unit: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": gid, "unit": unit, "kind": "intention", "basis": "committed", "state": "open",
        "writer": "fixture", "exposure": "internal", "origin_room": ROOMS[unit],
        "owner": "generated-nora", "owed_to": OTHER, "form": "achieve",
        "done_when_form": "predicate", "done_when": {"kind": "x"}, "asserted_at": AT,
        "delivery_mode": "when_it_comes_up", **fields,
    }


async def _seed(scn: Scenario, unit: str) -> None:
    for gid, at in INPUTS[unit].items():
        await scn.item(gid, unit=unit, room=ROOMS[unit], at=at)
    if unit == B:
        await scn.graph.create(INTENTION, _intention("b-review", B, review_time=B_REVIEW))


class _Writer(_ScriptedWakePass):
    """A scripted model: each input wake writes a claim citing it; A's also opens a timed
    intention. `hold` stops one wake before it writes, as a process killed mid-wake."""

    def __init__(self, scn: Scenario, hold: str | None = None) -> None:
        super().__init__([])
        self._scn, self._hold = scn, hold
        self.in_flight = asyncio.Event()

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        self.claimed.append(claimed)
        unit, pass_id = claimed.group.unit, claimed.pass_id
        for stimulus in claimed.stimuli:
            if stimulus.graph_id == self._hold:
                self.in_flight.set()
                await asyncio.Event().wait()
            if stimulus.kind != "new_item":
                continue
            item, claim = stimulus.graph_id, f"claim:{stimulus.graph_id}"
            await self._scn.claim(claim, unit=unit, origin_room=ROOMS[unit],
                                  asserted_at=_at(item), **{"pass": pass_id})
            await self._scn.graph.create(EDGE, {
                "id": f"edge:cites:{claim}", "unit": unit, "kind": "edge", "basis": "computed",
                "state": "live", "exposure": "internal", "writer": "fixture", "type": "cites",
                "src_id": claim, "dst_id": item, "asserted_at": _at(item), "pass": pass_id,
            })
            if unit == A:
                await self._scn.graph.create(INTENTION, _intention(
                    f"intention:{item}", A, review_time=A_REVIEW, deadline=A_DEADLINE,
                    asserted_at=_at(item), **{"pass": pass_id}))
        return WakeClosed()


def _at(item: str) -> datetime:
    return next(inputs[item] for inputs in INPUTS.values() if item in inputs)


def _mark(scn: Scenario, unit: str) -> Any:
    async def mark(since: datetime, until: datetime) -> Mapping[str, int]:
        marked = 0
        for gid, when in INPUTS[unit].items():
            if since < when <= until:
                await SqlGraphStimuli(scn.engine).append(
                    GraphStimulus(unit, "new_item", gid, when, "messages", room=ROOMS[unit]))
                marked += 1
        return {"messages": marked}
    return mark


async def _walk(scn: Scenario, tmp_path: Path, unit: str, writer: _Writer, *,
                debrief: Any = None, **plan: Any) -> int:
    """One process for one unit: resume from the clone, compose, walk; as `_run` does."""
    await state.ensure_state(scn.engine)
    assert await state.unsettled_units(scn.engine, unit) == []
    boundary, begin = await state.resume_at(scn.engine, unit, AT)
    clock = moving_semantic_clock(begin)
    driver = _driver(scn, clock, writer, config=_config(), unit=unit, debrief=debrief)
    driver.subject.deps.wake_poller.wrap_store(
        lambda store: state.PartialSettle(store, scn.engine))
    return await walk(driver, clock, Walk(AT, windows(boundary, UNTIL[unit], SIZE),
                                          window_timeout=30, **plan),
                      mark=_mark(scn, unit), log=Checkpoints(tmp_path / f"{unit}.jsonl"),
                      stop=lambda: False, usage=lambda: (0, 0, 0))


async def _killed(scn: Scenario, tmp_path: Path, unit: str, hold: str) -> None:
    """Run `unit` until the wake on `hold` is in flight, then die as `kill -9` would."""
    writer = _Writer(scn, hold=hold)
    task = asyncio.create_task(_walk(scn, tmp_path, unit, writer))
    await asyncio.wait_for(writer.in_flight.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    c = GRAPH_STIMULUS_CLAIM.c
    async with scn.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
            c.pass_id == writer.claimed[-1].pass_id).values(
                state="claimed", attempts=0, settled=None))


async def _debrief_a(scn: Scenario) -> tuple[WakeDebriefRetry, Any, Any]:
    """A's debrief past its slot attempts, which only a poller's retry takes."""
    async with scn.engine.begin() as conn:
        await conn.execute(sa.insert(DEBRIEF_OBLIGATION).values(
            unit=A, room=f"signal:{ROOM}", pass_id=CONTEXT.pass_id, occasion="called",
            created=AT, state="pending", attempts=MAX_SLOT_ATTEMPTS))
    w, _ = wiring(scn, [])
    slots = ConversationSlots(maxlen=2, spawn=asyncio.create_task, policy=scn.policy)
    retry = WakeDebriefRetry(w, w.store, WakeRoomSlots(scn.policy, slots), slots)

    async def obligation() -> tuple[str, int]:
        async with scn.engine.connect() as conn:
            row = (await conn.execute(sa.select(
                DEBRIEF_OBLIGATION.c.state, DEBRIEF_OBLIGATION.c.attempts).where(
                    DEBRIEF_OBLIGATION.c.pass_id == CONTEXT.pass_id))).one()
        return row.state, row.attempts
    return retry, w.client, obligation


async def _result(engine: Any, unit: str) -> dict[str, Any]:
    """What a unit's backfill left, without process-specific ids, attempts or wall times."""
    s, c, i, e = GRAPH_STIMULUS.c, GRAPH_STIMULUS_CLAIM.c, INTENTION.c, EDGE.c
    async with engine.connect() as conn:
        async def rows(*stmt: Any) -> list[tuple[Any, ...]]:
            return sorted(tuple(r) for r in await conn.execute(*stmt))
        cursor = await conn.scalar(sa.select(state.CURSOR.c.closed_until).where(
            state.CURSOR.c.unit == unit))
        return {
            "claims": await rows(sa.select(CLAIM.c.id, CLAIM.c.state).where(CLAIM.c.unit == unit)),
            "edges": await rows(sa.select(e.type, e.src_id, e.dst_id, e.state).where(
                e.unit == unit)),
            "intentions": await rows(sa.select(i.id, i.state, i.ending).where(i.unit == unit)),
            "verdicts": await rows(sa.select(INTENTION_VERDICT.c.intention_id).where(
                INTENTION_VERDICT.c.unit == unit)),
            "stimuli": await rows(sa.select(s.kind, s.graph_id, s.occurrence, s.eligible_at)
                                  .where(s.unit == unit)),
            "settled": await rows(sa.select(c.kind, c.graph_id, c.claimant, c.state)
                                  .where(c.unit == unit)),
            "wakes": await conn.scalar(sa.select(sa.func.count(sa.distinct(c.pass_id))).where(
                c.unit == unit, c.claimant == "wake", c.state == "closed")),
            "cursor": cursor,
            "partials": await rows(sa.select(state.PARTIAL.c.pass_id).where(
                state.PARTIAL.c.unit == unit)),
        }


async def _alone(pg_admin: Any, pg_template: str, scn: Scenario, tmp_path: Path,
                 unit: str) -> dict[str, Any]:
    with _pg_database(pg_admin, pg_template) as url:
        engine = create_sql_engine(url)
        try:
            alone = replace(scn, engine=engine)
            await _seed(alone, unit)
            path = tmp_path / f"alone-{unit}"
            path.mkdir()
            assert await _walk(alone, path, unit, _Writer(alone)) == EXIT_DONE
            return await _result(engine, unit)
        finally:
            await engine.dispose()


async def test_units_backfilled_in_turn_match_each_unit_alone(
    scenario, tmp_path, pg_admin, pg_template,
):
    scn = _two_units(scenario)
    for unit in (A, B):
        await _seed(scn, unit)
    writers: list[_Writer] = []

    def writer() -> _Writer:
        writers.append(_Writer(scn))
        return writers[-1]

    # A pauses after its first window; B pauses, dies mid-wake on its due review, resumes.
    assert await _walk(scn, tmp_path, A, writer(), max_windows=1) == EXIT_DONE
    a_paused = await _result(scn.engine, A)
    assert ("intention:a-first", "open", None) in a_paused["intentions"]
    retry, model, debrief_a = await _debrief_a(scn)
    assert await _walk(scn, tmp_path, B, writer(), debrief=retry, max_windows=1) == EXIT_DONE
    await _killed(scn, tmp_path, B, hold="b-review")
    assert await _walk(scn, tmp_path, B, writer(), debrief=retry) == EXIT_DONE
    # B's clock passed A's review and deadline: nothing of A's was published, ended or claimed,
    # and B's polls left A's pending debrief to A without a model call.
    assert await _result(scn.engine, A) == a_paused
    assert (await debrief_a(), model.prompts) == (("pending", MAX_SLOT_ATTEMPTS), [])
    # The same retry, polled for A, does take it.
    await retry.poll(A)
    assert (await debrief_a())[0] == "settled" and len(model.prompts) == 1

    # A dies mid-wake on its second input, resumes, then both run a second time to no effect.
    await _killed(scn, tmp_path, A, hold="a-second")
    assert await _walk(scn, tmp_path, A, writer()) == EXIT_DONE
    shared = {unit: await _result(scn.engine, unit) for unit in (A, B)}
    for unit in (A, B):
        assert await _walk(scn, tmp_path, unit, writer()) == EXIT_DONE
        assert await _result(scn.engine, unit) == shared[unit]

    assert all(c.group.unit == A for w in writers for c in w.claimed
               if any(s.graph_id.startswith("a-") for s in c.stimuli))
    assert all(s.unit == c.group.unit for w in writers for c in w.claimed for s in c.stimuli)
    for unit in (A, B):
        assert shared[unit] == await _alone(pg_admin, pg_template, scn, tmp_path, unit), unit
    assert shared[A]["cursor"] == UNTIL[A] and shared[B]["cursor"] == UNTIL[B]
    assert ("review_time", "b-review") in {row[:2] for row in shared[B]["stimuli"]}
    assert not {row[0] for row in shared[A]["stimuli"]} & {"review_time", "deadline"}


async def test_each_partial_ruling_goes_to_the_unit_whose_partial_it_is(scenario):
    await state.ensure_state(scenario.engine)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(state.PARTIAL).values(
            unit=B, pass_id=B_PARTIAL, stimuli=[], cause="killed", recorded_at=AT))
    args = SimpleNamespace(unit=[A, B], accept_partial=[B_PARTIAL], rerun_partial=[])
    assert await _rulings(scenario.engine, args) == {A: ((), ()), B: ((B_PARTIAL,), ())}
    with pytest.raises(SystemExit):
        await _rulings(scenario.engine, SimpleNamespace(
            unit=[A, B], accept_partial=[], rerun_partial=["wake:unknown"]))
