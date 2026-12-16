"""The backfill walks windows through the real wake poller and resumes from the clone itself."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import ActAuthority, WakeClaim, WakeClosed, WakeFailed, WakeOutcome, act_pass
from nora.subject import backfill_state as state
from nora.subject.backfill import (
    EXIT_DONE,
    EXIT_PARTIAL,
    EXIT_RESUMABLE,
    SUBJECT_OVERRIDES,
    Checkpoints,
    Walk,
    finalize,
    first_message,
    run_start,
    walk,
    windows,
)
from nora.subject.obtain import moving_semantic_clock
from tests.infra.test_cognitive_graph_admission import PASS
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_graph_commit import _CONTEXT, _WITNESS, _open, _opened, _tool, _witness
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_run import (
    _config,
    _create_intention,
    _driver,
    _ScriptedWakePass,
)

#: The backfill's state tables live in their own schema, so each case owns its database.
pytestmark = pytest.mark.fresh_database

#: Three inputs: two in the first 20-minute window, one in the second.
ITEMS = {"first": AT + timedelta(minutes=1), "second": AT + timedelta(minutes=10),
         "third": AT + timedelta(minutes=25)}
SIZE = timedelta(minutes=20)
UNTIL = AT + timedelta(minutes=40)
AFFILIATE_PASS, ORPHANED_FIRE, KILLED_PASS = (
    "wake:affiliate", "proactive:orphaned", "wake:killed")
#: The final wake set an uninterrupted run reaches: one closed wake per input.
FINAL = [("first", "closed"), ("second", "closed"), ("third", "closed")]


async def _seed(scenario: Any, items: Mapping[str, datetime] = ITEMS) -> None:
    for graph_id, at in items.items():
        await scenario.item(graph_id, at=at)


def _mark(scenario: Any, items: Mapping[str, Any] = ITEMS) -> Any:
    async def mark(since: datetime, until: datetime) -> Mapping[str, int]:
        count = 0
        for graph_id, at in items.items():
            at, kind = at if isinstance(at, tuple) else (at, "new_item")
            if since < at <= until:
                await SqlGraphStimuli(scenario.engine).append(
                    GraphStimulus(UNIT, kind, graph_id, at, "messages", room=ROOM))
                count += 1
        return {"messages": count}
    return mark


async def _final(engine: Any, unit: str = UNIT) -> list[tuple[str, str]]:
    c = GRAPH_STIMULUS_CLAIM.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(c.graph_id, c.state).where(
            c.unit == unit, c.claimant == "wake").order_by(c.graph_id))
        return sorted((r.graph_id, r.state) for r in rows)


async def _walk(
    scenario: Any, tmp_path: Path, wake_pass: Any, *, until: datetime = UNTIL,
    items: Mapping[str, Any] = ITEMS, stop: Any = lambda: False, **plan: Any,
) -> int:
    """One process: resume from the clone, compose the driver, walk; as `_run` does."""
    await state.ensure_state(scenario.engine)
    boundary, begin = await state.resume_at(scenario.engine, UNIT, AT)
    clock = moving_semantic_clock(begin)
    driver = _driver(scenario, clock, wake_pass, config=_config())
    driver.subject.deps.wake_poller.wrap_store(
        lambda store: state.PartialSettle(store, scenario.engine))
    return await walk(driver, clock,
                      Walk(AT, windows(boundary, until, SIZE), window_timeout=30, **plan),
                      mark=_mark(scenario, items), log=Checkpoints(tmp_path / f"{UNIT}.jsonl"),
                      stop=stop, usage=lambda: (0, 0, 0))


def _events(tmp_path: Path, event: str | None = None) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in (tmp_path / f"{UNIT}.jsonl").read_text().splitlines()]
    return [row for row in rows if event is None or row["event"] == event]


async def test_two_windows_run_through_the_wake_poller_and_checkpoint(scenario, tmp_path):
    await _seed(scenario)
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([])) == EXIT_DONE

    assert await _final(scenario.engine) == FINAL
    assert [(e["marked"]["messages"], e["wakes"]) for e in _events(tmp_path, "closed")] == [
        (2, 2), (1, 1)]
    assert _events(tmp_path)[-1] == {**_events(tmp_path)[-1], "event": "done", "partial": []}


async def test_second_start_continues_from_the_exact_closed_boundary(scenario, tmp_path):
    await _seed(scenario)
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([]), max_windows=1) == EXIT_DONE
    second = _ScriptedWakePass([])
    assert await _walk(scenario, tmp_path, second) == EXIT_DONE

    assert [e["since"] for e in _events(tmp_path, "closed")] == [
        AT.isoformat(), (AT + SIZE).isoformat()]
    assert [c.stimuli[0].graph_id for c in second.claimed] == ["third"]
    assert await _final(scenario.engine) == FINAL


async def test_extending_until_off_the_grid_skips_no_input(scenario, tmp_path):
    items = {"first": AT + timedelta(minutes=1), "late": AT + timedelta(minutes=35)}
    await _seed(scenario, items)
    short = AT + timedelta(minutes=30)
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([]), until=short,
                       items=items) == EXIT_DONE
    longer = _ScriptedWakePass([])
    assert await _walk(scenario, tmp_path, longer, until=UNTIL, items=items) == EXIT_DONE

    assert _events(tmp_path, "closed")[-1]["since"] == short.isoformat()
    assert [c.stimuli[0].graph_id for c in longer.claimed] == ["late"]
    assert await _final(scenario.engine) == [("first", "closed"), ("late", "closed")]


async def test_a_strong_cue_just_before_a_boundary_wakes_in_the_next_window(scenario, tmp_path):
    items = {"cue": (AT + SIZE - timedelta(seconds=140), "strong_cue"),
             "third": ITEMS["third"]}
    await _seed(scenario, {"cue": items["cue"][0], "third": ITEMS["third"]})
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([]), items=items) == EXIT_DONE
    assert await _final(scenario.engine) == [("cue", "closed"), ("third", "closed")]


async def test_windows_without_inputs_still_advance_one_slice_at_a_time(scenario, tmp_path):
    items = {"only": AT + timedelta(minutes=1)}
    until = AT + timedelta(minutes=60)
    await _seed(scenario, items)
    for _ in range(3):
        assert await _walk(scenario, tmp_path, _ScriptedWakePass([]), until=until,
                           items=items, max_windows=1) == EXIT_DONE
    assert [e["until"] for e in _events(tmp_path, "closed")] == [
        (AT + SIZE * n).isoformat() for n in (1, 2, 3)]
    await _walk(scenario, tmp_path, _ScriptedWakePass([]), until=until, items=items)
    assert _events(tmp_path)[-1]["event"] == "done"


async def test_parked_wake_stops_resumably_and_records_why(scenario, tmp_path):
    await _seed(scenario)
    failing = _ScriptedWakePass([WakeFailed("error")] * 3)
    assert await _walk(scenario, tmp_path, failing, retries=0) == EXIT_RESUMABLE
    stop = _events(tmp_path)[-1]
    assert (stop["event"], stop["reason"]) == ("stopped", "window wake claim parked")


async def test_parked_wake_retries_after_backoff_then_continues(scenario, tmp_path):
    await _seed(scenario)
    flaky = _ScriptedWakePass([WakeFailed("error")] * 3)
    assert await _walk(scenario, tmp_path, flaky, retries=1, backoff_seconds=0) == EXIT_DONE
    assert len(_events(tmp_path, "retry")) == 1
    assert await _final(scenario.engine) == FINAL


async def test_a_retry_due_after_the_last_tick_carries_into_the_next_window(scenario, tmp_path):
    items = {"late": AT + SIZE - timedelta(seconds=61), "third": ITEMS["third"]}
    await _seed(scenario, items)
    once = _ScriptedWakePass([WakeFailed("error")])
    assert await _walk(scenario, tmp_path, once, items=items) == EXIT_DONE

    first, _second = _events(tmp_path, "closed")
    assert first["carried"] == "window ended with stranded released wake claim"
    assert [c.stimuli[0].graph_id for c in once.claimed][:2] == ["late", "late"]
    assert await _final(scenario.engine) == [("late", "closed"), ("third", "closed")]


async def test_a_retry_owed_by_the_final_window_stops_resumably_without_closing_it(
    scenario, tmp_path,
):
    items = {"late": UNTIL - timedelta(seconds=61)}
    await _seed(scenario, items)
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([WakeFailed("error")]),
                       items=items) == EXIT_RESUMABLE
    assert _events(tmp_path)[-1]["final"] is True
    boundary, _ = await state.resume_at(scenario.engine, UNIT, AT)
    assert boundary == UNTIL - SIZE


async def test_proactive_fire_never_runs(scenario, tmp_path):
    assert SUBJECT_OVERRIDES == {"heartbeat.enabled": False}
    await _seed(scenario)

    class _Spy:
        polls = 0

        async def poll(self) -> None:
            self.polls += 1

    clock = moving_semantic_clock(AT)
    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=_config())
    driver.subject.deps.proactive_poller = spy = _Spy()
    await state.ensure_state(scenario.engine)
    await walk(driver, clock, Walk(AT, windows(AT, UNTIL, SIZE), window_timeout=30),
               mark=_mark(scenario), log=Checkpoints(tmp_path / "log.jsonl"),
               stop=lambda: False, usage=lambda: (0, 0, 0))
    assert spy.polls == 0


async def test_an_orphaned_proactive_claim_never_holds_up_a_window(scenario, tmp_path):
    await _seed(scenario)
    await _create_intention(scenario, "reminder", AT)
    due = ITEMS["first"]
    await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
        UNIT, "intention_due", "reminder", due, "clock", ROOM, occurrence=due.isoformat()))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=UNIT, kind="intention_due", graph_id="reminder", occurrence=due.isoformat(),
            claimant="proactive", state="claimed", claimed=due, pass_id=ORPHANED_FIRE))

    assert await _walk(scenario, tmp_path, _ScriptedWakePass([])) == EXIT_DONE
    assert await _final(scenario.engine) == FINAL


async def test_another_units_stimulus_is_never_claimed(scenario, tmp_path):
    await _seed(scenario)
    await scenario.item("elsewhere", unit="affiliate", at=ITEMS["first"])
    await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
        "affiliate", "new_item", "elsewhere", ITEMS["first"], "messages"))
    await _walk(scenario, tmp_path, _ScriptedWakePass([]))

    assert await _final(scenario.engine) == FINAL
    assert await _final(scenario.engine, "affiliate") == []


async def test_another_unit_blocks_a_switch_only_while_it_is_unsettled(scenario):
    await state.ensure_state(scenario.engine)
    await state.close_window(scenario.engine, "affiliate", AT, AT + SIZE)
    assert await state.unsettled_units(scenario.engine, UNIT) == []
    await scenario.item("elsewhere", unit="affiliate", at=ITEMS["first"])
    await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
        "affiliate", "new_item", "elsewhere", ITEMS["first"], "messages"))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit="affiliate", kind="new_item", graph_id="elsewhere", occurrence="",
            claimant="wake", state="claimed", claimed=AT, pass_id=AFFILIATE_PASS))
    assert await state.unsettled_units(scenario.engine, UNIT) == ["affiliate"]
    # Settled again, then waiting on a partial ruling: still not a unit to switch away from.
    assert await state.recover(scenario.engine, "affiliate", AT) == state.Recovered(0, 1, 0)
    assert await state.unsettled_units(scenario.engine, UNIT) == []
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(state.PARTIAL).values(
            unit="affiliate", pass_id=AFFILIATE_PASS, stimuli=[], cause="killed", recorded_at=AT))
    assert await state.unsettled_units(scenario.engine, UNIT) == ["affiliate"]


async def test_a_units_poll_never_recovers_another_units_claim(scenario, tmp_path):
    await scenario.item("elsewhere", unit="affiliate", at=ITEMS["first"])
    await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
        "affiliate", "new_item", "elsewhere", ITEMS["first"], "messages"))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit="affiliate", kind="new_item", graph_id="elsewhere", occurrence="",
            claimant="wake", state="claimed", claimed=AT, pass_id=AFFILIATE_PASS))
    clock = moving_semantic_clock(AT + timedelta(days=1))
    poller = _driver(scenario, clock, _ScriptedWakePass([]), config=_config()
                     ).subject.deps.wake_poller
    await poller.poll(UNIT)
    assert await _final(scenario.engine, "affiliate") == [("elsewhere", "claimed")]


async def test_a_running_pass_is_never_recovered_when_the_clock_jumps(scenario):
    await _seed(scenario, {"first": ITEMS["first"]})
    await _mark(scenario, {"first": ITEMS["first"]})(AT, AT + SIZE)
    release, started = asyncio.Event(), asyncio.Event()

    class _Slow(_ScriptedWakePass):
        async def run(self, claimed: WakeClaim) -> WakeOutcome:
            self.claimed.append(claimed)
            started.set()
            await release.wait()
            return WakeClosed()

    clock = moving_semantic_clock(AT + timedelta(minutes=5))
    slow = _Slow([])
    poller = _driver(scenario, clock, slow, config=_config()).subject.deps.wake_poller
    await poller.poll(UNIT)
    await asyncio.wait_for(started.wait(), 10)
    clock.advance(timedelta(days=1))
    await poller.poll(UNIT)  # recovery runs with a semantic now far past the session bound
    assert await _final(scenario.engine) == [("first", "claimed")]
    release.set()
    await poller.drain()
    assert len(slow.claimed) == 1
    assert await _final(scenario.engine) == [("first", "closed")]


class _KilledOnSecond(_ScriptedWakePass):
    """The second wake commits one proposal, then never returns: a process killed between two."""

    def __init__(self, scenario: Any) -> None:
        super().__init__([])
        self.in_flight = asyncio.Event()
        self._scenario = scenario

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        self.claimed.append(claimed)
        if len(self.claimed) == 2:
            await self._scenario.claim(f"claim-{claimed.pass_id}", **{"pass": claimed.pass_id})
            self.in_flight.set()
            await asyncio.Event().wait()
        return WakeClosed()


async def _kill_between_two_proposals(scenario: Any, tmp_path: Path) -> str:
    killed = _KilledOnSecond(scenario)
    task = asyncio.create_task(_walk(scenario, tmp_path, killed))
    await asyncio.wait_for(killed.in_flight.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Cancellation lets the poller settle the wake; a dead process never does. Put the
    # claim back as `kill -9` leaves it: still claimed by a pass nobody runs.
    pass_id = killed.claimed[1].pass_id
    c = GRAPH_STIMULUS_CLAIM.c
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(c.pass_id == pass_id).values(
            state="claimed", attempts=0, settled=None))
        await conn.execute(sa.delete(state.PARTIAL).where(state.PARTIAL.c.pass_id == pass_id))
    return pass_id


async def test_a_kill_between_two_proposals_stops_until_the_operator_rules(scenario, tmp_path):
    await _seed(scenario)
    pass_id = await _kill_between_two_proposals(scenario, tmp_path)

    blocked = _ScriptedWakePass([])
    assert await _walk(scenario, tmp_path, blocked) == EXIT_PARTIAL
    assert blocked.claimed == []
    stop = _events(tmp_path)[-1]
    assert stop["event"] == "partial"
    assert [(p["pass_id"], p["cause"], [s["graph_id"] for s in p["stimuli"]])
            for p in stop["partial"]] == [(pass_id, "killed", ["second"])]
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([])) == EXIT_PARTIAL

    accepted = _ScriptedWakePass([])
    assert await _walk(scenario, tmp_path, accepted, accept=(pass_id,)) == EXIT_DONE
    assert [c.stimuli[0].graph_id for c in accepted.claimed] == ["third"]
    assert await _final(scenario.engine) == FINAL
    assert _events(tmp_path)[-1]["partial"] == [
        {"pass_id": pass_id, "cause": "killed", "resolution": "accepted"}]


async def test_a_rerun_ruling_runs_the_partial_wakes_stimuli_again(scenario, tmp_path):
    await _seed(scenario)
    pass_id = await _kill_between_two_proposals(scenario, tmp_path)
    assert await _walk(scenario, tmp_path, _ScriptedWakePass([])) == EXIT_PARTIAL

    rerun = _ScriptedWakePass([])
    assert await _walk(scenario, tmp_path, rerun, rerun=(pass_id,)) == EXIT_DONE
    assert [c.stimuli[0].graph_id for c in rerun.claimed] == ["second", "third"]
    assert await _final(scenario.engine) == FINAL


class _TimesOutAfterAWrite(_ScriptedWakePass):
    def __init__(self, scenario: Any) -> None:
        super().__init__([])
        self._scenario = scenario

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        self.claimed.append(claimed)
        if len(self.claimed) == 1:
            await self._scenario.claim(f"claim-{claimed.pass_id}", **{"pass": claimed.pass_id})
            return WakeFailed("timeout")
        return WakeClosed()


async def test_a_failed_pass_that_wrote_stops_the_run_and_is_recorded(scenario, tmp_path):
    await _seed(scenario)
    wake_pass = _TimesOutAfterAWrite(scenario)
    assert await _walk(scenario, tmp_path, wake_pass) == EXIT_PARTIAL
    assert len(wake_pass.claimed) == 1
    stop = _events(tmp_path)[-1]
    assert [(p["pass_id"], p["cause"]) for p in stop["partial"]] == [
        (wake_pass.claimed[0].pass_id, "timeout")]
    assert ("first", "parked") in await _final(scenario.engine)


@contextmanager
def _as_pass(pass_id: str, *shown: str) -> Iterator[None]:
    context = replace(_CONTEXT, pass_id=pass_id)
    with act_pass(ActAuthority(PASS.unit, pass_context=context), shown=frozenset(shown)):
        yield


@pytest.mark.parametrize("op", ["close", "revise"])
async def test_a_wake_killed_after_an_intention_commit_is_a_partial(engine, op):
    tool = _tool(engine)
    base = await _opened(tool)
    await _witness(engine)
    # The claim a `kill -9` leaves: claimed by a pass nobody runs, never settled.
    await SqlGraphStimuli(engine).append(
        GraphStimulus(PASS.unit, "new_item", _WITNESS, AT, "messages"))
    async with engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=PASS.unit, kind="new_item", graph_id=_WITNESS, occurrence="",
            claimant="wake", state="claimed", claimed=AT, pass_id=KILLED_PASS))
    write = ({"op": "close", "base": base, "witness": _WITNESS} if op == "close"
             else _open(op="revise", base=base))
    with _as_pass(KILLED_PASS, base, _WITNESS, "item-1"):
        assert (await tool([write]))["status"] == "ok"

    await state.ensure_state(engine)
    assert await state.recover(engine, PASS.unit, AT + timedelta(days=1)) == state.Recovered(
        partial=1, released=0, unparked=0)
    assert [(p["pass_id"], p["cause"]) for p in await state.unresolved(engine, PASS.unit)] == [
        (KILLED_PASS, "killed")]


async def test_a_signal_stop_after_a_written_timeout_exits_partial(scenario, tmp_path):
    await _seed(scenario)
    wake_pass = _TimesOutAfterAWrite(scenario)
    assert await _walk(scenario, tmp_path, wake_pass,
                       stop=lambda: bool(wake_pass.claimed)) == EXIT_PARTIAL
    stop = _events(tmp_path)[-1]
    assert (stop["event"], stop["reason"]) == ("partial", "signal")
    assert [p["cause"] for p in stop["partial"]] == ["timeout"]


async def test_finalize_refuses_while_a_partial_wake_waits_on_a_ruling(scenario, tmp_path):
    await _seed(scenario)
    assert await _walk(scenario, tmp_path, _TimesOutAfterAWrite(scenario)) == EXIT_PARTIAL
    cut = AT + timedelta(days=1)
    assert await finalize(scenario.engine, UNIT, cut) == EXIT_PARTIAL
    (partial,) = await state.unresolved(scenario.engine, UNIT)
    await state.resolve(scenario.engine, UNIT, accept=(partial["pass_id"],), rerun=(), now=cut)
    assert await finalize(scenario.engine, UNIT, cut) == EXIT_DONE


async def test_finalize_settles_past_reminders_as_history_and_keeps_future_ones(scenario):
    cut = AT + timedelta(days=45)
    await _create_intention(scenario, "reminder", AT)
    stimuli = SqlGraphStimuli(scenario.engine)
    past, orphaned, future = AT + timedelta(days=1), AT + timedelta(days=2), cut + timedelta(1)
    for at in (past, orphaned, future):
        await stimuli.append(GraphStimulus(
            UNIT, "intention_due", "reminder", at, "clock", ROOM, occurrence=at.isoformat()))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=UNIT, kind="intention_due", graph_id="reminder",
            occurrence=orphaned.isoformat(), claimant="proactive", state="claimed",
            claimed=orphaned, pass_id=ORPHANED_FIRE))

    assert await state.finalize(scenario.engine, UNIT, cut) == {
        "closed_as_history": 2, "kept_future": 1}
    c = GRAPH_STIMULUS_CLAIM.c
    async with scenario.engine.connect() as conn:
        rows = (await conn.execute(sa.select(c.occurrence, c.state).where(
            c.claimant == "proactive").order_by(c.occurrence))).all()
    assert [r.state for r in rows] == ["closed", "closed"]
    assert await state.finalize(scenario.engine, UNIT, cut) == {
        "closed_as_history": 0, "kept_future": 1}


def test_finalize_publishes_through_the_exact_cut_never_rounding_down():
    cut = AT + timedelta(seconds=30)
    boundary = state.publish_boundary(cut)
    assert cut <= boundary < cut + timedelta(minutes=1)
    assert state.publish_boundary(AT) == AT


async def test_the_default_start_is_the_units_first_message_not_an_older_social_item(scenario):
    await scenario.social("older-social", PERSON)
    assert await first_message(scenario.engine, UNIT) is None
    for days in (5, 3):
        await scenario.item(f"message-{days}", at=AT + timedelta(days=days))
    assert await first_message(scenario.engine, UNIT) == AT + timedelta(days=3)


async def test_a_first_message_at_utc_midnight_falls_inside_the_first_default_window(scenario):
    midnight = AT.replace(hour=0) + timedelta(days=3)
    await scenario.item("message-at-midnight", at=midnight)
    await state.ensure_state(scenario.engine)
    (since, until), *_ = windows(await run_start(scenario.engine, UNIT, None),
                                 midnight + timedelta(days=1), timedelta(days=1))
    assert since < midnight <= until


async def test_a_resume_without_since_continues_from_the_start_the_clone_was_paused_at(scenario):
    await scenario.item("message-later", at=AT + timedelta(days=3))
    await state.ensure_state(scenario.engine)
    await state.close_window(scenario.engine, UNIT, AT, UNTIL)
    since = await run_start(scenario.engine, UNIT, None)
    assert since == AT
    assert await state.resume_at(scenario.engine, UNIT, since) == (UNTIL, UNTIL)


async def test_a_unit_holding_a_debrief_from_after_its_start_refuses_to_replay(scenario):
    from nora.infra.sql.cognitive_graph_schema import DEBRIEF_OBLIGATION
    from tests.infra.test_debrief_obligation import KEY, pending

    later = AT + timedelta(days=45)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(DEBRIEF_OBLIGATION).values(
            unit=UNIT, room=KEY, occasion="called", created=later, state="settled",
            settled=later, attempts=1, pass_id="settled-later"))  # noqa: S106
    await pending(scenario, "before-start", at=AT - timedelta(days=1))
    await state.require_no_future_debriefs(scenario.engine, UNIT, AT)
    await pending(scenario, "unsettled-later", at=later)
    with pytest.raises(SystemExit, match="1 unsettled debrief obligation"):
        await state.require_no_future_debriefs(scenario.engine, UNIT, AT)
