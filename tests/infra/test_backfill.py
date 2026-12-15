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
    Walk,
    resume,
    walk,
    windows,
)
from nora.subject.obtain import moving_semantic_clock
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_window_run import _config, _driver, _ScriptedWakePass

#: Three inputs: two in the first 20-minute window, one in the second.
ITEMS = {"first": AT + timedelta(minutes=1), "second": AT + timedelta(minutes=10),
         "third": AT + timedelta(minutes=25)}
GRID = windows(AT, AT + timedelta(minutes=40), timedelta(minutes=20))
#: The final wake set an uninterrupted run reaches: one closed wake per input.
FINAL = [("first", "closed"), ("second", "closed"), ("third", "closed")]


async def _seed(scenario: Any) -> None:
    for graph_id, at in ITEMS.items():
        await scenario.item(graph_id, at=at)


def _mark(scenario: Any) -> Any:
    async def mark(since: datetime, until: datetime) -> Mapping[str, int]:
        count = 0
        for graph_id, at in ITEMS.items():
            if since < at <= until:
                await SqlGraphStimuli(scenario.engine).append(
                    GraphStimulus(UNIT, "new_item", graph_id, at, "messages", room=ROOM))
                count += 1
        return {"messages": count}
    return mark


async def _final(engine: Any) -> list[tuple[str, str]]:
    c = GRAPH_STIMULUS_CLAIM.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(c.graph_id, c.state).where(
            c.unit == UNIT, c.claimant == "wake").order_by(c.graph_id))
        return sorted((r.graph_id, r.state) for r in rows)


async def _walk(scenario: Any, tmp_path: Path, wake_pass: Any, **plan: Any) -> tuple[int, Any]:
    start, begin = await resume(scenario.engine, UNIT, GRID)
    clock = moving_semantic_clock(begin)
    driver = _driver(scenario, clock, wake_pass, config=_config())
    log = Checkpoints(tmp_path / f"{UNIT}.jsonl")
    code = await walk(driver, clock, Walk(GRID, start, window_timeout=30, **plan),
                      mark=_mark(scenario), log=log, stop=lambda: False,
                      usage=lambda: (0, 0, 0))
    return code, driver


def _events(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (tmp_path / f"{UNIT}.jsonl").read_text().splitlines()]


async def test_two_windows_run_through_the_wake_poller_and_checkpoint(scenario, tmp_path):
    await _seed(scenario)
    wake_pass = _ScriptedWakePass([])
    code, _ = await _walk(scenario, tmp_path, wake_pass)

    assert code == EXIT_DONE
    assert await _final(scenario.engine) == FINAL
    closed = [e for e in _events(tmp_path) if e["event"] == "closed"]
    assert [(e["marked"]["messages"], e["wakes"]) for e in closed] == [(2, 2), (1, 1)]
    assert _events(tmp_path)[-1]["event"] == "done"


async def test_second_start_continues_after_the_last_closed_window(scenario, tmp_path):
    await _seed(scenario)
    first = _ScriptedWakePass([])
    assert (await _walk(scenario, tmp_path, first, max_windows=1))[0] == EXIT_DONE
    assert _events(tmp_path)[-1]["event"] == "paused"

    second = _ScriptedWakePass([])
    assert (await _walk(scenario, tmp_path, second))[0] == EXIT_DONE

    # The marked window is re-entered and finds nothing left; only the next one wakes.
    closed = [e for e in _events(tmp_path) if e["event"] == "closed"]
    assert [e["wakes"] for e in closed] == [2, 0, 1]
    assert [c.stimuli[0].graph_id for c in second.claimed] == ["third"]
    assert await _final(scenario.engine) == FINAL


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
    assert [e["event"] for e in _events(tmp_path)].count("retry") == 1
    assert await _final(scenario.engine) == FINAL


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


class _KilledOnSecond(_ScriptedWakePass):
    """The second wake never returns, as a process killed mid-wake never settles it."""

    def __init__(self, writes: Any = None) -> None:
        super().__init__([])
        self.in_flight = asyncio.Event()
        self._writes = writes

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        self.claimed.append(claimed)
        if len(self.claimed) == 2:
            if self._writes is not None:
                await self._writes(claimed.pass_id)
            self.in_flight.set()
            await asyncio.Event().wait()
        return WakeClosed()


async def _kill_mid_window(scenario: Any, tmp_path: Path, wake_pass: _KilledOnSecond) -> str:
    task = asyncio.create_task(_walk(scenario, tmp_path, wake_pass))
    await asyncio.wait_for(wake_pass.in_flight.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Cancellation lets the poller settle the wake; a dead process never does. Put the
    # claim back as `kill -9` leaves it: still claimed by a pass nobody runs.
    pass_id = wake_pass.claimed[1].pass_id
    c = GRAPH_STIMULUS_CLAIM.c
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(c.pass_id == pass_id)
                           .values(state="claimed", attempts=0, settled=None))
    return pass_id


async def test_kill_mid_wake_resumes_to_the_uninterrupted_wake_set(scenario, tmp_path):
    await _seed(scenario)
    killed = await _kill_mid_window(scenario, tmp_path, _KilledOnSecond())

    resumed = _ScriptedWakePass([])
    code, _ = await _walk(scenario, tmp_path, resumed)

    assert code == EXIT_DONE
    assert await _final(scenario.engine) == FINAL
    # The killed wake wrote nothing, so it runs again under a new pass; nothing else repeats.
    assert [c.stimuli[0].graph_id for c in resumed.claimed] == ["second", "third"]
    assert killed not in {c.pass_id for c in resumed.claimed}
    assert _events(tmp_path)[-2]["event"] == "closed"


async def test_kill_after_a_wake_wrote_closes_it_instead_of_running_it_twice(scenario, tmp_path):
    await _seed(scenario)

    async def wrote(pass_id: str) -> None:
        await scenario.claim(f"claim-{pass_id}", **{"pass": pass_id})

    await _kill_mid_window(scenario, tmp_path, _KilledOnSecond(wrote))
    resumed = _ScriptedWakePass([])
    assert (await _walk(scenario, tmp_path, resumed))[0] == EXIT_DONE

    assert await _final(scenario.engine) == FINAL
    assert [c.stimuli[0].graph_id for c in resumed.claimed] == ["third"]
    start = next(e for e in reversed(_events(tmp_path)) if e["event"] == "start")
    assert start["recovered"] == {"closed": 1, "released": 0, "unparked": 0}
