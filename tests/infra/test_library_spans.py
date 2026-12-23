"""The spans the stock instrumentors make, read as the exporter would send them. Postgres and Redis
are real, because their drivers and their error texts are what is read here."""

from __future__ import annotations

import json
import socket
from collections.abc import AsyncIterator, Callable, Iterator, Sequence

import aiohttp
import pytest
import redis.asyncio as aioredis
import sqlalchemy as sa
from aiohttp import web
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.test_utils import TestServer
from opentelemetry import baggage, context, propagate
from opentelemetry.instrumentation._semconv import _OpenTelemetrySemanticConventionStability
from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.infra.sql.engine import create_sql_engine
from nora.obs.bootstrap import span_exporter, start_tracing

Leaving = Callable[[], Sequence[ReadableSpan]]

PHONE = "+85212345678"
ACCOUNT = "some.account"
ROOM = "987654321098765432"
BOT_TOKEN = "123456789:" + "Synthetic" * 4
WORDS = "words somebody wrote"
PRIVATE = (PHONE, PHONE.removeprefix("+"), ACCOUNT, ROOM, BOT_TOKEN, "Synthetic", WORDS)


def _assert_nothing_private(spans: Sequence[ReadableSpan], *names: str) -> None:
    """The named spans left, and no span holds a private value in any of its fields."""
    assert set(names) <= {span.name for span in spans}
    for span in spans:
        told = span.to_json()
        assert not [value for value in PRIVATE if value in told], told


@pytest.fixture(params=["", "http,database"], ids=["older-names", "stable-names"])
def leaving(registered_trace_providers, monkeypatch, request) -> Iterator[Leaving]:
    """Start tracing as a process does and answer the spans that left it, under either set of
    attribute names a deployment can choose."""
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", request.param)
    chosen = _OpenTelemetrySemanticConventionStability
    monkeypatch.setattr(chosen, "_initialized", False)
    monkeypatch.setattr(chosen, "_OTEL_SEMCONV_STABILITY_SIGNAL_MAPPING", {})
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
async def server() -> AsyncIterator[TestServer]:
    """A server that answers with the headers it got, or sends the caller round in a circle."""
    async def echo(request: web.Request) -> web.Response:
        if "circle" in request.query:
            raise web.HTTPFound(request.rel_url)
        return web.json_response({k.lower(): v for k, v in request.headers.items()})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", echo)
    async with TestServer(app) as running:
        yield running


class _EverythingIsHere(AbstractResolver):
    """Answer the loopback address for every name, so a public host can be called in a test."""

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET,
    ) -> list[ResolveResult]:
        return [ResolveResult(hostname=host, host="127.0.0.1", port=port, family=socket.AF_INET,
                              proto=0, flags=0)]

    async def close(self) -> None:
        """Nothing is held."""


def _any_host() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=_EverythingIsHere()))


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


@pytest.mark.parametrize(("path", "route"), [
    (f"/bot{BOT_TOKEN}/sendMessage", "/*/sendMessage"),
    (f"/v1/receive/{PHONE}", "/v1/*/*"),
    (f"/api/v10/channels/{ROOM}/messages/{ROOM}", "/api/v10/channels/*/messages/*"),
    (f"/threads/{ACCOUNT}/members", "/threads/*/members"),
    (f"/v1/accounts/{ACCOUNT}%2F{ROOM}", "/v1/accounts/*"),
    (f"/search?q={WORDS}&to={PHONE}#{ACCOUNT}", "/search"),
])
async def test_an_address_leaves_as_its_host_and_route(leaving, server, path, route):
    address = f"http://{ACCOUNT}:{BOT_TOKEN.split(':')[1]}@api.example.org:{server.port}{path}"
    async with _any_host() as session, session.post(address, data=WORDS):
        pass
    spans = leaving()
    _assert_nothing_private(spans, "POST")
    told = spans[0].attributes
    assert told.get("http.url", told.get("url.full")) == (
        f"http://api.example.org:{server.port}{route}")


