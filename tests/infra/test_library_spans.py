"""The spans the stock instrumentors make, read as the exporter would send them. Postgres and Redis
are real, because their drivers and their error texts are what is read here."""

from __future__ import annotations

import asyncio
import json
import urllib.request
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractContextManager
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import botocore.exceptions
import httpx
import pytest
import redis.asyncio as aioredis
import sqlalchemy as sa
import urllib3
import yarl
from aiohttp import web
from aiohttp.test_utils import TestServer
from opentelemetry import baggage, context, trace
from opentelemetry.instrumentation._semconv import _OpenTelemetrySemanticConventionStability
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span
from strands.tools.mcp.mcp_instrumentation import inject_trace_context

from nora.config import TracingConfig
from nora.infra.life360 import Life360Client
from nora.infra.sql.engine import create_sql_engine
from nora.obs import bootstrap
from nora.obs.trace_context import NoraPropagator, note_destination
from nora.obs.tracing import instrument_aiohttp_app
from nora.obs.tracing import span as nora_span
from nora.platform.bridge.serving import bridge_services
from nora.presence.collector import CircleSpec, PresenceCollector
from nora.subject.platform_bridge import StandInBridge
from nora.web.v1.services import issue_service_credential

PHONE = "+85212345678"
ACCOUNT = "some.account"
ROOM = "987654321098765432"
BOT_TOKEN = "123456789:" + "Synthetic" * 4
WORDS = "words somebody wrote"
PRIVATE = (PHONE, PHONE.removeprefix("+"), ACCOUNT, ROOM, BOT_TOKEN, "Synthetic", WORDS)


class Leaving:
    """One process's tracing: open a piece of work in it and read the spans that left."""

    def __init__(self, provider: TracerProvider, sent: InMemorySpanExporter) -> None:
        self.provider, self._sent = provider, sent

    def work(self) -> AbstractContextManager[Span]:
        return self.provider.get_tracer("nora").start_as_current_span("work")

    def all(self) -> Sequence[ReadableSpan]:
        assert self.provider.force_flush()
        return self._sent.get_finished_spans()

    def calls(self) -> list[ReadableSpan]:
        """The spans of the libraries' calls out."""
        return [span for span in self.all() if span.kind is trace.SpanKind.CLIENT]


def _assert_nothing_private(spans: Sequence[ReadableSpan], *names: str) -> None:
    """The named spans left, and no span holds a private value in any of its fields."""
    assert set(names) <= {span.name for span in spans}
    for span in spans:
        told = span.to_json()
        assert not [value for value in PRIVATE if value in told], told


@pytest.fixture(params=["", "http,database"], ids=["older-names", "stable-names"])
def leaving(registered_trace_providers, monkeypatch, request) -> Leaving:
    """Start tracing as a process does and answer the spans that left it, under either set of
    attribute names a deployment can choose."""
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", request.param)
    chosen = _OpenTelemetrySemanticConventionStability
    monkeypatch.setattr(chosen, "_initialized", False)
    monkeypatch.setattr(chosen, "_OTEL_SEMCONV_STABILITY_SIGNAL_MAPPING", {})
    sent = InMemorySpanExporter()
    monkeypatch.setattr(bootstrap, "span_exporter", lambda *_, **__: sent)
    bootstrap.start_tracing(TracingConfig(enabled=True, exporter="console", endpoint=""),
                            service_name="nora", service_version="1.2.3", environment="",
                            credentials={})
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: registered_trace_providers[0])
    return Leaving(registered_trace_providers[0], sent)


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


def _any_host(server: TestServer) -> aiohttp.ClientSession:
    """A session whose every request, to whatever host, reaches `server` as its proxy."""
    return aiohttp.ClientSession(proxy=server.make_url("/"))


