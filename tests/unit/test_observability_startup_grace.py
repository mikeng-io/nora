"""Startup grace bounds on poller tick-age gauges and seeded unavailable counters."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import get_args

import pytest

from nora.app.graph_observe import GraphObserve
from nora.app.proactive_poller import ProactivePoller
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.memory import WakeClosed
from nora.memory.app.admission import _PROPOSAL_KINDS
from nora.memory.domain.pass_declarations import PassName
from nora.obs.metric_specs import _ADMISSION_KINDS, _PASS_NAMES, _SEEDED_UNAVAILABLE_SERIES
from nora.obs.metrics import Metrics

_NOW = datetime(2026, 12, 18, 8, 0, tzinfo=timezone(timedelta(hours=8)))


def _gauge_value(metrics: Metrics, name: str) -> float:
    for family in metrics._registry.collect():
        if family.name == name:
            return float(family.samples[0].value)
    raise AssertionError(f"gauge {name!r} not found")


class _ClosedWakeRunner:
    async def run(self, _claim):
        return WakeClosed()


class _NoopExec:
    async def run_once(self, *, unit=None):
        return None


@pytest.mark.asyncio
async def test_pollers_surface_first_tick_stall_after_startup_grace():
    now = [100.0]
    p_started, p_release = asyncio.Event(), asyncio.Event()
    w_started, w_release = asyncio.Event(), asyncio.Event()

    class _BlockedClaims:
        async def recover(self, _now, _bound):
            p_started.set()
            await p_release.wait()

        async def due_intentions(self, _now):
            return ()

    class _BlockedWakeStore:
        async def recover(self, *_a, **_k):
            w_started.set()
            await w_release.wait()

        async def groups(self, _now, _policy):
            return (), 0

    metrics = Metrics()
    observe = GraphObserve(
        clock=_NoopExec(), matcher=_NoopExec(), verifier=_NoopExec(), watches=None,
        metrics=metrics, mono=lambda: now[0],
    )
    proactive = ProactivePoller(
        _BlockedClaims(), None, None, None, lambda: _NOW,  # type: ignore[arg-type]
        tick_seconds=30.0, timeout_seconds=30.0, metrics=metrics, mono=lambda: now[0],
    )
    wake = WakePoller(
        _BlockedWakeStore(), _ClosedWakeRunner(),  # type: ignore[arg-type]
        metrics, lambda: _NOW, config=CognitionConfig(tick_seconds=30), mono=lambda: now[0],
    )
    # Disabled loops (run() never started) report 0.0 regardless of clock.
    now[0] = 9999.0
    assert observe._tick_age() == 0.0
    assert proactive._poll_age() == 0.0
    assert wake._poll_age() == 0.0

    now[0] = 100.0
    p_task = asyncio.create_task(proactive.run())
    w_task = asyncio.create_task(wake.run())
    await p_started.wait()
    await w_started.wait()

    # Within default 120s startup grace: 0.0 (no startup false page).
    now[0] = 220.0
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 0.0
    assert _gauge_value(metrics, "nora_wake_last_poll_age_seconds") == 0.0

    # Past grace with first tick still hung: elapsed - grace rises above 300s threshold.
    now[0] = 550.0
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 330.0
    assert _gauge_value(metrics, "nora_wake_last_poll_age_seconds") == 330.0

    # Completing the first poll immediately resets age to 0.0.
    p_release.set()
    w_release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 0.0
    assert _gauge_value(metrics, "nora_wake_last_poll_age_seconds") == 0.0

    for t in (p_task, w_task):
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t


def test_bounded_unavailable_counters_are_seeded_at_zero_and_match_domain_enums():
    assert set(_PASS_NAMES) == set(get_args(PassName))
    assert set(_ADMISSION_KINDS) == set(_PROPOSAL_KINDS.values())
    assert len(_SEEDED_UNAVAILABLE_SERIES) == 20

    metrics = Metrics()
    rendered = metrics.render()
    for name, labels in _SEEDED_UNAVAILABLE_SERIES:
        label_str = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
        assert f"{name}{{{label_str}}} 0.0" in rendered

    metrics.inc("nora_cognition_review_total", outcome="unavailable")
    assert 'nora_cognition_review_total{outcome="unavailable"} 1.0' in metrics.render()


async def test_switched_off_she_does_not_speak_by_herself_and_is_not_taken_for_stalled():
    now, on, looks = [100.0], [True], []

    class _Claims:
        async def recover(self, _now, _bound):
            looks.append(now[0])

        async def due_intentions(self, _now):
            return ()

    metrics = Metrics()
    poller = ProactivePoller(
        _Claims(), None, None, None, lambda: _NOW, tick_seconds=0.001, timeout_seconds=1.0,
        metrics=metrics, mono=lambda: now[0])
    task = asyncio.create_task(poller.run(on=lambda: on[0]))
    try:
        await asyncio.sleep(0.05)
        assert looks
        on[0] = False
        await asyncio.sleep(0.01)
        looks.clear()
        now[0] = 10_000.0
        await asyncio.sleep(0.05)
        assert not looks
        assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 0
        on[0] = True
        await asyncio.sleep(0.05)
        assert looks
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