async def test_a_failed_request_leaves_without_its_address(leaving, server):
    address = f"http://api.example.org:{server.port}/bot{BOT_TOKEN}/getMe?circle={PHONE}"
    async with _any_host() as session:
        with pytest.raises(aiohttp.TooManyRedirects, match="Synthetic"):
            await session.get(address)
    spans = leaving()
    _assert_nothing_private(spans, "GET")
    assert not spans[0].status.is_ok
    assert [dict(event.attributes) for event in spans[0].events] == [
        {"exception.type": "aiohttp.client_exceptions.TooManyRedirects"}]


async def test_the_trace_context_goes_to_our_own_services_only(leaving, server):
    marked = context.attach(baggage.set_baggage("nora.eval.capture", "true"))
    heard = {}
    try:
        async with _any_host() as session:
            for host in ("api.example.org", "discord-bridge", "host.docker.internal",
                         "127.0.0.1", "8.8.8.8.example.org"):
                async with session.get(f"http://{host}:{server.port}/v1/self") as answer:
                    heard[host] = await answer.json()
    finally:
        context.detach(marked)
    calls = {span.context.span_id for span in leaving()}
    ours = {host: headers["traceparent"] for host, headers in heard.items()
            if "traceparent" in headers}
    assert ours.keys() == {"discord-bridge", "host.docker.internal", "127.0.0.1"}
    assert {int(header.split("-")[2], 16) for header in ours.values()} < calls
    assert not [host for host, headers in heard.items() if "baggage" in headers]


async def test_a_statement_leaves_with_its_placeholders(leaving, clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(
                sa.text(f"SELECT CAST(:said AS text), '{PHONE}', $${WORDS}$$, {ROOM}"),
                {"said": ACCOUNT})
            await conn.execute(sa.text("SELECT CAST(:n AS text)"), [{"n": PHONE}, {"n": ROOM}])
    finally:
        await engine.dispose()
    spans = leaving()
    _assert_nothing_private(spans, "SELECT")
    statements = [span.attributes.get("db.statement", span.attributes.get("db.query.text"))
                  for span in spans if span.name == "SELECT"]
    assert "SELECT CAST($1 AS text), ?, ?, ?" in statements


async def test_a_refused_row_leaves_without_the_value_postgres_quotes(leaving, clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    add = sa.text("INSERT INTO one_phone VALUES (:phone)")
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("CREATE TEMP TABLE one_phone (phone text UNIQUE)"))
            await conn.execute(add, {"phone": PHONE})
            with pytest.raises(sa.exc.IntegrityError, match="12345678"):
                await conn.execute(add, {"phone": PHONE})
    finally:
        await engine.dispose()
    spans = leaving()
    _assert_nothing_private(spans, "INSERT")
    (refused,) = [span for span in spans if not span.status.is_ok]
    assert [dict(event.attributes) for event in refused.events] == [
        {"exception.type": "asyncpg.exceptions.UniqueViolationError"}]


async def test_a_redis_command_leaves_without_its_keys_and_arguments(
    leaving, redis_client: aioredis.Redis,
):
    stream = f"nora:{ACCOUNT}:{ROOM}"
    await redis_client.xadd(stream, {"text": WORDS})
    async with redis_client.pipeline() as pipe:
        await pipe.set(PHONE, WORDS).get(PHONE).execute()
    with pytest.raises(aioredis.ResponseError, match=ACCOUNT):
        await redis_client.xreadgroup(ACCOUNT, PHONE, {stream: ">"})
    spans = leaving()
    _assert_nothing_private(spans, "XADD", "SET GET", "XREADGROUP")
    (refused,) = [span for span in spans if not span.status.is_ok]
    assert [set(event.attributes) for event in refused.events] == [{"exception.type"}]


def test_nora_and_model_spans_leave_as_they_are(leaving, registered_trace_providers):
    tracer = registered_trace_providers[0].get_tracer("strands.telemetry.tracer")
    with tracer.start_as_current_span("chat") as span:
        span.set_attribute("gen_ai.input.messages", WORDS)
        span.add_event("gen_ai.choice", {"message": WORDS})
    (chat,) = leaving()
    assert chat.attributes["gen_ai.input.messages"] == WORDS
    assert chat.events[0].attributes == {"message": WORDS}
