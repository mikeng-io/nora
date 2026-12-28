"""`AdapterHealthRecorder` — platform adapter health as Record, one row per
state TRANSITION."""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from nora.app import source_health
from nora.app.source_health import AdapterHealthRecorder, record_messages, record_messages_forever
from nora.domain.ports import AdapterHealth
from nora.domain.source_coverage import CoverageReference, judge
from nora.domain.source_health import OUTCOME_STATES, STATUS_SCOPE
from nora.obs.metrics import Metrics
from nora.testing.source_health import InMemorySourceHealthLog
from tests.fakes import FakeClock


def _recorder(log=None):
    log = log if log is not None else InMemorySourceHealthLog()
    return AdapterHealthRecorder(log=log, metrics=Metrics(), clock=lambda: 1_790_000_000.0), log


@pytest.mark.parametrize("health", [
    AdapterHealth(platform="signal", connected=True),
    AdapterHealth(platform="signal", connected=True, last_event_age_seconds=30_000),
    AdapterHealth(platform="signal", connected=False),
    AdapterHealth(platform="signal", connected=True, degraded=True),
], ids=["up", "stale", "down", "degraded"])
async def test_a_steady_state_is_recorded_once_a_minute_whatever_it_is(health):
    """Silence in the record must mean that nothing was recorded, a fault's included."""
    log, clock = InMemorySourceHealthLog(), FakeClock(1_790_000_000.0)
    rec = AdapterHealthRecorder(log=log, metrics=Metrics(), clock=clock)
    for _ in range(13):  # every 10 s for two minutes
        await rec.sample(health)
        clock.advance(10)
    assert [row.event for row in log.rows] == ["transition", "poll", "poll"]
    assert len(set(log.outcomes("signal"))) == 1


async def test_the_first_sample_and_every_change_are_recorded_and_a_steady_state_is_not():
    rec, log = _recorder()
    up = AdapterHealth(platform="signal", connected=True)
    down = AdapterHealth(platform="signal", connected=False)
    for health in (up, up, up, down, down, up):
        await rec.sample(health)
    assert log.outcomes("signal") == ["up", "down", "up"]
    assert {(r.event, r.scope) for r in log.rows} == {("transition", "")}


async def test_degraded_is_its_own_state_with_its_reason():
    rec, log = _recorder()
    await rec.sample(AdapterHealth(platform="instagram", connected=True,
                                    degraded=True, detail="checkpoint"))
    assert [(r.outcome, r.detail) for r in log.rows] == [("degraded", "checkpoint")]


async def test_a_platform_that_is_not_connected_is_down_whatever_else_it_says():
    """One whose account is not resolved reports both; it neither hears nor sends."""
    rec, log = _recorder()
    await rec.sample(AdapterHealth(platform="whatsapp", connected=False, degraded=True))
    assert log.outcomes("whatsapp") == ["down"]
    assert OUTCOME_STATES["down"] == "unavailable"


async def test_a_health_read_that_raised_is_unknown_not_down():
    """R-27: «could not check» is not «down»."""
    rec, log = _recorder()
    await rec.unknown("discord")
    assert log.outcomes("discord") == ["unknown"]


async def test_platforms_are_tracked_apart():
    rec, log = _recorder()
    await rec.sample(AdapterHealth(platform="signal", connected=True))
    await rec.sample(AdapterHealth(platform="discord", connected=True))
    assert [(r.source, r.outcome) for r in log.rows] == [("signal", "up"), ("discord", "up")]


async def test_a_failed_write_is_retried_on_the_next_sample():
    log = InMemorySourceHealthLog()
    rec, _ = _recorder(log)
    log.fail = True
    await rec.sample(AdapterHealth(platform="signal", connected=False))
    log.fail = False
    await rec.sample(AdapterHealth(platform="signal", connected=False))
    assert log.outcomes("signal") == ["down"]


async def test_a_connected_socket_that_delivers_nothing_is_stale_not_up():
    """The PlatformSilent threshold: connected, but no event for 900 s."""
    rec, log = _recorder()
    await rec.sample(AdapterHealth(platform="signal", connected=True,
                                   last_event_age_seconds=30))
    await rec.sample(AdapterHealth(platform="signal", connected=True,
                                   last_event_age_seconds=901))
    await rec.sample(AdapterHealth(platform="signal", connected=True,
                                   last_event_age_seconds=5))
    assert log.outcomes("signal") == ["up", "stale", "up"]


async def test_a_hung_write_times_out_and_is_retried():
    """A write that never returns must not freeze the sampler (it publishes
    the liveness gauges too): bounded, counted, retried next sample."""
    class _Hung(InMemorySourceHealthLog):
        hang = True

        async def record(self, **kwargs):
            if self.hang:
                await asyncio.Event().wait()
            return await super().record(**kwargs)

    log = _Hung()
    metrics = Metrics()
    rec = AdapterHealthRecorder(log=log, metrics=metrics, timeout_seconds=0.01)
    await asyncio.wait_for(rec.sample(AdapterHealth(platform="signal", connected=True)), 4)
    assert log.rows == []
    assert metrics.get("nora_errors_total", stage="source_health", platform="signal") == 1
    log.hang = False
    await rec.sample(AdapterHealth(platform="signal", connected=True))
    assert log.outcomes("signal") == ["up"]


