"""Read measurements from the SDK within one test."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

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
