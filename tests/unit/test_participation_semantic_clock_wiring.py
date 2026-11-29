"""The participation trigger's own domain time advances with semantic time."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import nora.app.composition_fire as composition_fire


def test_the_trigger_clock_seconds_track_the_semantic_datetime_clock(monkeypatch):
    captured = {}

    class Trigger:
        def __init__(self, **kw):
            captured["clock"] = kw["clock"]

    class Gate:
        def __init__(self, **kw):
            pass

    monkeypatch.setattr(composition_fire, "ParticipationTrigger", Trigger)
    monkeypatch.setattr(composition_fire, "RelevanceGate", Gate)
    semantic = [datetime(2020, 1, 1, tzinfo=UTC)]
    cfg = SimpleNamespace(
        relevance_gate=SimpleNamespace(
            enabled=True, model="generated-gate", max_tokens=100,
            temperature=0.0, timeout_seconds=2, reasoning_effort="low",
            transcript_rows=10, shadow=False),
        participation=SimpleNamespace(
            settle_seconds=60, max_window_messages=10, cooldown_minutes=30),
    )
    composition_fire.build_gate(
        audit=None, cfg=cfg, doctrine_store=None, engine=None,
        fire_path=SimpleNamespace(speak=None, post_gate_verdict=None),
        media_join=None, metrics=None, model_client_for=lambda _name: object(),
        persons=None, route_model=lambda _kind, model: model,
        slots=None, clock=lambda: semantic[0])

    assert captured["clock"]() == semantic[0].timestamp()
    semantic[0] += timedelta(seconds=61)
    assert captured["clock"]() == semantic[0].timestamp()