async def test_postgres_redis_and_http_calls_are_children_of_the_work_that_made_them(
    leaving, clean_pg_url, redis_client, server,
):
    engine = create_sql_engine(clean_pg_url)
    try:
        with leaving.work():
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1"))
            await redis_client.set("key", "value")
            async with aiohttp.ClientSession() as session, session.get(server.make_url("/health")):
                pass
    finally:
        await engine.dispose()
    spans = leaving.all()
    (work,) = [s for s in spans if s.name == "work"]
    under = {s.name for s in spans if s.parent and s.parent.span_id == work.context.span_id}
    assert {"SELECT", "SET", "GET /health"} <= under
    assert dict(work.resource.attributes).items() >= {
        "service.name": "nora", "service.version": "1.2.3"}.items()


#: The real one, taken before a test puts one in memory in its place.
written_to = bootstrap.span_exporter


def test_the_file_exporter_writes_the_spans_of_the_process(tmp_path, leaving):
    written = tmp_path / "spans.jsonl"
    exporter = written_to(
        TracingConfig(enabled=True, exporter="file", endpoint=str(written)), {})
    with leaving.work():
        pass
    exporter.export(leaving.all())
    assert json.loads(written.read_text(encoding="utf-8"))["name"] == "work"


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
    with leaving.work():
        async with _any_host(server) as session, session.post(address, data=WORDS):
            pass
    spans = leaving.calls()
    _assert_nothing_private(spans, f"POST {route}")
    told = spans[0].attributes
    assert told.get("http.url", told.get("url.full")) == (
        f"http://api.example.org:{server.port}{route}")
    assert (told["server.address"], told["server.port"], told["url.template"]) == (
        "api.example.org", server.port, route)


@pytest.mark.parametrize("library", ["httpx", "httpx2", "urllib", "urllib3"])
async def test_every_http_library_tells_its_call_and_sends_no_trace(leaving, server, library):
    address = f"http://127.0.0.1:{server.port}/v1/{ACCOUNT}/messages?to={PHONE}"

    def ask() -> dict[str, str]:
        if library == "urllib":
            with urllib.request.urlopen(address) as answer:
                return json.load(answer)
        if library == "urllib3":
            return urllib3.PoolManager().request("GET", address).json()
        with import_module(library).Client() as client:
            return client.get(address).json()

    with leaving.work():
        heard = await asyncio.to_thread(ask)
    spans = leaving.calls()
    _assert_nothing_private(spans, "GET /v1/*/messages")
    assert len(spans) == 1
    assert spans[0].attributes["server.address"] == "127.0.0.1"
    assert "traceparent" not in heard


async def test_a_failed_request_leaves_without_its_address(leaving, server):
    address = f"http://api.example.org:{server.port}/bot{BOT_TOKEN}/getMe?circle={PHONE}"
    with leaving.work():
        async with _any_host(server) as session:
            with pytest.raises(aiohttp.TooManyRedirects, match="Synthetic"):
                await session.get(address)
    spans = leaving.calls()
    _assert_nothing_private(spans, "GET /*/getMe")
    assert not spans[0].status.is_ok
    assert [dict(event.attributes) for event in spans[0].events] == [
        {"exception.type": "aiohttp.client_exceptions.TooManyRedirects"}]


@pytest.mark.parametrize("error", [
    httpx.ConnectError, urllib3.exceptions.LocationParseError,
    lambda text: botocore.exceptions.EndpointConnectionError(endpoint_url=text)])
async def test_an_address_in_an_error_leaves_no_span_of_ours(leaving, error):
    address = f"https://api.example.org/bot{BOT_TOKEN}/get?to={PHONE}"
    with pytest.raises(Exception, match="example"), leaving.work():
        raise error(address)
    told = str([(span.status.description, [dict(event.attributes) for event in span.events])
                for span in leaving.all()])
    assert "exception.type" in told
    assert not any(private in told for private in (BOT_TOKEN, PHONE, "api.example.org"))


