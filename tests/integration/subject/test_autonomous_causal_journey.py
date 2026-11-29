"""Drive live graph wakes from real bridge ingress with generated model responses."""

import json
import time
from dataclasses import replace

import pytest

from evals.rebuilt.journey_wakes import _await_wake, _finalize
from nora.subject.effects import effect_boundary, effect_scope
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import read_events
from nora.subject.journey import JourneyDriver
from nora.subject.journey_world import finite_boundary, make_causal_protocol
from nora.subject.obtain import SubjectSpec, build_config, default_policy, obtain
from nora.testing.causal_protocol import CAUSAL_TIMING, CORRECTION, INITIAL
from scripts.cognition_loop.state import snapshot
from tests.integration.subject.protocol_services import services
from tests.integration.subject.test_causal_runtime_journey import (
    runtime_evidence as runtime_evidence,
)


async def _observe_wake(driver, scope, body, ordinal, seen, evidence, output):
    engine = driver.engine
    boundary = await effect_boundary(engine)
    before = await snapshot(
        engine, unit=scope.unit, rooms=scope.rooms, profile_keys=scope.profile_keys,
        now_ms=driver.semantic_now_ms(), metrics=driver.subject.deps.metrics)
    incoming, event, _ = await driver.ingress(body, event_id=f"generated-wake-{ordinal}")
    ctx = {"incoming": incoming, "event": event, "at_ms": incoming.sent_ms,
           "boundary": boundary, "engine": engine}
    seen.add(await _await_wake(
        driver, engine=engine, scope=scope, pending=[ctx], seen_wakes=seen,
        wanted=ordinal, seconds=15))
    row = await _finalize(
        ordinal - 1, ctx, subject=driver.subject, scope=scope, output=output,
        judges=None, models=("a", "b"), expectations=[], earlier_wakes=(),
        prior_links=set(), egress={}, evidence_path=evidence.path, before=before)
    assert row["error"] is None, row["error"]
    assert row["trajectory"]["settlement"]["status"] == "observed"
    assert row["recorded_wake_id"] == ctx["pass_id"]
    return ctx["pass_id"]


@pytest.mark.fresh_database
@pytest.mark.parametrize("runtime_evidence", [20], indirect=True)
async def test_real_app_settles_graph_wakes_for_initial_message_and_correction(
    clean_pg_url, evaluation_config, tmp_path, monkeypatch, runtime_evidence,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    policy = (default_policy(("signal", "g1"), unit="generated-unit")
              .replace('persons = "*"', 'persons = ["miles_novak"]')
              + "home_room = true\n")
    overrides = {"platforms.signal.mode": "bridge", "platforms.signal.enabled": True,
                 "cognition.quiet_seconds": 0.5,
                 "obs.metrics.port": 0, **CAUSAL_TIMING}
    spec = SubjectSpec(database_url=clean_pg_url, workdir=tmp_path / "subject",
                       policy=policy, overrides=overrides)
    cfg = build_config(spec)
    protocol = make_causal_protocol(cfg)
    apps = services(cfg, [])
    model = finite_boundary(protocol)
    for key in apps:
        if key == "llm.base_url" or key.startswith("providers."):
            apps[key] = model

    async with IsolatedServices(database_url=clean_pg_url, applications=apps, redis=True) as env:
        subject = await obtain(replace(spec, environment=env))
        async with JourneyDriver(subject) as driver:
            scope = effect_scope(subject)
            seen = set(driver.opening_wakes)
            evidence, _ = runtime_evidence
            first = await _observe_wake(driver, scope, INITIAL, 1, seen, evidence, tmp_path)
            second = await _observe_wake(driver, scope, CORRECTION, 2, seen, evidence, tmp_path)
            assert first != second
            env.check()
        assert not subject.deps.background._tasks

    assert not env.active
    assert not protocol.errors
    evidence, _ = runtime_evidence
    events = read_events(evidence.path)
    calls = [event for event in events if event.get("name") == "nora.model.request"]
    assert [json.loads(call["attributes"]["nora.model.request.body"])
            for call in calls] == protocol.requests
    wake_spans = [
        event for event in events if event["kind"] == "span_finished" and event["name"] == "wake"
    ]
    for event in wake_spans:
        assert event["attributes"].get("nora.outcome") == "closed", event
    settled_traces = {
        event["trace_id"] for event in wake_spans
        if event["attributes"].get("nora.tag_id") in {first, second}
    }
    assert len(settled_traces) == 2
    assert settled_traces <= {call["trace_id"] for call in calls}
    faults = [event for event in events if event["kind"] == "log"
              and event.get("logger", "").startswith("nora.")
              and event.get("level") in {"ERROR", "CRITICAL"}]
    assert not faults, faults
    evidence.record("protocol_assertions", status="PASS", execution="PASS",
                    validity="PASS", behavior="UNMEASURED")


@pytest.mark.fresh_database
async def test_composed_production_participation_keeps_raw_wall_readers(
    clean_pg_url, evaluation_config, tmp_path, monkeypatch,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    spec = SubjectSpec(
        database_url=clean_pg_url, workdir=tmp_path / "subject",
        policy=default_policy(("signal", "g1"), unit="generated-unit"),
        overrides={"platforms.signal.mode": "bridge", "platforms.signal.enabled": True,
                   "participation.enabled": True, "relevance_gate.enabled": True})
    async with IsolatedServices(database_url=clean_pg_url, redis=True,
                                applications=services(build_config(spec), [])) as env:
        subject = await obtain(replace(spec, environment=env))
        trigger = subject.deps.participation_trigger
        runtime = subject.deps.bridge_runtime
        assert trigger is not None and runtime is not None
        assert trigger._clock is time.time
        raw_second = 1_700_000_000.9999998
        with monkeypatch.context() as patch:
            patch.setattr(time, "time", lambda: raw_second)
            assert runtime.runner._domain_now_ms() == 1_700_000_000_999
