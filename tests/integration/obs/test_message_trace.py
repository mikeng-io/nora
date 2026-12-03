"""Redis carries one trace through durable work and the bridge action."""

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession, web
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.bridge_queue import DbSpeakingLocks, StreamReader, WorkRunner
from nora.domain.actions import ActionOwner
from nora.domain.media import MediaRef
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.ingest.comprehension import MediaComprehension
from nora.ingest.stages.stimulus import Wiring
from nora.platform.bridge import service
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint, BridgeMediaSource
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.queue import CONSUMER_GROUP, ensure_group, stream_name
from nora.platform.bridge.service import ActionReply
from nora.platform.discord.bridge_app import DiscordBridge
from nora.platform.instagram.media import InstagramMediaSource
from nora.platform.registry import MediaSourceRegistry
from nora.testing import (
    FakeBlobStore,
    FakeMediaInterpreter,
    FakeMediaObjectStore,
    FakeMediaSource,
    ScriptedTurn,
)
from nora.testing.stimuli import InMemoryStimulusStore
from tests.integration.test_signal_bridge_routes import _envelope, sig_event, wrapper

pytestmark = pytest.mark.integration


def _signal_message(body, *, with_media=False):
    event = sig_event("+852111", body, 2001, group="g1")
    if with_media:
        event["envelope"]["dataMessage"]["attachments"] = [
            {"id": "generated-image", "contentType": "image/png", "filename": "image.png"},
        ]
    return event


class MessagePath:
    def __init__(self, bridge, redis, runner, harness, deliveries, stimuli):
        self.bridge = bridge
        self.redis = redis
        self.runner = runner
        self.store = bridge.store
        self.harness = harness
        self.stream = bridge.cfg.stream
        self.deliveries = deliveries
        self.stimuli = stimuli

    async def capture(self, body, *, with_media=False):
        await self.bridge._handle(_signal_message(body, with_media=with_media))
        (entry,) = self.bridge.journal.recover()
        envelope = Envelope.from_fields(entry["envelope"])
        async with asyncio.timeout(5):
            while not await self.redis.xlen(self.stream):  # noqa: ASYNC110 — read Redis
                await asyncio.sleep(0.01)
        reader = StreamReader(
            platform="signal", account_key=envelope.account_key, redis=self.redis,
            store=self.store,
        )
        reading = asyncio.create_task(reader._read())
        try:
            async with asyncio.timeout(5):
                while await self.store.event(envelope.event_id) is None:  # noqa: ASYNC110
                    await asyncio.sleep(0.01)
        finally:
            reader.stop()
            reading.cancel()
            with suppress(asyncio.CancelledError):
                await reading
        assert (await self.redis.xpending(self.stream, CONSUMER_GROUP))["pending"] == 1
        return envelope

    async def claim(self):
        return await self.store.claim_next(owner="obs-probe", lease_seconds=60)

    async def drain(self):
        kinds = set()
        for _ in range(8):
            work = await self.claim()
            if work is None:
                break
            kinds.add(work.kind)
            await self.runner._execute(work)
        await self.harness.drain()
        assert work is None
        assert (await self.redis.xpending(self.stream, CONSUMER_GROUP))["pending"] == 0
        return kinds


@pytest.fixture
async def message_path(
    tmp_path, clean_pg_url, redis_client, harness_factory, aiohttp_server, instrumented_http,
    exported_spans,
):
    instrumented_http("http://127.0.0.1")
    h = await harness_factory(
        script=[ScriptedTurn(tool_calls=[("send_reply", {"text": "generated reply"})])],
        participation_script=[ScriptedTurn(final_text="")],
    )
    cfg = wrapper.BridgeConfig(
        account_key="signal-trace", token="generated-bridge-token",  # noqa: S106
        signal_http="http://signal.test", signal_account=h.own_account, port=0,
        redis_url="", database_url=clean_pg_url, journal_path=tmp_path / "journal.jsonl",
        attach_dir=tmp_path / "attachments", projection_dir=tmp_path,
        correlation_key=b"generated-correlation-key", key_version=1,
    )
    store = SqlBridgeStore(create_async_engine(clean_pg_url))

    async def rpc(method, params):
        assert method == "getUserStatus" and params == {}
        return {"registered": True}

    cfg.attach_dir.mkdir()
    bridge = wrapper.Bridge(cfg, store=store, redis_client=redis_client, rpc_client=rpc)
    bridge._media_source = FakeMediaSource({"generated-image": b"\x89PNG generated pixels"})
    bridge.load_projection = lambda: {"enabled": True, "rooms": ["g1"], "revision": 1}
    deliveries = []

    async def execute(action):
        if action["op"] == "send":
            deliveries.append(action["request"]["text"])
        else:
            assert action["op"] == "react" and action["request"]["target"]["id"] == "g1"
        return ActionReply("confirmed", platform_ref="123", platform_ms=123)

    bridge._actions._execute = execute
    server = await aiohttp_server(bridge.routes())
    endpoint = BridgeEndpoint(str(server.make_url("")).rstrip("/"), cfg.token)
    adapter = BridgeAdapter("signal", endpoint)
    await ensure_group(redis_client, cfg.stream)
    publisher = asyncio.create_task(bridge.replay_journal())
    ingest = h.handler._dispatcher._ingest
    blobs = FakeBlobStore()
    media_objects = FakeMediaObjectStore()
    ingest._media_sources = MediaSourceRegistry([BridgeMediaSource("signal", endpoint)])
    ingest._blobs = blobs
    ingest._media_store = media_objects
    ingest._comprehension = MediaComprehension(
        blobs=blobs, store=media_objects, interpreter=FakeMediaInterpreter(), memory=h.honcho,
        spawn=ingest._spawn,
    )
    stimuli = InMemoryStimulusStore()
    runner = WorkRunner(
        store=store, redis=redis_client, ingest=ingest, engagement=h._engagement,
        slots=h._engagement._slots, db_locks=DbSpeakingLocks(store),
        adapters={"signal": adapter}, gate=None, instance="obs-probe",
        allowlist=ingest._allowlist, access=ingest._access, participation=h.participation_trigger,
        memory_feed={"memory": h.honcho},
        stimulus=Wiring(stimuli, lambda _platform, _conversation: "room-g1",
                        frozenset({h.own_account}), reply_quiet_seconds=0),
    )
    try:
        yield MessagePath(bridge, redis_client, runner, h, deliveries, stimuli)
    finally:
        bridge.stop_replay()
        await asyncio.wait_for(publisher, timeout=5)
        await adapter.close()
        await store._engine.dispose()


