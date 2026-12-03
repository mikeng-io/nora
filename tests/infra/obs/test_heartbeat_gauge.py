"""Read the heartbeat age on the full composition path."""

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from nora.app.composition import build_dependencies
from nora.app.heartbeat import HEARTBEAT_NOT_RUNNING
from nora.testing.metrics import RecordedMetrics
from tests.test_composition import cfg as cfg
from tests.test_composition import owned_dependencies as owned_dependencies


async def test_the_liveness_gauge_is_seeded_even_with_the_heartbeat_off(cfg, monkeypatch):
    """Disabled heartbeat still reports the not-running age sentinel."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    monkeypatch.setattr("nora.app.heartbeat.get_meter", provider.get_meter)
    try:
        await build_dependencies(cfg)
        assert cfg.heartbeat.enabled is False
        points = RecordedMetrics(reader)
        assert points.get("nora.heartbeat.last.tick.age") == HEARTBEAT_NOT_RUNNING
    finally:
        provider.shutdown()
