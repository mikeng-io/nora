"""Integration tests: the spans the public door's process sends, read where they would leave, over
real Postgres and the pinned Ory stack."""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.public_door_process import start_tracing
from nora.config import TracingConfig
from nora.domain.api import SESSION_COOKIE_NAME
from nora.obs import bootstrap
from nora.obs.tracing import current_trace_id, instrument_aiohttp_app
from tests.builders import override_config
from tests.hang_guard import ends
from tests.integration.public_door_world import PORTAL_ORIGIN, door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]


@pytest.fixture
def silent_collector() -> Iterator[str]:
    """An address that takes a connection and never answers it."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/v1/traces"


def _traced(cfg: Any, endpoint: str, *, page_visits: bool = False) -> Any:
    return override_config(cfg, {"obs.tracing": TracingConfig(
        enabled=True, exporter="otlp_http", endpoint=endpoint, page_visits=page_visits)})


@pytest.fixture
def left(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    """What the process hands to its exporter, as it leaves."""
    sent = InMemorySpanExporter()
    monkeypatch.setattr(bootstrap, "span_exporter", lambda *_, **__: sent)
    return sent


async def test_each_request_has_one_span_that_says_neither_who_nor_what(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    left: InMemorySpanExporter,
    registered_trace_providers: list[Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _traced(door_config(example_config, tmp_path, ory), "http://127.0.0.1:1/v1/traces")
    start_tracing(cfg)
    (provider,) = registered_trace_providers
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    async with door_world(cfg, clean_pg_url) as world:
        assert provider.force_flush()
        left.clear()
        # The caller names a trace of its own and asks not to be recorded.
        planted = {"User-Agent": "planted-agent", "Host": "planted.example",
                   "traceparent": f"00-{'ab' * 16}-{'cd' * 8}-00", "tracestate": "own=planted"}
        told = {**world.headers, **planted}
        status, found = await world.get(f"/v1/files/documents/{world.document}", headers=told)
        assert status == 200
        assert (await world.get("/v1/files/documents?own=planted", headers=told))[0] == 400
        assert (await world.get("/v1/files/documents", headers=planted))[0] == 401
        assert (await world.get("/v1/nowhere/planted-path", headers=told))[0] == 404
        async with world.http.post(f"{world.base}/v1/files/operations", headers=told,
                                   json={"kind": "planted-kind"}) as refused:
            assert refused.status == 400
        for path in ("/live", "/ready"):
            assert (await world.get(path))[0] == 200
        async with world.http.get(f"{world.base}/v1/changes", headers=told) as stream:
            assert stream.status == 200
    assert provider.force_flush()
    everything = left.get_finished_spans()
    spans = [s for s in everything if s.kind is trace.SpanKind.SERVER]
    calls = [s for s in everything if s.kind is trace.SpanKind.CLIENT]

    assert [(s.name, s.attributes["http.status_code"]) for s in spans] == [
        ("GET /v1/files/documents/{id}", 200), ("GET /v1/files/documents", 400),
        ("GET /v1/files/documents", 401), ("GET", 404), ("POST /v1/files/operations", 400),
        ("GET /v1/changes", 200)]
    assert {s.resource.attributes["service.name"] for s in spans} == {"public-door"}
    assert all(s.parent is None for s in spans)
    # What a request asks of the database and of Ory stands under it, and nothing else is told.
    assert len(calls) == len(everything) - len(spans)
    requests = {s.context.trace_id for s in spans}
    assert {s.context.trace_id for s in calls} <= requests
    assert {"SELECT", "GET /sessions/whoami"} <= {s.name for s in calls}
    assert found["trace"] == f"{spans[0].context.trace_id:032x}"
    said = "".join(s.to_json() for s in everything)
    for secret in ("planted", "ab" * 16, world.person, world.token, str(world.document)):
        assert secret not in said


async def test_a_page_visit_shows_each_request_down_to_the_database_and_to_ory(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    left: InMemorySpanExporter,
    registered_trace_providers: list[Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _traced(door_config(example_config, tmp_path, ory), "http://127.0.0.1:1/v1/traces",
                  page_visits=True)
    start_tracing(cfg)
    (provider,) = registered_trace_providers
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    page, asked = "a1" * 8, "b2" * 8

    async with door_world(cfg, clean_pg_url) as world:
        def sent_by(span: str) -> dict[str, str]:
            return {"Cookie": f"{SESSION_COOKIE_NAME}={world.token}", "Origin": PORTAL_ORIGIN,
                    "Sec-Fetch-Site": "same-origin", "traceparent": f"00-{'ab' * 16}-{span}-01"}

        await world.get("/v1/files/documents", headers=sent_by("c3" * 8))
        assert provider.force_flush()
        left.clear()
        status, found = await world.get(f"/v1/files/documents/{world.document}",
                                        headers=sent_by(asked))
        assert status == 200
        async with world.http.post(
                f"{world.base}/v1/system/page-visits", headers=sent_by(page), json={
                    "page": "/documents/$id", "release": "1.2.3", "span": page,
                    "ended": "settled", "length_seconds": 0.4, "sent_seconds": 0.9,
                    "drawn_seconds": 0.1, "more": 0, "load": None, "requests": [{
                        "span": asked, "method": "GET", "route": "/v1/files/documents/{id}",
                        "start_seconds": 0.1, "answered_seconds": 0.3, "end_seconds": 0.4,
                        "ended": "answered", "status": 200}]}) as told:
            assert told.status == 204
    assert provider.force_flush()

    spans = [s for s in left.get_finished_spans()
             if f"{s.context.trace_id:032x}" == found["trace"]]
    under: dict[int | None, list[Any]] = {}
    for s in spans:
        under.setdefault(s.parent and s.parent.span_id, []).append(s)
    (visit,) = under[None]
    browser, _report = sorted(under[visit.context.span_id], key=lambda s: s.name)
    (door,) = under[browser.context.span_id]
    assert [(s.name, s.resource.attributes["service.name"]) for s in (visit, browser, door)] == [
        ("page /documents/$id", "portal"), ("GET /v1/files/documents/{id}", "portal"),
        ("GET /v1/files/documents/{id}", "public-door")]
    assert (door.attributes["http.route"], door.attributes["http.status_code"]) == (
        "/v1/files/documents/{id}", 200)
    calls = under[door.context.span_id]
    assert "SELECT" in {s.name for s in calls}
    assert any("/sessions/whoami" in str(s.attributes.get("http.url")) for s in calls)
    assert found["trace"] != "ab" * 16
    said = "".join(s.to_json() for s in spans)
    for secret in ("ab" * 16, world.person, world.token, str(world.document)):
        assert secret not in said


def test_an_exceptions_words_do_not_leave(
    example_config: Any, left: InMemorySpanExporter, registered_trace_providers: list[Any],
) -> None:
    start_tracing(_traced(example_config, "http://127.0.0.1:1/v1/traces"))
    (provider,) = registered_trace_providers

    with (pytest.raises(RuntimeError),
          provider.get_tracer("test").start_as_current_span("generated")):
        raise RuntimeError("planted words")

    assert provider.force_flush()
    (sent,) = left.get_finished_spans()
    assert sent.name == "generated" and "planted" not in sent.to_json()
    assert sent.events[0].attributes == {"exception.type": "RuntimeError"}
    assert not sent.status.is_ok


def test_a_collector_that_never_answers_holds_neither_a_span_nor_the_stop(
    example_config: Any, silent_collector: str, registered_trace_providers: list[Any],
) -> None:
    start_tracing(_traced(example_config, silent_collector))
    (provider,) = registered_trace_providers
    tracer = provider.get_tracer("test")
    with ends():  # each 512 of them would wait 2 s, six minutes in all
        for _ in range(100_000):
            with tracer.start_as_current_span("generated"):
                pass

    stop = threading.Thread(target=provider.shutdown, daemon=True)
    stop.start()
    stop.join(18)  # three exports of 2 s; the SDK's own limits come to 30 s

    assert not stop.is_alive()


@pytest.mark.parametrize("tracing", [
    {"exporter": "file", "endpoint": "/generated-secret/nowhere/traces"},
    {"enabled": False, "exporter": "console", "endpoint": ""},
], ids=["an address that cannot be opened", "switched off"])
async def test_without_a_place_to_send_them_the_door_goes_on_and_no_caller_names_its_trace(
    example_config: Any, aiohttp_client: Any, registered_trace_providers: list[Any],
    tracing: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    start_tracing(override_config(example_config, {
        "obs.tracing": TracingConfig(**{"enabled": True, **tracing})}))

    async def trace_named(_request: web.Request) -> web.Response:
        return web.json_response(current_trace_id())

    app = web.Application()
    app.router.add_get("/", trace_named)
    instrument_aiohttp_app(app)
    answer = await (await aiohttp_client(app)).get(
        "/", headers={"traceparent": f"00-{'ab' * 16}-{'cd' * 8}-01"})
    # An earlier test of this process may have left a provider, which names a trace of its own.
    assert (answer.status, await answer.json() == "ab" * 16) == (200, False)
    assert registered_trace_providers == []
    assert "generated-secret" not in caplog.text
