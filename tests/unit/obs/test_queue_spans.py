"""Messaging conventions at the Python capture, attempt and ACK boundaries."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

from opentelemetry import trace

from nora.app.bridge_queue import WorkRunner
from nora.platform.bridge.envelope import Envelope
from tests.unit.obs.test_no_scrape_endpoints import _signal_bridge


async def test_queue_spans_use_messaging_semconv(exported_spans, tmp_path, monkeypatch):
    bridge = _signal_bridge(tmp_path, SimpleNamespace(register_script=lambda _: None))
    bridge.load_projection = lambda: {"enabled": True, "rooms": ["g1"], "revision": 1}
    await bridge._handle({
        "envelope": {
            "source": "+00000000001", "timestamp": 1,
            "dataMessage": {"message": "generated", "timestamp": 1,
                            "groupInfo": {"groupId": "g1"}},
        },
    })
    (entry,) = bridge.journal.recover()
    env = Envelope.from_fields(entry["envelope"])
    destination = bridge.cfg.stream
    work = SimpleNamespace(
        id=1, generation=1, attempts=1, platform="signal", event_id=env.event_id,
        account_key=env.account_key, conversation_id="g1", kind="ingest", result={},
        payload={"envelope": env.to_fields(), "stream": destination, "stream_id": "1-0"},
    )
    redis = SimpleNamespace(xack=AsyncMock(return_value=1))
    store = SimpleNamespace(_engine=SimpleNamespace(begin=lambda: nullcontext()))
    runner = WorkRunner(
        store=store, redis=redis, ingest=None, engagement=None, slots=None, db_locks=None,
        adapters={}, gate=None, metrics=None,
    )

    async def dispatch(claimed, key):
        assert claimed is work and key == ("signal", "g1")
        await runner._ack(claimed)

    async def attempt_started(_engine, *, work_id, generation, record):
        assert (work_id, generation) == (1, 1)
        assert record["traceparent"]
        return "written"

    monkeypatch.setattr(runner, "_dispatch", dispatch)
    monkeypatch.setattr("nora.platform.bridge.telemetry.record_attempt_started", attempt_started)
    await runner._execute(work)

    spans = {span.name: span for span in exported_spans.get_finished_spans()}
    for operation, kind in (
        ("send", trace.SpanKind.PRODUCER),
        ("process", trace.SpanKind.CONSUMER),
        ("settle", trace.SpanKind.CLIENT),
    ):
        span = spans[f"{operation} {destination}"]
        assert span.kind == kind
        assert span.attributes["messaging.system"] == "redis"
        assert span.attributes["messaging.operation.type"] == operation
        assert span.attributes["messaging.destination.name"] == destination
    send, process, settle = (spans[f"{op} {destination}"] for op in ("send", "process", "settle"))
    assert process.parent.span_id == send.context.span_id
    assert settle.parent.span_id == process.context.span_id
    redis.xack.assert_awaited_once()
