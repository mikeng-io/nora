"""Read measurements from the SDK within one test."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry import metrics
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk.metrics.export import (
    AggregationTemporality,
    Gauge,
    Histogram,
    InMemoryMetricReader,
    Sum,
)
from opentelemetry.util.types import AttributeValue

Series = tuple[str, tuple[tuple[str, AttributeValue], ...]]


@contextmanager
def metric_reader() -> Iterator[InMemoryMetricReader]:
    """Install one in-memory provider per test worker."""
    delta = dict.fromkeys(
        (sdk_metrics.Counter, sdk_metrics.UpDownCounter, sdk_metrics.Histogram, sdk_metrics._Gauge),
        AggregationTemporality.DELTA,
    )
    reader = InMemoryMetricReader(preferred_temporality=delta)
    provider = sdk_metrics.MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    metrics.set_meter_provider(provider)
    try:
        yield reader
    finally:
        provider.shutdown()


class RecordedMetrics:
    """Measurements accumulated from a reader since the test began."""

    def __init__(self, reader: InMemoryMetricReader) -> None:
        self._reader = reader
        self._values: dict[Series, float] = {}
        self._counts: dict[Series, int] = {}
        self._gauges: set[Series] = set()
        reader.get_metrics_data()

    def _collect(self) -> None:
        data = self._reader.get_metrics_data()
        if data is None:
            return
        for resource in data.resource_metrics:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    for point in metric.data.data_points:
                        key: Series = metric.name, tuple(sorted((point.attributes or {}).items()))
                        if isinstance(metric.data, Gauge):
                            self._gauges.add(key)
                            self._values[key] = point.value
                        elif isinstance(metric.data, Sum):
                            self._values[key] = self._values.get(key, 0) + point.value
                        elif isinstance(metric.data, Histogram):
                            self._values[key] = self._values.get(key, 0) + (point.sum or 0)
                            self._counts[key] = self._counts.get(key, 0) + point.count

    def snapshot(self) -> dict[Series, float]:
        self._collect()
        return self._values.copy()

    def get(self, name: str, **attributes: AttributeValue) -> float:
        return sum(
            value for (series, pairs), value in self.snapshot().items()
            if series == name and attributes.items() <= dict(pairs).items()
        )

    def count(self, name: str, **attributes: AttributeValue) -> int:
        self._collect()
        return sum(
            value for (series, pairs), value in self._counts.items()
            if series == name and attributes.items() <= dict(pairs).items()
        )


class _MetricReadback(RecordedMetrics):
    """Measurements since a checkpoint in the current test."""

    def __init__(self, recording: RecordedMetrics) -> None:
        self._recording = recording
        self._start = recording.snapshot()
        self._start_counts = recording._counts.copy()

    def snapshot(self) -> dict[Series, float]:
        return {
            key: value if key in self._recording._gauges else value - self._start.get(key, 0)
            for key, value in self._recording.snapshot().items()
            if key in self._recording._gauges or value != self._start.get(key, 0)
        }

    def count(self, name: str, **attributes: AttributeValue) -> int:
        self._recording._collect()
        return sum(
            value - self._start_counts.get((series, pairs), 0)
            for (series, pairs), value in self._recording._counts.items()
            if series == name and attributes.items() <= dict(pairs).items()
        )


_active_recording: ContextVar[RecordedMetrics] = ContextVar("metric_readback")


@contextmanager
def capture_metric_readback(reader: InMemoryMetricReader) -> Iterator[RecordedMetrics]:
    recording = RecordedMetrics(reader)
    token = _active_recording.set(recording)
    try:
        yield recording
    finally:
        _active_recording.reset(token)


def current_metrics() -> RecordedMetrics:
    """Read all the current test's SDK measurements."""
    return _active_recording.get()


def metric_readback() -> RecordedMetrics:
    """Read the current test's SDK measurements from a shared reader."""
    return _MetricReadback(current_metrics())
