"""On AWS a process is frozen once it has answered: its spans leave before, signed as its role, to
a stand-in for X-Ray's address. Every key, id and word is generated."""

from __future__ import annotations

import asyncio
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

import aiohttp
import pytest
from aiohttp import web
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from opentelemetry import trace
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from pydantic import ValidationError
from requests import PreparedRequest
from requests.adapters import HTTPAdapter

from nora.app.startup import StartupError
from nora.config import TracingConfig
from nora.obs import bootstrap
from nora.obs.bootstrap import _FrozenBetweenAnswers, start_tracing
from nora.obs.health import serve
from nora.obs.tracing import instrument_aiohttp_app
from tests.fakes import SkippedTime
from tests.integration.test_work_door import make as make
from tests.integration.test_work_door_kinds import model as model
from tests.integration.work_door_world import KEY, message, record

pytestmark = pytest.mark.integration

XRAY = "https://xray.ap-southeast-1.amazonaws.com/v1/traces"
ON_AWS = {"enabled": True, "exporter": "otlp_http", "endpoint": XRAY,
          "aws_log_group": "/nora/spans"}
KEY_ID, SECRET, SESSION = "AKIDGENERATED", "generated-secret", "generated-session"
PLANTED = "Marzipan"


@dataclass
class Store:
    """The trace store: it keeps what arrives, and while `answers` is clear it holds each call."""

    calls: list[tuple[dict[str, str], bytes]] = field(default_factory=list)
    answers: asyncio.Event = field(default_factory=asyncio.Event)

    async def take(self, request: web.Request) -> web.Response:
        self.calls.append((dict(request.headers), await request.read()))
        await self.answers.wait()
        return web.Response()

    @property
    def names(self) -> list[str]:
        return [span.name for _, body in self.calls
                for of in ExportTraceServiceRequest.FromString(body).resource_spans
                for scope in of.scope_spans for span in scope.spans]


