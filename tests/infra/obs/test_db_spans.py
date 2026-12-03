"""A Postgres store read appears under its caller through the stock SDK."""

import asyncio
import os
import subprocess
import sys

from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.engine import create_sql_engine
from nora.obs.bootstrap import bootstrap


async def _read_store():
    engine = create_sql_engine(os.environ["GENERATED_POSTGRES_URL"])
    try:
        with trace.get_tracer(__name__).start_as_current_span("caller") as caller:
            rows = await SqlRecordStore(engine).recent(conversation_id="generated", limit=1)
        return rows, caller.get_span_context()
    finally:
        await engine.dispose()


def _assert_read():
    with bootstrap("generated-db"):
        exporter = InMemorySpanExporter()
        trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
        rows, caller = asyncio.run(_read_store())
        assert rows == []
        spans = exporter.get_finished_spans()
        assert any(
            span.instrumentation_scope.name == "opentelemetry.instrumentation.asyncpg"
            and span.attributes.get("db.system.name") == "postgresql"
            and span.parent is not None
            and span.parent.trace_id == caller.trace_id
            and span.context.trace_id == caller.trace_id
            for span in spans
        ), [(span.name, span.attributes) for span in spans]


def test_a_store_read_produces_a_postgresql_span(clean_pg_url):
    env = {key: value for key, value in os.environ.items() if not key.startswith("OTEL_")}
    env.update(
        GENERATED_POSTGRES_URL=clean_pg_url,
        OTEL_SEMCONV_STABILITY_OPT_IN="database",
        OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:1",
        OTEL_EXPORTER_OTLP_TIMEOUT="1",
    )
    result = subprocess.run(
        [sys.executable, "-m", "tests.infra.obs.test_db_spans"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    _assert_read()
