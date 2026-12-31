"""A due reminder whose turn cannot run: one that keeps failing, one its room may
not be shown now, and one whose item is gone."""

import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.app.graph_observe import graph_observe
from nora.app.proactive_poller import ProactivePoller
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_DEED,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import RECHECK_UNAVAILABLE, record_pass_expression, record_pass_tool
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.obs.metrics import Metrics
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import moving_semantic_clock
from nora.subject.window_run import left_undone, run_window
from nora.testing.room_slots import FakeRoomSlots
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_condition_matcher import _health
from tests.infra.test_condition_triggers import _PERSON_TRIGGER, _TEXT, _schedule
from tests.infra.test_item_registration import _registration
from tests.infra.test_proactive_claims import DUE, claim_rows, seed_due
from tests.infra.test_proactive_pass import (
    _SEND,
    NOW,
    ScriptedRunner,
    UncertainSender,
    _group_with_roster,
    _rested,
    _unavailable_poll,
    setup,
)
from tests.infra.test_retrieval_scope import AT, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention, refuse_count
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


async def _due_and_hidden(scenario, hides):
    """A due reminder that only OTHER may be shown, by its own basis or by what made it due."""
    lineage = Lineage.of({ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json()
    if hides == "the reminder":
        await seed_due(scenario, lineage=lineage)
        return
    await scenario.item("witness", lineage=lineage)
    await intention(scenario, "waiting", origin_room=f"signal:{ROOM}",
                    delivery_mode="choose_moment", trigger=_PERSON_TRIGGER)
    async with scenario.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            UNIT, "intention_due", "waiting", DUE, "condition_matcher", occurrence="witness"))


@pytest.mark.parametrize("members", [(OTHER, PERSON), None], ids=["stranger", "unread room"])
@pytest.mark.parametrize("hides", ["the reminder", "its witness"])
async def test_a_reminder_held_back_is_never_parked_and_is_said_once_the_room_may_hear_it(
    scenario, hides, members,
):
    class FailsFirst(ScriptedRunner):
        async def invoke(self, **call):
            if not self.calls:
                self.calls.append(call)
                raise RuntimeError("generated model failure")
            return await super().invoke(**call)

    scenario, roster = _group_with_roster(scenario, (OTHER,), listed=frozenset({OTHER}))
    alone = roster.groups[ROOM]
    await _due_and_hidden(scenario, hides)
    now, runner = NOW, FailsFirst((_SEND,))
    poller, sender, services = setup(scenario, runner, roster=roster, now=lambda: now)
    await poller.look(UNIT)
    if members is None:
        del roster.groups[ROOM]
    else:
        roster.groups[ROOM] = tuple(frozenset({member}) for member in members)
    now += timedelta(minutes=1)
    for _ in range(12):
        await poller.look(UNIT)
        [claim] = await claim_rows(scenario)
        # The one failure before is neither forgotten nor added to, and the rest stays short.
        assert (claim["state"], claim["attempts"]) == ("released", 1)
        assert await poller.left(UNIT) == now + timedelta(minutes=5)
        now += timedelta(minutes=5)
    assert len(runner.calls) == 1 and sender.sent == []

    roster.groups[ROOM] = alone
    for _ in range(2):
        await poller.look(UNIT)
        now += timedelta(days=1)
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("closed", 1)
    assert len(runner.calls) == 2 and sender.texts == ["Generated reminder"]
    assert services.metrics.get("nora_proactive_stimulus_parked_total") == 0


async def _nine_failures(scenario):
    runner = _Failing()
    poller, _, _ = setup(scenario, runner)
    for _ in range(9):
        await poller.look(UNIT)
        await _rested(scenario)


async def _cut_off(scenario, runner, **settings):
    """Look once in a process that is stopped while its turn runs."""
    poller, sender, _ = setup(scenario, runner, **settings)
    look = asyncio.ensure_future(poller.look(UNIT))
    await runner.began.wait()
    look.cancel()
    with pytest.raises(asyncio.CancelledError):
        await look
    return poller, sender


class _Stopped(ScriptedRunner):
    """A turn that has looked something up and done its script, and has not ended."""

    def __init__(self, *scripts):
        super().__init__(*scripts)
        self.began = asyncio.Event()

    async def invoke(self, **call):
        await record_pass_tool({"name": "web_search", "toolUseId": "work", "input": {}}, "ok", {})
        await super().invoke(**call)
        self.began.set()
        await asyncio.Event().wait()


@pytest.mark.parametrize("ends", ["a clean stop", "a crash"])
async def test_a_turn_cut_off_at_the_ninth_failure_counts_none_and_is_said_after_the_restart(
    scenario, ends,
):
    await seed_due(scenario)
    await _nine_failures(scenario)
    store = SqlProactiveClaims(scenario.engine)
    if ends == "a clean stop":
        runner = _Stopped(())
        _, silent = await _cut_off(scenario, runner)
        assert silent.sent == []
        # What the turn did before the stop is still on record, under the pass that did it.
        async with scenario.engine.connect() as conn:
            deeds = (await conn.scalars(sa.select(GRAPH_DEED.c.pass_id))).all()
        assert runner.calls[0]["ctx"].tag_id in deeds
    else:
        [due] = await store.due_intentions(NOW)
        assert await store.claim(due, NOW) is not None
        await store.recover(NOW + timedelta(minutes=1), timedelta(seconds=30))
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("released", 9)

    poller, sender, services = setup(scenario, ScriptedRunner((_SEND,)))
    await poller.look(UNIT)
    await poller.look(UNIT)
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("closed", 9)
    assert sender.texts == ["Generated reminder"]
    assert services.metrics.get("nora_proactive_stimulus_parked_total") == 0


