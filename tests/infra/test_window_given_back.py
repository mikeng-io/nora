"""What a wake gives back is told, and fails a window only when it was lost."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    WakeClosed,
    WakeFailed,
    WakeOutcome,
    act_pass,
    record_pass_handoff_note,
    settle_pass,
)
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.obtain import moving_semantic_clock
from nora.subject.window_run import run_window
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_run import _config, _driver, _ScriptedWakePass
from tests.integration.subject.eval_runner_support import evidence_run


async def _deed_and_message(scenario: Any) -> None:
    """A deed of Nora's that a wake must answer, and two messages beside it."""
    _, store = wiring(scenario, clock=lambda: AT)
    context = replace(CONTEXT, pass_id="wake-with-a-note", room=f"signal:{ROOM}")  # noqa: S106
    with act_pass(ActAuthority(UNIT, room=context.room, pass_context=context), ActEnvelope(store)):
        await record_pass_handoff_note("Generated note.")
        await settle_pass()
    at = AT + timedelta(seconds=30)
    for name in ("beside-it", "another"):
        await scenario.item(name, at=at)
        await SqlGraphStimuli(scenario.engine).append(
            GraphStimulus(UNIT, "new_item", name, at, "messages", room=ROOM),
        )


async def _one_wake(scenario: Any, outcome: WakeOutcome, **options: Any) -> Any:
    clock = moving_semantic_clock(AT)
    driver = _driver(scenario, clock, _ScriptedWakePass([outcome]), config=_config(
        quiet_seconds=60, cooldown_seconds=3000))
    return await run_window(
        driver, clock, since=AT, until=AT + timedelta(minutes=10),
        advance=lambda at, _r: clock.advance_to(at), **options,
    )


@pytest.mark.parametrize("state", ["released", "parked"])
async def test_a_deed_a_finished_wake_left_unanswered_is_told_and_fails_no_window(
    scenario, tmp_path, state,
):
    await _deed_and_message(scenario)
    if state == "parked":  # Two wakes before this one left it unanswered too.
        c = GRAPH_STIMULUS_CLAIM.c
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).from_select(
                [c.unit, c.kind, c.graph_id, c.occurrence, c.claimant, c.pass_id, c.state,
                 c.claimed, c.settled, c.attempts],
                sa.select(*(GRAPH_STIMULUS.c[k] for k in ("unit", "kind", "graph_id",
                                                          "occurrence")),
                          sa.literal("wake"), sa.literal("wake:earlier"), sa.literal("released"),
                          sa.literal(AT - timedelta(days=1)), sa.literal(AT - timedelta(days=1)),
                          sa.literal(2)).where(GRAPH_STIMULUS.c.kind == "leftovers"),
            ))
    with evidence_run(tmp_path) as evidence:
        run = await _one_wake(scenario, WakeClosed(), keep_unanswered=True)
        events = read_events(evidence.path)
    [wake] = run.wakes
    assert (wake.state, wake.item_count) == ("closed", 3)
    [deed] = run.given_back
    assert (deed.key[0], deed.state, deed.pass_id) == ("leftovers", state, wake.pass_id)
    [told] = [row for row in events if row["kind"] == "window.given_back"]
    assert (told["trigger"], told["state"], told["pass_id"]) == ("leftovers", state, wake.pass_id)


@pytest.mark.parametrize("lost", ["not asked for", "wake failed", "not shown", "of an older wake"])
async def test_a_window_that_lost_a_trigger_fails_and_still_names_its_wake(
    scenario, tmp_path, lost,
):
    await _deed_and_message(scenario)
    outcome: WakeOutcome = WakeClosed()
    if lost == "wake failed":
        outcome = WakeFailed("error")
    elif lost == "not shown":
        outcome = WakeClosed(left_out=(GraphStimulus(
            UNIT, "new_item", "beside-it", AT + timedelta(seconds=30), "messages", room=ROOM),))
    elif lost == "of an older wake":
        await scenario.item("older", at=AT)
        await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
            UNIT, "aggregate_crossing", "older", AT + timedelta(minutes=9), "presence_stays"))
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                unit=UNIT, kind="aggregate_crossing", graph_id="older", occurrence="",
                claimant="wake", pass_id="wake:earlier", state="released",  # noqa: S106
                claimed=AT - timedelta(days=1), settled=AT - timedelta(days=1), attempts=1))
    with evidence_run(tmp_path) as evidence:
        with pytest.raises(EvidenceError, match="stranded released wake claim"):
            await _one_wake(scenario, outcome, keep_unanswered=lost != "not asked for")
        events = read_events(evidence.path)
    assert len([row for row in events if row["kind"] == "window.wake"]) == 1