def _ancestor(span, ancestor, spans):
    by_id = {item.context.span_id: item for item in spans}
    while span.parent is not None and span.parent.span_id in by_id:
        if span.parent.span_id == ancestor.context.span_id:
            return True
        span = by_id[span.parent.span_id]
    return False


@pytest.mark.parametrize(
    ("tagged", "with_media"), [(True, False), (False, False), (True, True)],
    ids=["tagged", "participation", "tagged-media"],
)
async def test_capture_to_delivery_is_one_trace(message_path, exported_spans, tagged, with_media):
    body = "nora.000 generated question" if tagged else "generated candidacy"
    await message_path.capture(body, with_media=with_media)
    kinds = await message_path.drain()
    assert kinds == {"ingest", "stimulus", "memory_feed", "turn" if tagged else "participation"}
    assert message_path.deliveries == (["generated reply"] if tagged else [])

    spans = exported_spans.get_finished_spans()
    (root,) = [span for span in spans if span.parent is None]
    assert root.name == f"send {message_path.stream}"
    assert {span.context.trace_id for span in spans} == {root.context.trace_id}
    attempts = {
        span.attributes["nora.bridge.work_kind"]: span for span in spans
        if span.name == f"process {message_path.stream}"
    }
    assert attempts.keys() == kinds
    for kind in kinds - {"ingest"}:
        assert _ancestor(attempts[kind], attempts["ingest"], spans)
    assert any(span.name.startswith("ingest") and _ancestor(span, attempts["ingest"], spans)
               for span in spans)
    if with_media:
        (ingest_media,) = [span for span in spans if span.name == "ingest.media"]
        (comprehend,) = [span for span in spans if span.name == "comprehend"]
        assert comprehend.parent.span_id == ingest_media.context.span_id
    if tagged:
        (turn,) = [span for span in spans if span.name == "engagement.turn"]
        assert _ancestor(turn, attempts["turn"], spans)
        (delivery,) = [
            span for span in spans if span.name == "bridge.deliver"
            and ":send:" in span.attributes["nora.bridge.action_id"]
        ]
        server = next(span for span in spans if span.context.span_id == delivery.parent.span_id)
        assert server.kind == trace.SpanKind.SERVER
        assert _ancestor(server, turn, spans)


