"""The backfill walks windows through the real wake poller and resumes from the clone itself."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import WakeClaim, WakeClosed, WakeFailed, WakeOutcome
from nora.subject.backfill import (
    EXIT_DONE,
    EXIT_RESUMABLE,
    SUBJECT_OVERRIDES,
    Checkpoints,
    PartialSettle,
    Walk,
    finalize,
    resume,
    walk,
    windows,
)
from nora.subject.obtain import moving_semantic_clock
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_run import (
    _config,
    _create_intention,
    _driver,
    _ScriptedWakePass,
)

#: The cursor table lives in its own schema, so each case owns a dedicated database.
pytestmark = pytest.mark.fresh_database

#: Three inputs: two in the first 20-minute window, one in the second.
ITEMS = {"first": AT + timedelta(minutes=1), "second": AT + timedelta(minutes=10),
         "third": AT + timedelta(minutes=25)}
GRID = windows(AT, AT + timedelta(minutes=40), timedelta(minutes=20))
#: The final wake set an uninterrupted run reaches: one closed wake per input.
FINAL = [("first", "closed"), ("second", "closed"), ("third", "closed")]


async def _seed(scenario: Any, items: Mapping[str, datetime] = ITEMS) -> None:
    for graph_id, at in items.items():
        await scenario.item(graph_id, at=at)


def _mark(scenario: Any, items: Mapping[str, datetime] = ITEMS) -> Any:
    async def mark(since: datetime, until: datetime) -> Mapping[str, int]:
        count = 0
        for graph_id, at in items.items():
            if since < at <= until:
                await SqlGraphStimuli(scenario.engine).append(
                    GraphStimulus(UNIT, "new_item", graph_id, at, "messages", room=ROOM))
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
    scenario: Any, tmp_path: Path, wake_pass: Any, *, grid: Any = GRID,
    items: Mapping[str, datetime] = ITEMS, **plan: Any,
) -> tuple[int, Any]:
    """One process: resume from the clone, compose the driver, walk; as `_run` does."""
    start, begin = await resume(scenario.engine, UNIT, grid)
    clock = moving_semantic_clock(begin)
    driver = _driver(scenario, clock, wake_pass, config=_config())
    settle = driver.subject.deps.wake_poller.wrap_store(
        lambda store: PartialSettle(store, scenario.engine))
    log = Checkpoints(tmp_path / f"{UNIT}.jsonl")
    code = await walk(driver, clock, Walk(grid, start, window_timeout=30, **plan),
                      mark=_mark(scenario, items), log=log, stop=lambda: False,
                      usage=lambda: (0, 0, 0), partial=settle.partial)
    return code, driver


def _events(tmp_path: Path, event: str | None = None) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in (tmp_path / f"{UNIT}.jsonl").read_text().splitlines()]
    return [row for row in rows if event is None or row["event"] == event]


async def test_two_windows_run_through_the_wake_poller_and_checkpoint(scenario, tmp_path):
    await _seed(scenario)
    code, _ = await _walk(scenario, tmp_path, _ScriptedWakePass([]))

    assert code == EXIT_DONE
    assert await _final(scenario.engine) == FINAL
    assert [(e["marked"]["messages"], e["wakes"]) for e in _events(tmp_path, "closed")] == [
        (2, 2), (1, 1)]
    assert _events(tmp_path)[-1]["event"] == "done"


async def test_second_start_continues_after_the_last_closed_window(scenario, tmp_path):
    await _seed(scenario)
    assert (await _walk(scenario, tmp_path, _ScriptedWakePass([]), max_windows=1))[0] == 0
    assert _events(tmp_path)[-1]["event"] == "paused"

    second = _ScriptedWakePass([])
    assert (await _walk(scenario, tmp_path, second))[0] == EXIT_DONE

    # The cursor in the clone names window 0 closed: the second start begins at window 1.
    assert [e["since"] for e in _events(tmp_path, "closed")] == [
        GRID[0][0].isoformat(), GRID[1][0].isoformat()]
    assert [c.stimuli[0].graph_id for c in second.claimed] == ["third"]
    assert await _final(scenario.engine) == FINAL


async def test_windows_without_inputs_still_advance_one_slice_at_a_time(scenario, tmp_path):
    grid = windows(AT, AT + timedelta(minutes=60), timedelta(minutes=20))
    items = {"only": AT + timedelta(minutes=1)}
    await _seed(scenario, items)
    for _ in range(3):
        code, _ = await _walk(scenario, tmp_path, _ScriptedWakePass([]), grid=grid,
                              items=items, max_windows=1)
        assert code == EXIT_DONE
    assert [e["until"] for e in _events(tmp_path, "closed")] == [
        hi.isoformat() for _lo, hi in grid]
    await _walk(scenario, tmp_path, _ScriptedWakePass([]), grid=grid, items=items)
    assert _events(tmp_path)[-1]["event"] == "done"
    assert len(_events(tmp_path, "closed")) == 3


async def test_parked_wake_stops_resumably_and_records_why(scenario, tmp_path):
    await _seed(scenario)
    failing = _ScriptedWakePass([WakeFailed("error")] * 3)
    code, _ = await _walk(scenario, tmp_path, failing, retries=0)

    assert code == EXIT_RESUMABLE
    stop = _events(tmp_path)[-1]
    assert (stop["event"], stop["reason"]) == ("stopped", "window wake claim parked")
    assert stop["since"] == GRID[0][0].isoformat()


async def test_parked_wake_retries_after_backoff_then_continues(scenario, tmp_path):
    await _seed(scenario)
    flaky = _ScriptedWakePass([WakeFailed("error")] * 3)
    code, _ = await _walk(scenario, tmp_path, flaky, retries=1, backoff_seconds=0)

    assert code == EXIT_DONE
    assert len(_events(tmp_path, "retry")) == 1
    assert await _final(scenario.engine) == FINAL


async def test_a_retry_due_after_the_last_tick_carries_into_the_next_window(scenario, tmp_path):
    items = {"late": GRID[0][1] - timedelta(seconds=61), "third": ITEMS["third"]}
    await _seed(scenario, items)
    once = _ScriptedWakePass([WakeFailed("error")])
    code, _ = await _walk(scenario, tmp_path, once, items=items)

    assert code == EXIT_DONE
    first, second = _events(tmp_path, "closed")
    assert first["carried"] == "window ended with stranded released wake claim"
    assert second["carried"] is None
    assert [c.stimuli[0].graph_id for c in once.claimed][:2] == ["late", "late"]
    assert await _final(scenario.engine) == [("late", "closed"), ("third", "closed")]


async def test_proactive_fire_never_runs(scenario, tmp_path):
    assert SUBJECT_OVERRIDES == {"participation.enabled": False, "heartbeat.enabled": False}
    await _seed(scenario)

    class _Spy:
        polls = 0

        async def poll(self) -> None:
            self.polls += 1

    start, begin = await resume(scenario.engine, UNIT, GRID)
    clock = moving_semantic_clock(begin)
    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=_config())
    driver.subject.deps.proactive_poller = spy = _Spy()
    await walk(driver, clock, Walk(GRID, start, window_timeout=30), mark=_mark(scenario),
               log=Checkpoints(tmp_path / "log.jsonl"), stop=lambda: False,
               usage=lambda: (0, 0, 0))
    assert spy.polls == 0


async def test_another_units_stimulus_is_never_claimed(scenario, tmp_path):
    await _seed(scenario)
    await scenario.item("elsewhere", unit="affiliate", at=ITEMS["first"])
    await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
        "affiliate", "new_item", "elsewhere", ITEMS["first"], "messages"))
    await _walk(scenario, tmp_path, _ScriptedWakePass([]))

    assert await _final(scenario.engine) == FINAL
    assert await _final(scenario.engine, "affiliate") == []


async def test_a_running_pass_is_never_recovered_when_the_clock_jumps(scenario, tmp_path):
    await _seed(scenario, {"first": ITEMS["first"]})
    await _mark(scenario, {"first": ITEMS["first"]})(AT, GRID[0][1])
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


async def test_kill_between_two_proposals_closes_the_wake_instead_of_running_it_twice(
    scenario, tmp_path,
):
    await _seed(scenario)
    killed = _KilledOnSecond(scenario)
    task = asyncio.create_task(_walk(scenario, tmp_path, killed))
    await asyncio.wait_for(killed.in_flight.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Cancellation lets the poller settle the wake; a dead process never does. Put the
    # claim back as `kill -9` leaves it: still claimed by a pass nobody runs.
    c = GRAPH_STIMULUS_CLAIM.c
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
            c.pass_id == killed.claimed[1].pass_id).values(
            state="claimed", attempts=0, settled=None))

    resumed = _ScriptedWakePass([])
    assert (await _walk(scenario, tmp_path, resumed))[0] == EXIT_DONE

    assert await _final(scenario.engine) == FINAL
    assert [c.stimuli[0].graph_id for c in resumed.claimed] == ["third"]
    start = _events(tmp_path, "start")[-1]
    assert start["recovered"] == {"closed": 1, "released": 0, "unparked": 0}


async def test_a_failed_pass_that_wrote_is_closed_not_run_again(scenario, tmp_path):
    await _seed(scenario)

    class _TimesOutAfterAWrite(_ScriptedWakePass):
        async def run(self, claimed: WakeClaim) -> WakeOutcome:
            self.claimed.append(claimed)
            if len(self.claimed) == 1:
                await scenario.claim(f"claim-{claimed.pass_id}", **{"pass": claimed.pass_id})
                return WakeFailed("timeout")
            return WakeClosed()

    wake_pass = _TimesOutAfterAWrite([])
    assert (await _walk(scenario, tmp_path, wake_pass))[0] == EXIT_DONE

    assert await _final(scenario.engine) == FINAL
    assert [c.stimuli[0].graph_id for c in wake_pass.claimed] == ["first", "second", "third"]
    assert _events(tmp_path, "closed")[0]["partial"] == [wake_pass.claimed[0].pass_id]


async def test_finalize_settles_past_reminders_as_history_and_keeps_future_ones(scenario):
    cut = AT + timedelta(days=45)
    await _create_intention(scenario, "reminder", AT)
    stimuli = SqlGraphStimuli(scenario.engine)
    for at in (AT + timedelta(days=1), AT + timedelta(days=2), cut + timedelta(days=1)):
        await stimuli.append(GraphStimulus(
            UNIT, "intention_due", "reminder", at, "clock", ROOM, occurrence=at.isoformat()))

    assert await finalize(scenario.engine, cut) == {"closed_as_history": 2, "kept_future": 1}
    c = GRAPH_STIMULUS_CLAIM.c
    async with scenario.engine.connect() as conn:
        rows = (await conn.execute(sa.select(c.occurrence, c.state).where(
            c.claimant == "proactive").order_by(c.occurrence))).all()
    assert [r.state for r in rows] == ["closed", "closed"]
    assert await finalize(scenario.engine, cut) == {"closed_as_history": 0, "kept_future": 1}
