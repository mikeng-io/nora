"""The spans the stock instrumentors make, read as the exporter would send them. Postgres and Redis
are real, because their drivers and their error texts are what is read here."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer
from opentelemetry import propagate
from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.infra.sql.engine import create_sql_engine
from nora.obs.bootstrap import span_exporter, start_tracing

Leaving = Callable[[], Sequence[ReadableSpan]]


@pytest.fixture
def leaving(registered_trace_providers) -> Iterator[Leaving]:
    """Start tracing as a process does and answer the spans that left it."""
    propagator, sent = propagate.get_global_textmap(), InMemorySpanExporter()
    start_tracing(sent, service_name="nora", service_version="1.2.3")

    def spans() -> Sequence[ReadableSpan]:
        assert registered_trace_providers[0].force_flush()
        return sent.get_finished_spans()

    try:
        yield spans
    finally:
        for used in (AsyncPGInstrumentor(), RedisInstrumentor(), AioHttpClientInstrumentor()):
            used.uninstrument()
        propagate.set_global_textmap(propagator)


@pytest.fixture
async def server() -> Iterator[TestServer]:
    """A server that answers every request with the headers it got."""
    async def echo(request: web.Request) -> web.Response:
        return web.json_response({k.lower(): v for k, v in request.headers.items()})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", echo)
    async with TestServer(app) as running:
        yield running


async def test_postgres_redis_and_http_calls_are_children_of_the_work_that_made_them(
    leaving, registered_trace_providers, clean_pg_url, redis_client, server,
):
    engine = create_sql_engine(clean_pg_url)
    tracer = registered_trace_providers[0].get_tracer("nora")
    try:
        with tracer.start_as_current_span("work"):
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1"))
            await redis_client.set("key", "value")
            async with aiohttp.ClientSession() as session, session.get(server.make_url("/health")):
                pass
    finally:
        await engine.dispose()
    spans = leaving()
    (work,) = [s for s in spans if s.name == "work"]
    under = {s.name for s in spans if s.parent and s.parent.span_id == work.context.span_id}
    assert {"SELECT", "SET", "GET"} <= under
    assert dict(work.resource.attributes).items() >= {
        "service.name": "nora", "service.version": "1.2.3"}.items()


def test_the_file_exporter_writes_the_spans_of_the_process(
    tmp_path, registered_trace_providers, leaving,
):
    written = tmp_path / "spans.jsonl"
    exporter = span_exporter("file", str(written))
    with registered_trace_providers[0].get_tracer("nora").start_as_current_span("work"):
        pass
    exporter.export(leaving())
    assert json.loads(written.read_text(encoding="utf-8"))["name"] == "work"


def test_an_unknown_exporter_is_refused():
    with pytest.raises(ValueError, match="unknown tracing exporter"):
        span_exporter("elsewhere", "")  # type: ignore[arg-type]