@pytest.mark.parametrize("sender", [SinkSender, UncertainSender], ids=["sent", "outcome unknown"])
async def test_a_turn_cut_off_after_it_spoke_is_never_said_again(scenario, sender):
    await seed_due(scenario)
    runner = _Stopped((_SEND,))
    poller, spoken = await _cut_off(scenario, runner, sender=sender())
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"], len(spoken.sent)) == ("closed", 0, 1)
    assert claim["pass_id"] == runner.calls[0]["ctx"].tag_id
    assert await poller.left(UNIT) is None


async def test_a_reminder_that_could_not_be_read_has_failed_and_is_not_held_back(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner()
    poller, _, _ = setup(scenario, runner)
    with refuse_count(scenario.engine, "(entity.pointer_kind, entity.pointer_ref) IN"):
        await poller.poll()
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"], runner.calls) == ("released", 1, [])
    assert await poller.left(UNIT) == NOW + timedelta(minutes=1)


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
    with pytest.raises(EvidenceError, match="unsettled due reminder"):
        await run_window(
            driver, clock, since=AT, until=AT + timedelta(minutes=minutes + 1),
            advance=lambda at, _r: clock.advance_to(at),
        )
    assert tried == [AT + timedelta(minutes=minute) for minute in tries]


class _TimesOut(ScriptedRunner):
    """The first turn runs into its time limit, `after` it has done something."""

    def __init__(self, *turns, after=None):
        super().__init__(*turns)
        self.after = after

    async def invoke(self, **call):
        if self.calls:
            return await super().invoke(**call)
        self.calls.append(call)
        if self.after is not None:
            await self.after()
        raise TimeoutError


async def _owed(scenario, *, minutes):
    """The proactive work that a part which ends so long after `NOW` has left undone."""
    until = NOW + timedelta(minutes=minutes)
    driver = _driver(scenario, lambda: until, _ScriptedWakePass([]), config=_config())
    driver.subject.cfg.heartbeat.enabled = True
    undone = await left_undone(driver, lambda: until, since=AT, until=until)
    return [one for one in undone if one.startswith("proactive")]


@pytest.mark.parametrize("then", ["ended", "done"])
async def test_a_part_owes_nothing_for_a_timed_out_turn_whose_plan_was_ended_or_done(
    scenario, then,
):
    """Ended: the turn moved its plan to a later time before its limit, so a new plan stands in
    the old one's place and the old occurrence is never tried again."""
    async def moved():
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(INTENTION).values(state="superseded"))

    await seed_due(scenario)
    now, runner = NOW, _TimesOut((_SEND,), after=moved if then == "ended" else None)
    poller, sender, _ = setup(scenario, runner, now=lambda: now)
    for minutes in (0, 1):
        now = NOW + timedelta(minutes=minutes)
        await poller.poll()

    [claim] = await claim_rows(scenario)
    assert (claim["state"], len(runner.calls), len(sender.sent)) == (
        ("released", 1, 0) if then == "ended" else ("closed", 2, 1))
    assert await _owed(scenario, minutes=60) == []


async def test_a_part_names_the_plan_that_is_due_and_unsaid_at_its_end(scenario):
    await seed_due(scenario)
    due = f"proactive due: scheduled, since {DUE.isoformat()}"
    assert await _owed(scenario, minutes=0) == [due]

    poller, _, _ = setup(scenario, _TimesOut())
    await poller.poll()

    again = NOW + timedelta(minutes=1)
    assert await _owed(scenario, minutes=1) == [f"{due}, to be tried again {again.isoformat()}"]
    assert await _owed(scenario, minutes=0.5) == []  # the next part has its next try


@pytest.mark.parametrize("state", ["claimed", "parked"])
async def test_a_part_names_the_plan_whose_turn_never_ended_or_was_given_up(scenario, state):
    await seed_due(scenario)
    poller, _, _ = setup(scenario, _TimesOut())
    await poller.poll()
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).values(
            state=state, **({"settled": None} if state == "claimed" else {})))

    assert await _owed(scenario, minutes=60) == [
        f"proactive {state}: scheduled, taken up {NOW.isoformat()}"]


@pytest.mark.parametrize("words", ["No need to say it.", RECHECK_UNAVAILABLE])
@pytest.mark.parametrize("sends", [False, True])
async def test_loose_words_of_a_due_plan_are_why_it_was_silent_and_never_something_said(
    scenario, words, sends,
):
    """Not even words that are the name of a reason of code's give the plan back."""
    class EndsInProse(ScriptedRunner):
        async def invoke(self, **call):
            ended = await super().invoke(**call)
            await record_pass_expression([{"role": "assistant", "content": [{"text": words}]}])
            return ended

    await seed_due(scenario)
    worker, sender, _ = setup(scenario, EndsInProse((_SEND,) if sends else ()))
    await worker.poll()
    outputs = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    kept = {row["output_kind"]: row["silence_reason"] for row in outputs}
    assert "expression" not in kept and len(sender.sent) == sends
    assert kept.get("silence") == (None if sends else f"“{words}”")
    assert [row["state"] for row in await claim_rows(scenario)] == ["closed"]