async def test_the_trace_context_goes_to_our_own_services_only(leaving, server):
    marked = context.attach(baggage.set_baggage("nora.eval.capture", "true"))
    heard = {}
    try:
        with leaving.work():
            async with _any_host(server) as session:
                for host in ("api.example.org", "discord-bridge", "host.docker.internal",
                             "127.0.0.1", "8.8.8.8", "8.8.8.8.example.org"):
                    async with session.get(f"http://{host}:{server.port}/v1/contract") as answer:
                        heard[host] = await answer.json()
    finally:
        context.detach(marked)
    calls = {span.context.span_id for span in leaving.calls()}
    ours = {host: headers["traceparent"] for host, headers in heard.items()
            if "traceparent" in headers}
    assert ours.keys() == {"discord-bridge", "host.docker.internal", "127.0.0.1"}
    assert {int(header.split("-")[2], 16) for header in ours.values()} < calls
    assert not [host for host, headers in heard.items() if "baggage" in headers]


def test_a_process_strangers_call_sends_its_trace_and_joins_none(leaving):
    named = {"traceparent": f"00-{'ab' * 16}-{'cd' * 8}-01"}
    ours, strangers = NoraPropagator(), NoraPropagator(strangers_call=True)
    assert trace.get_current_span(ours.extract(named)).get_span_context().is_valid
    assert not trace.get_current_span(strangers.extract(named)).get_span_context().is_valid
    sent: dict[str, str] = {}
    with leaving.work() as work:
        note_destination(work, SimpleNamespace(url=yarl.URL("http://kratos:4433/sessions")))
        strangers.inject(sent)
    assert sent["traceparent"].split("-")[1] == f"{work.get_span_context().trace_id:032x}"


def test_a_tool_call_to_an_mcp_server_carries_no_trace(leaving):
    with leaving.work() as work:
        assert inject_trace_context({"own": "kept"}) == {"own": "kept"}
        note_destination(work, SimpleNamespace(url=yarl.URL("http://bridge:1/v1/platform/own-accounts")))
        assert "traceparent" in inject_trace_context({})  # a mark is what lets it through
        assert inject_trace_context({}) is None  # and it holds for one request


async def test_a_statement_leaves_with_its_placeholders(leaving, clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.connect() as conn:
            with leaving.work():
                await conn.execute(
                    sa.text(f"SELECT CAST(:said AS text), '{PHONE}', $${WORDS}$$, {ROOM}"),
                    {"said": ACCOUNT})
    finally:
        await engine.dispose()
    spans = leaving.calls()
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
            with pytest.raises(sa.exc.IntegrityError) as raised, leaving.work():
                await conn.execute(add, {"phone": PHONE})
    finally:
        await engine.dispose()
    assert PHONE in str(raised.value.orig.__cause__)  # what the driver, and so its span, is told
    (refused,) = leaving.calls()
    _assert_nothing_private([refused], "INSERT")
    assert not refused.status.is_ok
    assert [dict(event.attributes) for event in refused.events] == [
        {"exception.type": "asyncpg.exceptions.UniqueViolationError"}]


@pytest.mark.parametrize(("statement", "value", "told"), [
    ("INSERT INTO one_phone VALUES (:v)", PHONE,
     'duplicate key value violates unique constraint "one_phone_phone_key"'),
    ("SELECT CAST(:v AS int)", PHONE,
     "invalid input for query argument $1"),
    ("SELECT CAST(CAST(:v AS text) AS uuid)", ACCOUNT,
     "invalid input syntax for type uuid"),
])
@pytest.mark.parametrize("wrapped", [False, True], ids=["itself", "behind-another"])
async def test_noras_span_tells_a_database_error_without_the_value(
    leaving, clean_pg_url, monkeypatch, statement, value, told, wrapped,
):
    monkeypatch.setattr(trace, "get_tracer", leaving.provider.get_tracer)
    engine = create_sql_engine(clean_pg_url)
    expected = RuntimeError if wrapped else sa.exc.DBAPIError
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("CREATE TEMP TABLE one_phone (phone text UNIQUE)"))
            await conn.execute(sa.text("INSERT INTO one_phone VALUES (:v)"), {"v": PHONE})
            with pytest.raises(expected), nora_span("turn"):
                try:
                    await conn.execute(sa.text(statement), {"v": value})
                except sa.exc.DBAPIError as exc:
                    if wrapped:
                        raise RuntimeError(str(exc)) from exc
                    raise
    finally:
        await engine.dispose()
    _assert_nothing_private(leaving.all(), "turn")
    (turn,) = [left for left in leaving.all() if left.name == "turn"]
    (event,) = turn.events
    assert event.attributes["exception.message"].endswith(told)
    assert "exception.type" in event.attributes and not turn.status.is_ok


