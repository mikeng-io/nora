"""`AdapterHealthRecorder` — platform adapter health as Record, one row per
state TRANSITION."""

from __future__ import annotations

import pytest

from nora.app.source_health import AdapterHealthRecorder
from nora.domain.ports import AdapterHealth
from nora.domain.source_coverage import CoverageReference, judge
from nora.domain.source_health import OUTCOME_STATES
from nora.obs.metrics import Metrics
from nora.testing.stimuli import InMemorySourceHealthLog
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
    import asyncio

    class _Hung(InMemorySourceHealthLog):
        hang = True

        async def record(self, **kwargs):
            if self.hang:
                await asyncio.Event().wait()
            return await super().record(**kwargs)

    log = _Hung()
    metrics = Metrics()
    rec = AdapterHealthRecorder(log=log, metrics=metrics, timeout_seconds=0.01)
    await asyncio.wait_for(rec.sample(AdapterHealth(platform="signal", connected=True)), 1)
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
