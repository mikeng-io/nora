"""Use a registry per instance because Prometheus registries have no reset. Partial queries sum
unspecified dimensions. Record omitted platform labels as empty strings so the event still
counts."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Mapping

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from .metric_specs import (
    _COUNTERS,
    _GAUGES,
    _HISTOGRAMS,
    _SEEDED_UNAVAILABLE_SERIES,
    DECLARED_NAMES,
)

__all__ = ["DECLARED_NAMES", "Metrics"]


def _obs_key(name: str, labels: dict[str, object]) -> tuple[str, tuple[tuple[str, str], ...]]:
    return (name, tuple(sorted((k, str(v)) for k, v in labels.items())))


def _full_labels(labelnames: tuple[str, ...], provided: Mapping[str, object]) -> dict[str, str]:
    """Use empty strings for missing labels because Prometheus requires every value."""
    return {label: str(provided.get(label, "")) for label in labelnames}


def _series_matches(series_labels: tuple[tuple[str, str], ...], query: dict[str, object]) -> bool:
    values = dict(series_labels)
    return all(values.get(k) == str(v) for k, v in query.items())


class Metrics:
    """Own a registry per instance and share one instance across the production process."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self._registry = registry if registry is not None else CollectorRegistry()
        self._counter_labels = {spec.name: spec.labelnames for spec in _COUNTERS}
        self._gauge_labels = {spec.name: spec.labelnames for spec in _GAUGES}
        self._counters = {
            spec.name: Counter(
                spec.name, spec.help_text, spec.labelnames, registry=self._registry,
            )
            for spec in _COUNTERS
        }
        for name, labels in _SEEDED_UNAVAILABLE_SERIES:
            self._counters[name].labels(**_full_labels(self._counter_labels[name], labels))
        self._gauges = {
            spec.name: Gauge(spec.name, spec.help_text, spec.labelnames, registry=self._registry)
            for spec in _GAUGES
        }
        self._histogram_labels = {spec.name: spec.labelnames for spec in _HISTOGRAMS}
        self._histograms = {
            spec.name: Histogram(
                spec.name, spec.help_text, spec.labelnames, buckets=spec.buckets,
                registry=self._registry,
            )
            for spec in _HISTOGRAMS
        }
        # Raw observations, kept so tests can read back exact recorded values
        # (p95 assertions, elapsed-time comparisons); prometheus-client's
        # Histogram only tracks bucket counts + sum. Never rendered by `render()`.
        self._observations: dict[tuple, deque[float]] = defaultdict(
            lambda: deque(maxlen=10_000))  # bounded: a periodic sampler never stops

    def inc(self, name: str, value: float = 1.0, **labels: object) -> None:
        if name in self._counters:
            counter = self._counters[name]
            labelnames = self._counter_labels[name]
            if labelnames:
                counter.labels(**_full_labels(labelnames, labels)).inc(value)
            else:
                counter.inc(value)
            return
        # A Gauge declared under a name that must not end in `_total` is
        # incremented, never .set(); Gauge supports .inc().
        gauge = self._gauges[name]
        labelnames = self._gauge_labels[name]
        if labelnames:
            gauge.labels(**_full_labels(labelnames, labels)).inc(value)
        else:
            gauge.inc(value)

    def gauge(self, name: str, value: float, **labels: object) -> None:
        gauge = self._gauges[name]
        labelnames = self._gauge_labels[name]
        if labelnames:
            gauge.labels(**_full_labels(labelnames, labels)).set(value)
        else:
            gauge.set(value)

    def forget_gauge(self, name: str, **labels: str) -> None:
        """Drop every series of `name` with these labels: what is no longer measured is absent."""
        self._gauges[name].remove_by_labels(labels)

    def gauge_function(self, name: str, fn: Callable[[], float]) -> None:
        """Evaluate at scrape time so time-dependent gauges advance even when events stop."""
        if self._gauge_labels[name]:
            raise ValueError(
                f"{name} declares labels {self._gauge_labels[name]}; "
                "gauge_function only supports unlabeled gauges"
            )
        self._gauges[name].set_function(fn)

    def observe(self, name: str, value: float, **labels: object) -> None:
        """Record one sample, under whatever labels the spec declares.

        `**labels` reach both the prometheus histogram and the test-readback
        dict. A histogram that declares no label takes the unlabelled path.
        """
        histogram = self._histograms[name]
        labelnames = self._histogram_labels[name]
        if labelnames:
            histogram.labels(**_full_labels(labelnames, labels)).observe(value)
        else:
            histogram.observe(value)
        self._observations[_obs_key(name, labels)].append(value)

    def observations(self, name: str, **labels: object) -> list[float]:
        """The latest samples whose labels match every kwarg given.

        PARTIAL matching, exactly as `get` does it: a caller that names no
        label sees every sample regardless of which labels the series carry.
        """
        matched: list[float] = []
        for (obs_name, obs_labels), values in self._observations.items():
            if obs_name == name and _series_matches(obs_labels, labels):
                matched.extend(values)
        return matched

    def snapshot(self) -> dict[tuple, float]:
        """Key all samples, including collector bookkeeping, by name and sorted labels."""
        result: dict[tuple, float] = {}
        for family in self._registry.collect():
            for sample in family.samples:
                result[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
        return result

    def get(self, name: str, **labels: object) -> float:
        """Sum matching series across unspecified label dimensions."""
        total = 0.0
        for (series_name, series_labels), value in self.snapshot().items():
            if series_name == name and _series_matches(series_labels, labels):
                total += value
        return total

    def render(self) -> str:
        return generate_latest(self._registry).decode("utf-8")


def api_read_recorder(metrics: Metrics) -> Callable[[str, str, str], None]:
    """Counts each read of Nora's API that a door answered, by contract, collection and outcome."""

    def _record(contract: str, collection: str, outcome: str) -> None:
        metrics.inc("nora_api_reads_total",
                    contract=contract, collection=collection, outcome=outcome)

    return _record


def api_operation_recorder(metrics: Metrics) -> Callable[[str, str, str], None]:
    """Counts each operation of Nora's API that a door answered, by contract, kind and outcome."""

    def _record(contract: str, kind: str, outcome: str) -> None:
        metrics.inc("nora_api_operations_total", contract=contract, kind=kind, outcome=outcome)

    return _record