@pytest.mark.parametrize("wrapped", [False, True], ids=["itself", "behind-another"])
async def test_noras_span_tells_an_address_error_by_its_type(
    leaving, server, redis_client, monkeypatch, wrapped,
):
    monkeypatch.setattr(trace, "get_tracer", leaving.provider.get_tracer)
    address = f"http://api.example.org:{server.port}/bot{BOT_TOKEN}/getMe?circle={PHONE}"

    async def ask_http() -> None:
        async with _any_host(server) as session:
            await session.get(address)

    async def ask_redis() -> None:
        await redis_client.xreadgroup(ACCOUNT, PHONE, {f"nora:{ACCOUNT}": ">"})

    for ask in (ask_http, ask_redis):
        with pytest.raises(Exception, match=r"Synthetic|some\.account"), nora_span("turn"):
            try:
                await ask()
            except Exception as exc:
                if wrapped:
                    raise RuntimeError(str(exc)) from exc
                raise
    _assert_nothing_private(leaving.all(), "turn")
    turns = [left for left in leaving.all() if left.name == "turn"]
    assert [list(event.attributes) for turn in turns for event in turn.events] == [
        ["exception.type"], ["exception.type"]]


async def test_an_error_of_the_database_lists_no_bound_value(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.connect() as conn:
            with pytest.raises(sa.exc.DBAPIError) as refused:
                await conn.execute(sa.text("SELECT CAST(:said AS text), CAST(:n AS text) || 1/0"),
                                   {"said": WORDS, "n": PHONE})
    finally:
        await engine.dispose()
    assert "division by zero" in str(refused.value)
    assert WORDS not in str(refused.value) and PHONE not in str(refused.value)


def test_noras_span_tells_any_other_error_whole(leaving, monkeypatch):
    monkeypatch.setattr(trace, "get_tracer", leaving.provider.get_tracer)
    with pytest.raises(LookupError), nora_span("turn"):
        raise LookupError("no such part: the second")
    (turn,) = leaving.all()
    assert turn.events[0].attributes["exception.message"] == "no such part: the second"
    assert "LookupError" in turn.events[0].attributes["exception.stacktrace"]


async def test_a_redis_command_leaves_without_its_keys_and_arguments(
    leaving, redis_client: aioredis.Redis,
):
    stream = f"nora:{ACCOUNT}:{ROOM}"
    with leaving.work():
        await redis_client.xadd(stream, {"text": WORDS})
        async with redis_client.pipeline() as pipe:
            await pipe.set(PHONE, WORDS).get(PHONE).execute()
        with pytest.raises(aioredis.ResponseError, match=ACCOUNT):
            await redis_client.xreadgroup(ACCOUNT, PHONE, {stream: ">"})
    spans = leaving.calls()
    _assert_nothing_private(spans, "XADD", "SET GET", "XREADGROUP")
    (refused,) = [span for span in spans if not span.status.is_ok]
    assert [set(event.attributes) for event in refused.events] == [{"exception.type"}]


async def test_an_idle_poll_makes_no_span_and_the_same_call_inside_a_turn_makes_one(
    leaving, clean_pg_url, redis_client, server,
):
    engine = create_sql_engine(clean_pg_url)

    async def poll() -> None:
        await redis_client.xread({"idle": "0"}, block=1)
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
        async with aiohttp.ClientSession() as session, session.get(server.make_url("/health")):
            pass

    try:
        await poll()
        assert leaving.all() == ()
        with leaving.work():
            await poll()
    finally:
        await engine.dispose()
    assert {"XREAD", "SELECT", "GET /health"} <= {span.name for span in leaving.calls()}


@pytest.mark.parametrize(("status", "outcome"), [(200, "ok"), (503, "unavailable")])
async def test_a_poll_of_the_presence_service_is_one_trace_that_says_how_it_ended(
    leaving, status, outcome,
):
    async def answer(_: web.Request) -> web.Response:
        return web.json_response({"members": [{"id": "m_one"}], "places": []}, status=status)

    app = web.Application()
    app.router.add_get("/v3/circles/{circle}/{what}", answer)
    async with TestServer(app) as life360:
        base = str(life360.make_url("/v3/circles/")) + "{circle_id}"
        client = Life360Client(
            client_credential="", username="", password="", access_token="synthetic",  # noqa: S106
            members_url=f"{base}/members", places_url=f"{base}/allplaces",
        )
        collector = PresenceCollector(
            client=client, store=AsyncMock(), circles=[CircleSpec("c_one", {})],
            cadence_seconds=60,
        )
        running = asyncio.create_task(collector.run())
        async with asyncio.timeout(10):
            while not [s for s in leaving.all() if s.name == "presence.poll"]:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    (poll,) = [span for span in leaving.all() if span.name == "presence.poll"]
    assert poll.parent is None and poll.attributes["nora.outcome"] == outcome
    assert poll.status.is_ok is (outcome == "ok")
    asked = [span for span in leaving.calls() if span.name == "GET /v3/circles/*/members"]
    assert asked and {span.parent.span_id for span in asked} == {poll.context.span_id}


async def test_a_request_at_the_door_starts_its_trace_even_when_a_poll_made_it(leaving):
    async def answer(_: web.Request) -> web.Response:
        return web.Response()

    app = web.Application()
    app.router.add_get("/memberships", answer)
    instrument_aiohttp_app(app)
    async with (TestServer(app) as door, aiohttp.ClientSession() as session,
                session.get(door.make_url("/memberships"))):
        pass
    (request,) = leaving.all()
    assert request.kind is trace.SpanKind.SERVER and request.parent is None


async def test_a_bridge_traces_only_what_a_caller_it_knows_asks_of_it(leaving):
    credential, recogniser = issue_service_credential()
    theirs = "ab" * 16
    asks = {"traceparent": f"00-{theirs}-{'cd' * 8}-01"}
    part = StandInBridge("discord").part(bridge_services(recogniser))
    async with TestServer(part) as bridge, aiohttp.ClientSession() as session:
        async def _asked(**headers: str) -> int:
            async with session.get(bridge.make_url(f"/v1/platform/operations/{ROOM}"),
                                   headers=headers) as answer:
                return answer.status

        for bearer in ({}, {"Authorization": "Bearer made-up"},
                       {"Authorization": f"Bearer {issue_service_credential()[0]}"}):
            assert await _asked(**asks, **bearer) == 401
        assert await _asked(Authorization=f"Bearer {credential}") == 200  # it names no trace
        assert not leaving.all()
        assert await _asked(**asks, Authorization=f"Bearer {credential}") == 200
    (request,) = leaving.all()
    assert request.name == "GET /v1/platform/operations/{id}"
    assert f"{request.context.trace_id:032x}" == theirs


def test_model_spans_leave_as_they_are(leaving):
    tracer = leaving.provider.get_tracer("strands.telemetry.tracer")
    with tracer.start_as_current_span("chat") as chat:
        chat.set_attribute("gen_ai.input.messages", WORDS)
        chat.add_event("gen_ai.choice", {"message": WORDS})
    (left,) = leaving.all()
    assert left.attributes["gen_ai.input.messages"] == WORDS
    assert left.events[0].attributes == {"message": WORDS}