@pytest.mark.parametrize(
    "boundary", ["register", "settle", "journal", "http-deliver", "receipt", "signal", "discord"],
)
async def test_bridge_failure_spans_have_safe_error_status(
    boundary, message_path, exported_spans, monkeypatch, tmp_path,
):
    failure = RuntimeError("generated private detail")
    bridge = message_path.bridge
    envelope = replace(_envelope("generated-span-probe", None), account_key=bridge.cfg.account_key)
    send = f"send {message_path.stream}"

    with pytest.raises(RuntimeError, match="generated private detail"):
        if boundary in {"register", "settle"}:
            reader = StreamReader(
                platform="signal", account_key=bridge.cfg.account_key, redis=message_path.redis,
                store=message_path.store,
            )
            expected = {"bridge.register"}
            if boundary == "register":
                monkeypatch.setattr(
                    message_path.store, "register_event", AsyncMock(side_effect=failure),
                )
            else:
                monkeypatch.setattr(
                    message_path.store, "event_open_work", AsyncMock(return_value=False),
                )
                monkeypatch.setattr(message_path.redis, "xack", AsyncMock(side_effect=failure))
                expected.add(f"settle {message_path.stream}")
            await reader._register("1-0", {"e": json.dumps(envelope.to_fields())})
        elif boundary == "journal":
            expected = {send}
            monkeypatch.setattr(bridge._sink, "_append", Mock(side_effect=failure))
            await bridge._sink.capture(envelope)
        elif boundary in {"http-deliver", "receipt"}:
            expected = {"bridge.deliver"}
            actions = bridge._actions
            monkeypatch.setattr(actions, "_execute", AsyncMock(side_effect=failure))
            monkeypatch.setattr(
                message_path.store, "reserve_action", AsyncMock(return_value=("execute", None)),
            )
            request = {"target": {"id": "g1"}}
            if boundary == "http-deliver":
                owner = ActionOwner("work", "generated", 1)
                authorized = SimpleNamespace(ok=True, message_id=None)
                monkeypatch.setattr(service, "validate_owner", AsyncMock(return_value=authorized))
                await actions.run({"action_id": "generated", "owner": owner.to_dict(),
                                   "op": "send", "request": request})
            else:
                await actions.run_owned(
                    action_id="generated", owner=ActionOwner("event_receipt", "generated"),
                    op="react", request=request,
                )
        elif boundary == "signal":
            expected = {send, "bridge.custody"}
            monkeypatch.setattr(bridge, "_custody", AsyncMock(side_effect=failure))
            await bridge._handle(_signal_message("generated", with_media=True))
        else:
            expected = {f"send {stream_name('discord', 'generated')}", "bridge.custody"}
            discord = DiscordBridge(
                api_token="generated", account_key="generated", client=object(),  # noqa: S106
                capture=AsyncMock(), custody_dir=tmp_path,  # no Discord connection
                projection=lambda: {"enabled": True, "rooms": ["g1"]},
            )
            monkeypatch.setattr(discord, "_capture_attachments", AsyncMock(side_effect=failure))
            await discord._journal_and_enqueue(NormalizedMessage(
                platform="discord", conversation_id="g1", conversation_type="group",
                sender_id="generated", sender_name=None, timestamp=1, body="generated", raw={},
            ), None)

    finished = {span.name: span for span in exported_spans.get_finished_spans()}
    assert expected <= finished.keys()
    for name in expected:
        span = finished[name]
        assert span.status.status_code is trace.StatusCode.ERROR
        assert span.attributes["error.type"] == "RuntimeError"
        assert span.status.description is None and not span.events


async def test_a_reclaim_links_its_previous_attempt(message_path, exported_spans, monkeypatch):
    envelope = await message_path.capture("generated reclaim")
    first = await message_path.claim()
    started = asyncio.Event()

    async def interrupted(work, key):
        assert work.id == first.id and key == ("signal", "g1")
        started.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(message_path.runner, "_dispatch", interrupted)
        task = asyncio.create_task(message_path.runner._execute(first))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    second = await message_path.claim()
    assert second.id == first.id and second.generation > first.generation
    await message_path.runner._execute(second)
    await message_path.drain()
    attempts = [
        span for span in exported_spans.get_finished_spans()
        if span.attributes.get("nora.bridge.work_kind") == "ingest"
    ]
    one, two = attempts
    assert one.parent.span_id == two.parent.span_id
    assert one.context.trace_id == two.context.trace_id
    assert [link.context.span_id for link in two.links] == [one.context.span_id]
    assert two.attributes["nora.bridge.event_id"] == envelope.event_id


async def test_no_traceparent_to_a_third_party(
    aiohttp_server, instrumented_http, exported_spans,
):
    requested = {}

    async def receive(req):
        requested[req.path] = req.headers.get("traceparent")
        return web.Response(body=b"generated CDN bytes", content_type="image/png")

    instrumented_http("http://127.0.0.1")
    app = web.Application()
    app.router.add_get("/{path}", receive)
    server = await aiohttp_server(app)
    internal = str(server.make_url("/internal"))
    external = str(server.make_url("/cdn")).replace("127.0.0.1", "localhost")
    media = InstagramMediaSource(attachment_host_suffixes={"localhost"})
    with trace.get_tracer(__name__).start_as_current_span("ingest") as span:
        async with ClientSession() as client, client.get(internal) as response:
            assert response.status == 200
        got = await media.fetch(ref=MediaRef(
            platform_id="generated", fetch_token=f"attachment:{external}",
        ))

    assert got.available and got.data == b"generated CDN bytes"
    assert trace.format_trace_id(span.get_span_context().trace_id) in requested["/internal"]
    assert requested["/cdn"] is None


async def test_collector_down_work_and_ack_still_complete(
    message_path, unused_tcp_port, caplog,
):
    provider = trace.get_tracer_provider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(
        endpoint=f"http://127.0.0.1:{unused_tcp_port}/v1/traces", timeout=0.2,
    )))
    await message_path.capture("nora.000 generated collector outage")
    assert "turn" in await message_path.drain()
    assert message_path.deliveries == ["generated reply"]
    await asyncio.to_thread(provider.force_flush, timeout_millis=3000)
    assert any("Failed to export" in record.message for record in caplog.records)