@pytest.fixture
async def store(aiohttp_server, monkeypatch):
    """X-Ray's address leads to the stand-in, after the request is signed for the real one."""
    held = Store()
    held.answers.set()
    app = web.Application()
    app.router.add_post("/v1/traces", held.take)
    url = str((await aiohttp_server(app)).make_url("/v1/traces"))
    send = HTTPAdapter.send

    def instead(self, request: PreparedRequest, **how):
        assert request.url == XRAY
        request.url = url
        return send(self, request, **how)

    monkeypatch.setattr(HTTPAdapter, "send", instead)
    for name, value in {
            "AWS_ACCESS_KEY_ID": KEY_ID, "AWS_SECRET_ACCESS_KEY": SECRET,
            "AWS_SESSION_TOKEN": SESSION, "AWS_CONFIG_FILE": "/dev/null",
            "AWS_SHARED_CREDENTIALS_FILE": "/dev/null"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    yield held
    held.answers.set()


@pytest.fixture
def tracing(monkeypatch, registered_trace_providers):
    """The provider a start registers is the process's, as outside a test."""
    register = trace.set_tracer_provider

    def registered(provider) -> None:
        register(provider)
        monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    monkeypatch.setattr(trace, "set_tracer_provider", registered)


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """How long each answer waited for its spans, without the work around it: how fast that goes
    is the runner's."""
    took: list[float] = []
    leave = _FrozenBetweenAnswers.leave

    async def timed(self) -> None:
        began = time.monotonic()
        await leave(self)
        took.append(time.monotonic() - began)

    monkeypatch.setattr(_FrozenBetweenAnswers, "leave", timed)
    return took


def _started(**settings) -> None:
    start_tracing(TracingConfig(**{**ON_AWS, **settings}), service_name="nora",
                  service_version="", environment="", credentials={})


async def _answered(app: web.Application) -> float:
    """Ask `app` once and tell how long its answer took."""
    runner = await serve(app, 0, host="127.0.0.1")
    try:
        async with aiohttp.ClientSession() as http:
            began = time.monotonic()
            async with http.get(f"http://127.0.0.1:{runner.addresses[0][1]}/asked") as resp:
                assert resp.status == 200
            return time.monotonic() - began
    finally:
        await runner.cleanup()


def _app(spans: int = 0) -> web.Application:
    async def asked(_request: web.Request) -> web.Response:
        for _ in range(spans):
            with trace.get_tracer("test").start_as_current_span("generated"):
                pass
        return web.Response()

    app = web.Application()
    app.router.add_get("/asked", asked)
    instrument_aiohttp_app(app)
    return app


async def test_the_spans_are_signed_for_x_ray_and_name_their_log_group(store, tracing):
    _started()
    await _answered(_app())
    [(headers, body)] = store.calls
    assert headers["x-aws-log-group"] == "/nora/spans"
    assert headers["x-aws-log-stream"] == "nora"
    assert headers["X-Amz-Security-Token"] == SESSION
    signed = re.search(r"SignedHeaders=([^,]+)", headers["Authorization"])[1].split(";")
    assert signed == ["content-type", "host", "x-amz-date", "x-amz-security-token",
                      "x-aws-log-group", "x-aws-log-stream"]
    again = AWSRequest("POST", XRAY, data=body, headers={
        name: headers[name] for name in ("Content-Type", "x-aws-log-group", "x-aws-log-stream")})
    signer = SigV4Auth(Credentials(KEY_ID, SECRET, SESSION), "xray", "ap-southeast-1")
    signer.add_auth(again)
    if again.headers["X-Amz-Date"] != headers["X-Amz-Date"]:  # signed in another second
        again.context["timestamp"] = headers["X-Amz-Date"]
        again.headers.replace_header("X-Amz-Date", headers["X-Amz-Date"])
        del again.headers["Authorization"]
        signer._inject_signature_to_request(again, signer.signature(
            signer.string_to_sign(again, signer.canonical_request(again)), again))
    assert again.headers["Authorization"] == headers["Authorization"]
    assert datetime.strptime(headers["X-Amz-Date"], "%Y%m%dT%H%M%SZ")


async def test_a_requests_own_span_has_left_when_its_answer_arrives(store, tracing):
    _started()
    await _answered(_app())
    assert store.names == ["GET /asked"]


async def test_the_spans_of_a_piece_of_work_have_left_when_it_is_answered(
    make, model, store, tracing,
):
    world = make(llm={"base_url": model.url}, obs=_obs())
    async with world.door() as door:
        await record(door.deps.bridge_runtime.store, message(41, f"nora hello {PLANTED}"))
        assert await door.work("room", KEY) == {"state": "done"}
        assert world.bridge.spoken == ["generated reply"]
        assert "engagement" in store.names
        # What the room wrote and what she said stay out: this store is not the operator's own host.
        assert not any(word.encode() in body for _, body in store.calls
                       for word in (PLANTED, "generated reply"))


async def test_a_store_that_does_not_answer_delays_a_piece_of_work_by_its_bound_only(
    make, model, store, tracing, waits,
):
    world = make(llm={"base_url": model.url}, obs=_obs())
    async with world.door() as door:
        await record(door.deps.bridge_runtime.store, message(41, "nora hello"))
        store.answers.clear()
        waits.clear()
        assert await door.work("room", KEY) == {"state": "done"}
        assert store.calls and world.bridge.spoken == ["generated reply"]
        assert len(waits) == 1  # once, before the one answer, while the store still says nothing


async def test_spans_that_never_leave_hold_an_answer_for_one_bound(tracing, monkeypatch):
    """However many calls they take: the sending thread goes on, the answer does not wait."""
    _started()
    provider, gone = trace.get_tracer_provider(), threading.Event()
    monkeypatch.setattr(provider, "force_flush", gone.wait)
    try:
        with SkippedTime() as time_:
            await provider.leave()
        assert time_.passed == bootstrap._EXPORT_SECONDS
    finally:
        gone.set()


async def test_without_a_sign_in_nothing_leaves_and_the_answer_does(store, tracing, monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    _started()
    await _answered(_app())
    assert store.calls == []


async def test_at_home_nothing_is_signed_and_no_answer_waits(aiohttp_server, tracing, monkeypatch):
    held = Store()
    app = web.Application()
    app.router.add_post("/v1/traces", held.take)
    url = str((await aiohttp_server(app)).make_url("/v1/traces"))
    _started(endpoint=url, aws_log_group="")
    assert await _answered(_app()) < 1.0
    assert held.calls == []
    held.answers.set()
    await asyncio.to_thread(trace.get_tracer_provider().force_flush)
    [(headers, _)] = held.calls
    assert held.names == ["GET /asked"]
    assert not [name for name in headers if name.lower().startswith(("x-am", "x-aws", "auth"))]


@pytest.mark.parametrize("wrong", [
    {"endpoint": "https://collector.example/v1/traces"}, {"exporter": "file"},
    {"endpoint": f"{XRAY}.example"}, {"aws_log_group": "a name\nwith a line"}])
def test_a_log_group_goes_with_x_rays_own_address_only(wrong):
    with pytest.raises(ValidationError):
        TracingConfig(**{**ON_AWS, **wrong})


@pytest.mark.parametrize("value", [
    "gen_ai_latest_experimental", "http,gen_ai_latest_experimental,gen_ai_span_attributes_only"])
async def test_a_variable_that_would_let_the_words_out_stops_the_start(make, monkeypatch, value):
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", value)
    with pytest.raises(StartupError, match="OTEL_SEMCONV_STABILITY_OPT_IN"):
        async with make(obs=_obs()).door():
            pass
    assert TracingConfig(**{**ON_AWS, "aws_log_group": ""})  # at home it is the operator's choice


def _obs() -> dict:
    return {"tracing": ON_AWS, "metrics": {"port": 0},
            "logging": {"level": "INFO", "format": "json"}}
