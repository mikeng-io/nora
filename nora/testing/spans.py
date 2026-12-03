"""Scoped SDK span readback for offline probes."""

from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from unittest.mock import patch

from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@contextmanager
def capture_spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        with (
            patch.object(trace, "get_tracer", provider.get_tracer),
            patch.object(trace, "get_tracer_provider", return_value=provider),
        ):
            yield exporter
    finally:
        provider.shutdown()


def turn_stop_reason(spans: Sequence[ReadableSpan]) -> str | None:
    reasons = Counter(
        reason for span in spans
        if span.name in ("engagement.turn", "fire") and span.attributes
        and isinstance(reason := span.attributes.get("nora.stop_reason"), str) and reason
    )
    return min(reasons, key=lambda reason: (-reasons[reason], reason)) if reasons else None
