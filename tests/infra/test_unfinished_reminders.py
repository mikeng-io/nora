"""A due reminder whose turn cannot run: one that keeps failing, and one whose item is gone."""

from datetime import timedelta

import pytest

from nora.app.graph_observe import graph_observe
from nora.app.proactive_poller import ProactivePoller
from nora.infra.sql.cognitive_graph_schema import NORA_PASS_OUTPUT
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.obs.metrics import Metrics
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import moving_semantic_clock
from nora.subject.window_run import run_window
from nora.testing.room_slots import FakeRoomSlots
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_condition_matcher import _health
from tests.infra.test_condition_triggers import _TEXT, _schedule
from tests.infra.test_item_registration import _registration
from tests.infra.test_proactive_claims import claim_rows, seed_due
from tests.infra.test_proactive_pass import (
    _SEND,
    NOW,
    ScriptedRunner,
    _group_with_roster,
    _rested,
    _unavailable_poll,
    setup,
)
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_run import _config, _driver, _ScriptedWakePass


class _Failing(ScriptedRunner):
    async def invoke(self, **call):
        self.calls.append(call)
        raise RuntimeError("generated model failure")


@pytest.mark.parametrize("fails", ["the model", "the recheck"])
async def test_the_tenth_failed_turn_parks_the_claim_and_counts_it_once(scenario, fails):
    await seed_due(scenario)
    runner = _Failing() if fails == "the model" else ScriptedRunner(*[(_SEND,)] * 10)
    worker, sender, services = setup(scenario, runner)
    for attempt in range(1, 11):
        await (worker.poll() if fails == "the model" else _unavailable_poll(scenario, worker))
        [claim] = await claim_rows(scenario)
        assert (claim["state"], claim["attempts"]) == (
            "parked" if attempt == 10 else "released", attempt)
        await _rested(scenario)
    [claim] = await claim_rows(scenario)
    await worker.poll()

    assert len(runner.calls) == 10 and sender.sent == []
    assert await claim_rows(scenario) == [claim]
    assert services.metrics.get("nora_proactive_stimulus_parked_total") == 1


async def _withdraw(scenario, item):
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=(item,), at=NOW)


async def test_a_withdrawn_witness_settles_once_and_a_later_match_still_fires(scenario):
    await _schedule(scenario, origin_room=f"signal:{ROOM}")
    await _health(scenario.engine, "signal", "up", unit=UNIT)
    await scenario.item("withdrawn", _TEXT, at=AT)
    runner = ScriptedRunner((_SEND,))
    scenario, roster = _group_with_roster(scenario, (PERSON,))
    poller, sender, _ = setup(scenario, runner, roster=roster)
    observe = graph_observe(scenario.engine, lambda: AT, Metrics(), room_slots=FakeRoomSlots({}))
    await observe.tick()
    await _withdraw(scenario, "withdrawn")

    await poller.poll()
    [settled] = await claim_rows(scenario)
    assert (settled["state"], settled["attempts"], runner.calls) == ("closed", 0, [])
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["output_kind"], output["silence_reason"]) == ("silence", "witness_gone")
    await poller.poll()
    assert await claim_rows(scenario) == [settled]

    await scenario.item("later", _TEXT, at=AT)
    await observe.tick()
    await poller.poll()
    assert {row["occurrence"]: row["state"] for row in await claim_rows(scenario)} == {
        "withdrawn": "closed", "later": "closed"}
    assert len(runner.calls) == len(sender.sent) == 1


async def test_an_item_hidden_while_the_room_is_unread_is_tried_again(scenario):
    await _schedule(scenario, origin_room=f"signal:{ROOM}")
    await _health(scenario.engine, "signal", "up", unit=UNIT)
    await scenario.item("witness", _TEXT, at=AT)
    scenario, roster = _group_with_roster(scenario, None)
    runner = ScriptedRunner()
    poller, _, _ = setup(scenario, runner, roster=roster)
    await graph_observe(
        scenario.engine, lambda: AT, Metrics(), room_slots=FakeRoomSlots({})).tick()
    await _withdraw(scenario, "witness")
    await poller.poll()
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"], runner.calls) == ("released", 1, [])


@pytest.mark.parametrize(("minutes", "tries"), [(4, [2, 3, 5]), (10, [2, 3, 5, 9])])
async def test_a_window_moves_on_to_a_failed_reminders_next_try_and_never_ends_well_on_one(
    scenario, minutes, tries,
):
    await seed_due(scenario)
    clock, tried = moving_semantic_clock(AT), []
    store = SqlProactiveClaims(scenario.engine)

    class Nowhere:
        async def resolve(self, due):
            return None

    class Failing:
        async def run(self, claim, target):
            tried.append(clock())
            await store.settle(claim, clock())

    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=_config())
    driver.subject.cfg.heartbeat.enabled = True
    driver.subject.deps.proactive_poller = ProactivePoller(
        store, None, Nowhere(), Failing(), clock, tick_seconds=60, timeout_seconds=30)
    with pytest.raises(EvidenceError, match="failed due reminder"):
        await run_window(
            driver, clock, since=AT, until=AT + timedelta(minutes=minutes + 1),
            advance=lambda at, _r: clock.advance_to(at),
        )
    assert tried == [AT + timedelta(minutes=minute) for minute in tries]
