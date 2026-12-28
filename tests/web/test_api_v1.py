"""Tests for Nora's v1 private API door, contract document, system health read and CLI client."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

import nora.__main__ as main_module
import nora.app.cli as cli_module
from nora.__main__ import build_parser
from nora.app import cli, lifecycle
from nora.app.api import build_private_door, open_private_door, private_routes
from nora.clients import (
    EXIT_NOT_SIGNED_IN,
    EXIT_NOTHING_FOUND,
    EXIT_OK,
    EXIT_UNAVAILABLE,
    EXIT_WRONG_USE,
    run_get,
)
from nora.config import load
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    ServiceRegistration,
)
from nora.domain.ports import AdapterHealth, PlatformIdentity
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import OPERATOR_TOKEN_ENV
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.web.v1 import CollectionRoute, build_contract_document, build_door
from nora.web.v1.services import Services, issue_service_credential

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SCOPE = Scope(kind=ScopeKind.INSTALLATION)
OP_TOKEN = "synthetic-operator-token-001"  # noqa: S105 — synthetic test fixture
BRIDGE_TOKEN = "synthetic-bridge-token-002"  # noqa: S105 — synthetic test fixture
OP_HEADERS = {"Authorization": f"Bearer {OP_TOKEN}"}
SERVICE_TOKEN, RECOGNISER = issue_service_credential()


@dataclass
class _FixedDoctrine:
    sha256: str


class _FixedDoctrineStore:
    def __init__(self, sha256: str | None = "b" * 64) -> None:
        self._sha256 = sha256

    def get(self) -> _FixedDoctrine:
        if self._sha256 is None:
            raise RuntimeError("doctrine missing")
        return _FixedDoctrine(sha256=self._sha256)


class _FixedAdapter:
    def __init__(
        self,
        platform: str,
        *,
        connected: bool,
        degraded: bool = False,
        last_event_age_seconds: float | None = None,
        detail: str = "",
        account: str = "",
    ) -> None:
        self.platform = platform
        self._health = AdapterHealth(
            platform=platform,
            connected=connected,
            last_event_age_seconds=last_event_age_seconds,
            degraded=degraded,
            detail=detail,
        )
        self._account = account

    async def health(self) -> AdapterHealth:
        return self._health

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform=self.platform, primary=self._account)


class _Widget(BaseModel):
    id: str
    label: str
    count: int


def _widget_route() -> CollectionRoute[_Widget]:
    items = (
        _Widget(id="w-1", label="alpha", count=3),
        _Widget(id="w-2", label="beta", count=7),
    )

    async def _list(_req: ReadRequest) -> Read[Page[_Widget]]:
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=items, order="id"),
            observed_at=NOW,
            source="test.widgets",
            scope=SCOPE,
        )

    async def _one(req: ReadRequest) -> Read[_Widget]:
        match = next((item for item in items if item.id == req.item_id), None)
        if match is None:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=NOW,
                source="test.widgets",
                scope=SCOPE,
            )
        return Read(
            outcome=ReadOutcome.OK,
            payload=match,
            observed_at=NOW,
            source="test.widgets",
            scope=SCOPE,
        )

    return CollectionRoute(
        contract=ContractName.FILES,
        collection="widgets",
        stable_name="gadgets", summary="List the widgets.",
        item_type=_Widget,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=_list,
        item_handler=_one,
    )


def _sample_door(
    tmp_path: Path,
    *,
    extra_routes: tuple[CollectionRoute[Any], ...] = (),
) -> tuple[web.Application, Metrics]:
    signal = _FixedAdapter(
        "signal", connected=True, last_event_age_seconds=5.5,
        detail="planted-signal-detail", account="planted-acct-signal",
    )
    discord = _FixedAdapter(
        "discord", connected=False,
        detail="planted-discord-detail", account="planted-acct-discord",
    )
    instagram = _FixedAdapter(
        "instagram",
        connected=False,
        degraded=True,
        detail="planted-ig-detail",
        account="planted-acct-ig",
    )
    registry = AdapterRegistry(
        adapters={"signal": signal, "discord": discord, "instagram": instagram},
        identities={
            "signal": PlatformIdentity(platform="signal", primary="planted-acct-signal"),
            "discord": PlatformIdentity(platform="discord", primary="planted-acct-discord"),
        },
    )
    metrics = Metrics()
    app = build_private_door(
        routes=(*private_routes(SimpleNamespace(
            registry=registry,
            record_store=FakeRecordStore(),
            doctrine_store=_FixedDoctrineStore("c" * 64),
        )), *extra_routes),
        metrics=metrics,
        token=OP_TOKEN,
        services=Services([(ServiceRegistration(
            "bridge", frozenset({ContractName.SYSTEM}), connection="telegram"), RECOGNISER)]),
    )
    return app, metrics


async def test_client_reads_health_over_real_server_without_leaking_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    app, metrics = _sample_door(tmp_path)
    runner = await serve(app, 0, host="127.0.0.1")
    try:
        port = runner.addresses[0][1]
        base_url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv(OPERATOR_TOKEN_ENV, OP_TOKEN)

        parser = build_parser()
        args = parser.parse_args(
            ["--config", str(tmp_path / "missing-config.toml"), "get", "health", "--url", base_url],
        )
        rc = await cli.execute(args)
        captured = capsys.readouterr()
        assert rc == EXIT_OK
        assert "operator credential" in captured.err.lower()
        for expected in (
            "platform.signal",
            "platform.discord",
            "platform.instagram",
            "store",
            "doctrine",
            "unavailable",
            "degraded",
            "5.5",
        ):
            assert expected in captured.out
        for leaked in (
            "planted-acct-signal",
            "planted-acct-discord",
            "planted-acct-ig",
            "planted-signal-detail",
            "planted-discord-detail",
            "planted-ig-detail",
        ):
            assert leaked not in captured.out
            assert leaked not in captured.err

        json_args = parser.parse_args(
            [
                "--config", str(tmp_path / "missing-config.toml"),
                "get", "health", "--json", "--url", base_url,
            ],
        )
        rc_json = await cli.execute(json_args)
        captured_json = capsys.readouterr()
        assert rc_json == EXIT_OK
        payload = json.loads(captured_json.out)
        assert set(payload) == {"outcome", "payload", "when", "from", "scope", "trace"}
        assert payload["outcome"] == "ok"
        assert payload["scope"] == {"kind": "installation"}
        states = {item["id"]: item["state"] for item in payload["payload"]["items"]}
        assert states == {
            "doctrine": "ok",
            "platform.discord": "unavailable",
            "platform.instagram": "degraded",
            "platform.signal": "ok",
            "store": "ok",
        }
        assert "planted-acct" not in captured_json.out
        assert "planted-signal-detail" not in captured_json.out
        assert (
            metrics.get(
                "nora_api_reads_total",
                contract="system", collection="health", outcome="ok",
            )
            == 2.0
        )
    finally:
        await runner.cleanup()


async def test_client_discovers_custom_collection_and_maps_exit_codes(tmp_path: Path) -> None:
    app, metrics = _sample_door(tmp_path, extra_routes=(_widget_route(),))
    runner = await serve(app, 0, host="127.0.0.1")
    try:
        port = runner.addresses[0][1]
        base_url = f"http://127.0.0.1:{port}"

        out_buf, err_buf = io.StringIO(), io.StringIO()
        rc_list = await asyncio.to_thread(
            run_get,
            base_url=base_url, token=OP_TOKEN, collection="gadgets",
            stdout=out_buf, stderr=err_buf,
        )
        assert rc_list == EXIT_OK
        assert "alpha" in out_buf.getvalue()
        assert "beta" in out_buf.getvalue()

        out_one, err_one = io.StringIO(), io.StringIO()
        rc_one = await asyncio.to_thread(
            run_get,
            base_url=base_url, token=OP_TOKEN, collection="gadgets", item_id="w-2",
            stdout=out_one, stderr=err_one,
        )
        assert rc_one == EXIT_OK
        assert "beta" in out_one.getvalue()
        assert "alpha" not in out_one.getvalue()

        out_miss, err_miss = io.StringIO(), io.StringIO()
        rc_miss = await asyncio.to_thread(
            run_get,
            base_url=base_url, token=OP_TOKEN, collection="gadgets", item_id="no-such-id",
            stdout=out_miss, stderr=err_miss,
        )
        assert rc_miss == EXIT_NOTHING_FOUND
        assert out_miss.getvalue() == ""

        for bad in ("http://[::1", "http://127.0.0.1:abc", "http://local host:9110"):
            rc_bad_address = await asyncio.to_thread(
                run_get,
                base_url=bad, token=OP_TOKEN, collection="gadgets",
                stdout=io.StringIO(), stderr=io.StringIO(),
            )
            assert rc_bad_address == EXIT_WRONG_USE, bad

        rc_unknown = await asyncio.to_thread(
            run_get,
            base_url=base_url, token=OP_TOKEN, collection="unknown-col",
            stdout=io.StringIO(), stderr=io.StringIO(),
        )
        assert rc_unknown == EXIT_WRONG_USE

        rc_no_token = await asyncio.to_thread(
            run_get,
            base_url=base_url, token="", collection="health",
            stdout=io.StringIO(), stderr=io.StringIO(),
        )
        assert rc_no_token == EXIT_NOT_SIGNED_IN

        rc_bad_token = await asyncio.to_thread(
            run_get,
            base_url=base_url,
            token="wrong-token",  # noqa: S106 — synthetic wrong-credential test case
            collection="health",
            stdout=io.StringIO(), stderr=io.StringIO(),
        )
        assert rc_bad_token == EXIT_NOT_SIGNED_IN

        assert (
            metrics.get(
                "nora_api_reads_total",
                contract="files",
                collection="widgets",
                outcome="nothing_found",
            )
            == 1.0
        )
    finally:
        await runner.cleanup()


async def test_client_refuses_redirects_and_reports_unreachable_server() -> None:
    stolen_headers: list[str | None] = []

    async def _sink(request: web.Request) -> web.Response:
        stolen_headers.append(request.headers.get("Authorization"))
        return web.json_response({"ok": True})

    sink_app = web.Application()
    sink_app.router.add_get("/target", _sink)
    sink_runner = await serve(sink_app, 0, host="127.0.0.1")

    redir_app = web.Application()
    sink_port = sink_runner.addresses[0][1]

    async def _redirect(_request: web.Request) -> web.Response:
        raise web.HTTPFound(f"http://127.0.0.1:{sink_port}/target")

    redir_app.router.add_get("/v1/contract", _redirect)
    redir_runner = await serve(redir_app, 0, host="127.0.0.1")
    try:
        redir_port = redir_runner.addresses[0][1]
        err = io.StringIO()
        rc = await asyncio.to_thread(
            run_get,
            base_url=f"http://127.0.0.1:{redir_port}",
            token=OP_TOKEN,
            collection="health",
            stdout=io.StringIO(),
            stderr=err,
        )
        assert rc == EXIT_UNAVAILABLE
        assert stolen_headers == []
        assert "redirect" in err.getvalue().lower()
    finally:
        await redir_runner.cleanup()
        await sink_runner.cleanup()

    # Closed port returns EXIT_UNAVAILABLE (3).
    rc_closed = await asyncio.to_thread(
        run_get,
        base_url=f"http://127.0.0.1:{redir_port}",
        token=OP_TOKEN,
        collection="health",
        timeout_seconds=1.0,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    assert rc_closed == EXIT_UNAVAILABLE


@pytest.mark.parametrize("path", ["/v1/system/health", "/v1/unknown/path", "/v1/contract"])
async def test_auth_middleware_enforces_401_and_503_on_every_path(
    aiohttp_client: Any, tmp_path: Path, path: str,
) -> None:
    app, _metrics = _sample_door(tmp_path)
    client = await aiohttp_client(app)

    # No credential, wrong credential, and bridge token all return bare 401.
    bad_headers = (
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Bearer {BRIDGE_TOKEN}"},
    )
    for headers in bad_headers:
        resp = await client.get(path, headers=headers)
        assert resp.status == 401
        assert await resp.json() == {"error": "unauthorized"}

    # An `identify` that raises fails closed as 503 on every path.
    def _boom(_auth: str | None) -> Caller | None:
        raise RuntimeError("credential store offline")

    broken_app = build_door(
        routes=(_widget_route(),),
        identify=_boom,
        record=lambda *_a: None,
        trace_id=lambda: None,
    )
    broken_client = await aiohttp_client(broken_app)
    for asked in (path, "/v1/files/widgets", "/v1/files/widgets/w-1"):
        resp_503 = await broken_client.get(asked, headers=OP_HEADERS)
        assert resp_503.status == 503
        assert await resp_503.json() == {"error": "unavailable"}


async def test_route_excluding_operator_is_indistinguishable_from_unknown_path(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    called = 0

    async def _hidden_list(_req: ReadRequest) -> Read[Page[_Widget]]:
        nonlocal called
        called += 1
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=(), order="id"),
            observed_at=NOW,
            source="test.hidden",
            scope=SCOPE,
        )

    async def _hidden_one(_req: ReadRequest) -> Read[_Widget]:
        nonlocal called
        called += 1
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND,
            payload=None,
            observed_at=NOW,
            source="test.hidden",
            scope=SCOPE,
        )

    hidden = CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="hidden",
        stable_name="hidden", summary="List what nobody may see.",
        item_type=_Widget,
        callers=frozenset(),
        list_handler=_hidden_list,
        item_handler=_hidden_one,
    )
    app, metrics = _sample_door(tmp_path, extra_routes=(hidden,))
    client = await aiohttp_client(app)

    for disallowed_path, unknown_path in (
        ("/v1/management/hidden", "/v1/management/does-not-exist"),
        ("/v1/management/hidden/abc", "/v1/management/does-not-exist/abc"),
    ):
        r_disallowed = await client.get(disallowed_path, headers=OP_HEADERS)
        r_unknown = await client.get(unknown_path, headers=OP_HEADERS)
        assert r_disallowed.status == r_unknown.status == 404
        assert r_disallowed.content_type == r_unknown.content_type
        assert await r_disallowed.text() == await r_unknown.text()

    r_post_disallowed = await client.post("/v1/management/hidden", headers=OP_HEADERS)
    r_post_unknown = await client.post("/v1/management/does-not-exist", headers=OP_HEADERS)
    assert r_post_disallowed.status == r_post_unknown.status == 404
    assert await r_post_disallowed.text() == await r_post_unknown.text()
    assert called == 0
    assert (
        metrics.get("nora_api_reads_total", contract="management", collection="hidden")
        == 0.0
    )


async def test_raising_handler_answers_unavailable_503_without_logging_request_values(
    aiohttp_client: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    async def _fail_list(_req: ReadRequest) -> Read[Page[_Widget]]:
        raise RuntimeError("sensitive-list-detail")

    async def _fail_one(req: ReadRequest) -> Read[_Widget]:
        raise RuntimeError(f"sensitive-{req.item_id}")

    broken = CollectionRoute(
        contract=ContractName.SYSTEM,
        collection="broken",
        stable_name="broken", summary="List what always breaks.",
        item_type=_Widget,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=_fail_list,
        item_handler=_fail_one,
    )
    app, metrics = _sample_door(tmp_path, extra_routes=(broken,))
    client = await aiohttp_client(app)

    with caplog.at_level(logging.ERROR, logger="nora.web.v1"):
        r_list = await client.get("/v1/system/broken", headers=OP_HEADERS)
        r_item = await client.get("/v1/system/broken/req-canary-99", headers=OP_HEADERS)

    for resp in (r_list, r_item):
        assert resp.status == 503
        body = await resp.json()
        assert body["outcome"] == "unavailable"
        assert body["payload"] is None
        assert body["from"]["complete"] is False
        assert body["from"]["failed"] == ["broken"]

    assert "req-canary-99" not in caplog.text
    assert "sensitive-list-detail" not in caplog.text
    assert "sensitive-req-canary-99" not in caplog.text
    assert (
        metrics.get(
            "nora_api_reads_total",
            contract="system",
            collection="broken",
            outcome="unavailable",
        )
        == 2.0
    )


def test_duplicate_stable_name_or_path_refuses_to_build() -> None:
    route_a = _widget_route()
    dup_name = CollectionRoute(
        contract=ContractName.FILES,
        collection="other_widgets",
        stable_name="gadgets", summary="List the other widgets.",
        item_type=_Widget,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=route_a.list_handler,
    )
    dup_path = CollectionRoute(
        contract=ContractName.FILES,
        collection="widgets",
        stable_name="other_name", summary="List the widgets again.",
        item_type=_Widget,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=route_a.list_handler,
    )
    with pytest.raises(ValueError, match="stable name"):
        build_door(
            routes=(route_a, dup_name),
            identify=lambda _a: Caller(kind=CallerKind.OPERATOR),
            record=lambda *_a: None,
            trace_id=lambda: None,
        )
    with pytest.raises(ValueError, match="path"):
        build_door(
            routes=(route_a, dup_path),
            identify=lambda _a: Caller(kind=CallerKind.OPERATOR),
            record=lambda *_a: None,
            trace_id=lambda: None,
        )


def test_two_different_types_under_one_name_refuse_to_build() -> None:
    first = _widget_route()
    other = type("_Widget", (BaseModel,), {"__annotations__": {"id": str}})
    second = CollectionRoute(
        contract=ContractName.GRAPH,
        collection="widgets",
        stable_name="others", summary="List the other widgets.",
        item_type=other,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=first.list_handler,
    )
    with pytest.raises(ValueError, match="two different contract types"):
        build_contract_document((first, second))


async def test_contract_document_matches_router_both_ways_and_every_path_answers(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    app, _metrics = _sample_door(tmp_path)
    client = await aiohttp_client(app)

    resp = await client.get("/v1/contract", headers=OP_HEADERS)
    assert resp.status == 200
    doc = await resp.json()
    assert doc["openapi"] == "3.1.0"

    router_pairs = {
        (route.method.lower(), route.resource.canonical)
        for route in app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    doc_pairs = {
        (method.lower(), path)
        for path, methods in doc["paths"].items()
        for method in methods
    }
    assert doc_pairs == router_pairs
    assert {("get", "/v1/system/health"), ("get", "/v1/system/health/{id}")} <= doc_pairs

    # Every schema ref resolves into components.schemas and carries the three outcomes.
    schemas = doc["components"]["schemas"]
    assert set(schemas["ReadOutcome"]["enum"]) == {"ok", "nothing_found", "unavailable"}

    # The answers given before any read runs are described on every path.
    assert all(
        {"401", "503"} <= set(method["responses"])
        for methods in doc["paths"].values() for method in methods.values()
    )

    # Request every documented path, including one item and a missing item, as each caller it
    # names. To the operator a path for services alone is no path.
    for path, methods in doc["paths"].items():
        concrete = path.replace("{id}", "store")
        callers = methods["get"].get("x-nora-callers", ["operator"])
        hit = await client.get(concrete, headers=OP_HEADERS)
        assert hit.status == (200 if "operator" in callers else 404), path
        if "service" in callers:
            told = await client.get(concrete, headers={"Authorization": f"Bearer {SERVICE_TOKEN}"})
            assert told.status == 200, path
        body = await hit.json()
        if path == "/v1/system/health/{id}":
            assert body["outcome"] == "ok"
            assert (body["payload"]["id"], body["payload"]["state"]) == ("store", "ok")
        elif path == "/v1/system/health":
            assert body["outcome"] == "ok"
            assert len(body["payload"]["items"]) == 5

    missing_item = await client.get("/v1/system/health/no-such-part", headers=OP_HEADERS)
    assert missing_item.status == 200
    missing = await missing_item.json()
    assert (missing["outcome"], missing["payload"]) == ("nothing_found", None)


async def test_private_door_binds_loopback_closes_on_shutdown_and_sets_trace_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    signal = _FixedAdapter("signal", connected=True, last_event_age_seconds=1.0)
    registry = AdapterRegistry(
        adapters={"signal": signal},
        identities={"signal": PlatformIdentity(platform="signal", primary="acct-1")},
    )
    deps = SimpleNamespace(
        registry=registry,
        record_store=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore("d" * 64),
        metrics=Metrics(),
        live_passes=None,
        model_clients=(),
        client=None,
        computer_lifecycle=None,
        bridge_runtime=None,
        background=None,
        subagent_backend=None,
    )

    # Without a recording TracerProvider, `trace` is null.
    noop_provider = trace.NoOpTracerProvider()
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", noop_provider)
    runner = await open_private_door(deps, port=0, token=OP_TOKEN)
    assert runner is not None
    host, port = runner.addresses[0][:2]
    assert host == "127.0.0.1"
    url = f"http://127.0.0.1:{port}/v1/system/health"
    async with (
        aiohttp.ClientSession() as session,
        session.get(url, headers=OP_HEADERS) as resp,
    ):
        assert resp.status == 200
        body = await resp.json()
        assert body["trace"] is None

    await lifecycle.close_dependencies(deps, api_runner=runner)
    with pytest.raises(aiohttp.ClientConnectorError):
        async with (
            aiohttp.ClientSession() as session,
            session.get(url, headers=OP_HEADERS),
        ):
            pass

    # With a real TracerProvider, `trace` is the active 32-hex trace id.
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    traced_runner = await open_private_door(
        deps, port=0, token=OP_TOKEN,
    )
    assert traced_runner is not None
    try:
        traced_port = traced_runner.addresses[0][1]
        traced_url = f"http://127.0.0.1:{traced_port}/v1/system/health"
        async with (
            aiohttp.ClientSession() as session,
            session.get(traced_url, headers=OP_HEADERS) as resp,
        ):
            assert resp.status == 200
            traced_body = await resp.json()
            assert isinstance(traced_body["trace"], str)
            assert re.fullmatch(r"[0-9a-f]{32}", traced_body["trace"])
            assert int(traced_body["trace"], 16) != 0
            span_trace_ids = {
                format(sp.context.trace_id, "032x") for sp in exporter.get_finished_spans()
            }
            assert traced_body["trace"] in span_trace_ids
    finally:
        await lifecycle.close_dependencies(deps, api_runner=traced_runner)
        provider.shutdown()


async def test_nora_starts_without_operator_token_and_opens_no_door(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    deps = SimpleNamespace(
        registry=AdapterRegistry(adapters={}, identities={}),
        record_store=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore(),
        metrics=Metrics(),
    )
    with caplog.at_level(logging.INFO, logger="nora.app.api"):
        runner = await open_private_door(
            deps, port=0, token="",
        )
    assert runner is None
    assert OPERATOR_TOKEN_ENV in caplog.text


async def test_a_taken_port_leaves_the_door_closed_and_nora_running(
    caplog: pytest.LogCaptureFixture,
) -> None:
    deps = SimpleNamespace(
        registry=AdapterRegistry(adapters={}, identities={}),
        record_store=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore(),
        metrics=Metrics(),
        live_passes=None,
    )
    holder = await open_private_door(deps, port=0, token=OP_TOKEN)
    assert holder is not None
    try:
        with caplog.at_level(logging.ERROR, logger="nora.app.api"):
            taken = holder.addresses[0][1]
            assert await open_private_door(deps, port=taken, token=OP_TOKEN) is None
        assert "not opened" in caplog.text
    finally:
        await holder.cleanup()


def test_the_door_uses_the_credential_beside_the_config_it_was_started_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, example_config_path: Path,
) -> None:
    monkeypatch.delenv(OPERATOR_TOKEN_ENV, raising=False)
    (tmp_path / "config.toml").write_text(example_config_path.read_text("utf-8"), "utf-8")
    (tmp_path / "secret.toml").write_text(
        f'[credentials]\n{OPERATOR_TOKEN_ENV} = "{OP_TOKEN}"\n', "utf-8")
    opened: list[tuple[str, str, str]] = []

    async def _open(_deps: Any, *, host: str, token: str, services: Any) -> None:
        opened.append((host, token, repr(services)))

    async def _serve(_app: Any, _port: int) -> None:
        return None

    monkeypatch.setattr(main_module, "open_private_door", _open)
    monkeypatch.setattr(main_module, "serve", _serve)
    cfg = load(tmp_path / "config.toml", require_secrets=False)
    asyncio.run(main_module.App(cfg=cfg, deps=SimpleNamespace())._serve_http(object()))  # type: ignore[arg-type]
    assert opened == [("127.0.0.1", OP_TOKEN, "Services()")]


def test_the_command_finds_the_credential_when_the_config_path_names_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(OPERATOR_TOKEN_ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "secret.toml").write_text(
        f'[credentials]\n{OPERATOR_TOKEN_ENV} = "{OP_TOKEN}"\n', "utf-8")
    assert cli_module._read_operator_token("~/config.toml") == OP_TOKEN
