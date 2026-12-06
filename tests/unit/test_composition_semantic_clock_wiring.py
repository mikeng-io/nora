"""The composition seams hand the semantic clock to domain-time consumers."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import nora.app.composition_bridge as composition_bridge
import nora.app.composition_fire as composition_fire


def test_build_gate_threads_the_composed_clock_into_gate_and_trigger(monkeypatch):
    captured = {}

    class Gate:
        def __init__(self, **kw):
            captured["gate_clock"] = kw["clock"]

    class Trigger:
        def __init__(self, **kw):
            captured["trigger_clock"] = kw["clock"]

    monkeypatch.setattr(composition_fire, "RelevanceGate", Gate)
    monkeypatch.setattr(composition_fire, "ParticipationTrigger", Trigger)
    semantic = [datetime(2020, 1, 1, tzinfo=UTC)]
    cfg = SimpleNamespace(
        relevance_gate=SimpleNamespace(
            enabled=True, model="generated-gate", max_tokens=100,
            temperature=0.0, timeout_seconds=2, reasoning_effort="low",
            transcript_rows=10, shadow=False),
        participation=SimpleNamespace(
            settle_seconds=60, max_window_messages=10, cooldown_minutes=30),
    )
    wiring = composition_fire.build_gate(
        audit=None, cfg=cfg, doctrine_store=None, engine=None,
        fire_path=SimpleNamespace(speak=None, post_gate_verdict=None),
        media_join=None, metrics=None, model_client_for=lambda _name: object(),
        persons=None, route_model=lambda _kind, model: model,
        slots=None, clock=lambda: semantic[0])

    assert wiring.gate is not None and wiring.participation_trigger is not None
    assert captured["gate_clock"]() == semantic[0]
    before = captured["trigger_clock"]()
    semantic[0] += timedelta(seconds=3)
    assert captured["trigger_clock"]() - before == 3


async def test_bridge_runtime_threads_the_composed_clock_as_domain_milliseconds(
    monkeypatch,
):
    captured = {}

    class Runner:
        def __init__(self, **kw):
            captured.update(kw)

    class Store:
        pass

    class Redis:
        pass

    monkeypatch.setattr(composition_bridge, "WorkRunner", Runner)
    monkeypatch.setattr(composition_bridge, "SqlBridgeStore", lambda _engine: Store())
    monkeypatch.setattr(composition_bridge.aioredis, "from_url", lambda _url: Redis())
    monkeypatch.setattr(composition_bridge, "bridge_platforms", lambda _platforms: {"signal"})
    monkeypatch.setattr(composition_bridge, "SqlParticipationStateStore", lambda _engine: object())
    monkeypatch.setattr(composition_bridge, "QueueInspector", lambda *a, **kw: None)
    monkeypatch.setattr(composition_bridge, "prime_queue_metrics", lambda *a, **kw: None)
    semantic = datetime(2020, 1, 1, 0, 0, 1, 500000, tzinfo=UTC)
    cfg = SimpleNamespace(
        credentials={"REDIS_URL": "redis://generated"},
        bridges=SimpleNamespace(redis_url_env="REDIS_URL", lease_seconds=30),
        platforms=SimpleNamespace(signal=SimpleNamespace(account_key="acct")),
    )
    registry = SimpleNamespace(
        adapters={}, live_platforms=lambda: frozenset({"signal"}),
        wait_live=lambda _platform: None)
    owner = SimpleNamespace(own_bridge=lambda **_kw: None)

    wiring = await composition_bridge.runtime(
        allowlist=None, cfg=cfg, engagement=None, engine=object(), fire_path=None,
        ingest=None, metrics=None, observation_store=None, onboarding=None,
        participation_trigger=None, persons=None, policy=None,
        registry=registry, slots=None, owner=owner, clock=lambda: semantic)

    assert wiring.bridge_runtime is not None
    assert captured["domain_now_ms"]() == int(semantic.timestamp() * 1000)