async def test_a_steady_fault_recorded_again_changes_no_verdict_of_memory():
    """The recorder wrote only a steady `up` again before; coverage says the same with the rest."""
    log, clock = InMemorySourceHealthLog(), FakeClock(1_790_000_000.0)
    rec = AdapterHealthRecorder(log=log, metrics=Metrics(), clock=clock)
    start = int(clock() * 1000)
    states = {
        "up": AdapterHealth("signal", connected=True),
        "stale": AdapterHealth("signal", connected=True, last_event_age_seconds=30_000),
        "degraded": AdapterHealth("signal", connected=True, degraded=True),
        "down": AdapterHealth("signal", connected=False),
    }
    for state in ("up", "stale", "up", "down", "degraded", "up", "unknown", "down", "up"):
        for _ in range(4):
            if state == "unknown":
                await rec.unknown("signal")
            else:
                await rec.sample(states[state])
            clock.advance(60)
    before = [r for r in log.rows if r.event == "transition" or r.outcome == "up"]
    assert len(before) < len(log.rows)
    said = set()
    for rule in ("deadline", "silence"):
        for begin in range(-1, 37):
            for end in range(begin, 38):
                asked = CoverageReference(
                    rule, (("signal", ""),), start + begin * 60_000 + 1, start + end * 60_000 + 2,
                    start + end * 60_000 + 2, 2**62, 900_000)
                verdict = judge(asked, log.rows).state
                assert verdict == judge(asked, before).state, (rule, begin, end)
                said.add(verdict)
    assert said == {"covered", "outage", "unknown"}


async def _never(**_):
    await asyncio.Event().wait()


@pytest.mark.parametrize(("ok", "state"), [(True, "ok"), (False, "unavailable")])
async def test_her_work_on_messages_is_recorded_once_a_minute_for_the_status_read_alone(ok, state):
    log, clock = InMemorySourceHealthLog(), FakeClock(1_790_000_000.0)
    rec = AdapterHealthRecorder(log=log, metrics=Metrics(), clock=clock)

    async def health():
        return {"ok": ok, "streams": [], "detail": "" if ok else "not running"}

    for _ in range(13):  # every 10 s for two minutes
        await record_messages(health, rec)
        clock.advance(10)
    assert [(r.source, r.scope, r.event) for r in log.rows] == [
        ("messages", STATUS_SCOPE, event) for event in ("transition", "poll", "poll")]
    assert {OUTCOME_STATES[r.outcome] for r in log.rows} == {state}


async def test_what_hangs_or_fails_when_asked_is_not_known_to_work_and_is_asked_again(monkeypatch):
    monkeypatch.setattr(source_health, "WRITE_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(source_health, "SAMPLE_SECONDS", 0)
    rec, log = _recorder()
    asked, recorded = 0, asyncio.Event()

    async def health():
        nonlocal asked
        asked += 1
        if asked == 2:
            raise RuntimeError("generated")
        if asked == 4:
            await _never()
        if asked == 6:
            recorded.set()
        return {"ok": True, "streams": [], "detail": ""}

    task = asyncio.ensure_future(record_messages_forever(health, rec))
    # The bound is the asking's own; this one only ends the test where that is missing.
    async with asyncio.timeout(30):
        await recorded.wait()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert log.outcomes("messages") == ["up", "unknown", "up", "unknown", "up"]
    assert "unknown" not in OUTCOME_STATES


async def test_a_reading_of_her_work_that_cannot_be_written_does_not_hold_or_end_the_asking():
    log, metrics = InMemorySourceHealthLog(), Metrics()
    log.record = _never
    rec = AdapterHealthRecorder(log=log, metrics=metrics, timeout_seconds=0.01)

    async def health():
        return {"ok": True, "streams": [], "detail": ""}

    async with asyncio.timeout(30):
        await record_messages(health, rec)
    assert metrics.get("nora_errors_total", stage="source_health", platform="messages") == 1


async def test_a_start_says_nothing_of_her_work_before_it_had_time_to_fail():
    """Else a process that starts and ends again and again would be told of as working."""
    rec, log = _recorder()
    slept, woken, asked = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def sleep(seconds):
        assert seconds == source_health.SAMPLE_SECONDS
        slept.set()
        await woken.wait()
        woken.clear()

    async def health():
        asked.set()
        return {"ok": True, "streams": [], "detail": ""}

    task = asyncio.ensure_future(record_messages_forever(health, rec, sleep=sleep))
    async with asyncio.timeout(30):  # only ends a hang
        await slept.wait()
        assert not asked.is_set() and log.rows == []
        slept.clear()
        woken.set()
        await slept.wait()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert log.outcomes("messages") == ["up"]
