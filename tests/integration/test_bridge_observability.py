"""Bridge queue observability — real Postgres, Nora private door intake,
and the disposable collector fixture, read back FROM Jaeger and the synthetic
Langfuse sink.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.api import build_private_door, private_operations
from nora.domain.api import ContractName, ServiceRegistration
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import BRIDGE_EVENT
from nora.obs.metrics import Metrics
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.inspection import QueueInspector
from nora.platform.bridge.intake import IntakeSettings
from nora.web.v1.services import Services, issue_service_credential

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "deploy" / "otel-queue-fixture"
SERVICE = "nora-bridge-observability-test"
JAEGER = "http://localhost:16686"
SINK = "http://localhost:5318"
PLATFORM = "signal"


# ---------------------------------------------------------------------------
# The disposable collector fixture + an OTLP provider under the REAL sampler
# ---------------------------------------------------------------------------

def _http(url: str, data: bytes | None = None,
          ctype: str = "application/json") -> bytes:
    req = urllib.request.Request(  # noqa: S310 — fixture-local URLs only
        url, data=data, headers={"Content-Type": ctype} if data else {})
    return urllib.request.urlopen(req, timeout=5).read()  # noqa: S310 — fixture-local


def _wait_http(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            _http(url)
            return
        except (OSError, ValueError):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)


def _wait_tcp(port: int, timeout: float = 30.0) -> None:
    import socket
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection(("localhost", port), timeout=1):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)


def _compose(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 — a fixed argv, never user input
        ["docker", "compose", "-f", str(FIXTURE / "docker-compose.yml"),
         *args], capture_output=True, text=True)


@pytest.fixture(scope="module")
def otel_stack():
    up = _compose("up", "-d", "--build")
    assert up.returncode == 0, up.stderr
    _wait_http(f"{SINK}/healthz")
    _wait_http(f"{JAEGER}/")
    _wait_tcp(4318)
    yield
    _compose("down", "-v")


@pytest.fixture
def otlp(otel_stack, monkeypatch, request):
    """A provider exporting to the fixture under `build_sampler()` — the
    production rule, never AlwaysOn (tests/conftest.py's exported_spans
    docstring is why)."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter,
    )
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    from nora.obs import tracing as _tracing

    provider = TracerProvider(
        sampler=_tracing.build_sampler(),
        resource=Resource.create({"service.name": SERVICE}))
    request.addfinalizer(provider.shutdown)
    provider.add_span_processor(SimpleSpanProcessor(
        OTLPSpanExporter(endpoint="http://localhost:4318/v1/traces")))
    monkeypatch.setattr(_tracing.trace, "get_tracer", provider.get_tracer)
    return provider


def _jaeger_trace(trace_id: str, timeout: float = 15.0, *, spans: int = 1) -> dict:
    """One trace from Jaeger's own API, once so many spans are in: they come in batches."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            data = json.loads(
                _http(f"{JAEGER}/api/traces/{trace_id}"))["data"]
            if data and len(data[0]["spans"]) >= spans:
                return data[0]
        except (OSError, ValueError, KeyError):
            pass
        if time.monotonic() > deadline:
            raise AssertionError(f"trace {trace_id} not in Jaeger with {spans} span(s)")
        time.sleep(0.3)


def _sink_spans() -> list[dict]:
    return json.loads(_http(f"{SINK}/spans"))["spans"]


def _trace_id_of(span) -> str:
    return f"{span.get_span_context().trace_id:032x}"


# ---------------------------------------------------------------------------
# The durable side — real Postgres
# ---------------------------------------------------------------------------

_BRIDGE_DDL = """
CREATE TABLE IF NOT EXISTS bridge_work (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    event_id TEXT,
    kind TEXT NOT NULL,
    ordinal INTEGER NOT NULL DEFAULT 0,
    platform TEXT NOT NULL,
    account_key TEXT NOT NULL DEFAULT 'synthetic',
    conversation_id TEXT NOT NULL DEFAULT 'synthetic',
    due_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    state TEXT NOT NULL DEFAULT 'pending',
    generation INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    result JSONB,
    lease_owner TEXT,
    leased_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS bridge_action (
    action_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    account_key TEXT NOT NULL DEFAULT 'synthetic',
    owner_kind TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    owner_generation INTEGER,
    op TEXT NOT NULL,
    request JSONB NOT NULL DEFAULT '{}'::jsonb,
    request_hash TEXT NOT NULL DEFAULT 'synthetic',
    state TEXT NOT NULL DEFAULT 'prepared',
    platform_ref TEXT,
    platform_ms BIGINT,
    error JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ
);
"""


@pytest.fixture
async def engine(clean_pg_url):
    from sqlalchemy.ext.asyncio import create_async_engine
    eng = create_async_engine(clean_pg_url)
    async with eng.begin() as conn:
        for stmt in _BRIDGE_DDL.strip().split(";\n"):
            if stmt.strip():
                await conn.execute(sa.text(stmt))
    yield eng
    await eng.dispose()


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _insert_work(engine, *, platform=PLATFORM, kind="turn",
                       state="running", generation=0, due_ms_offset=0):
    async with engine.begin() as conn:
        row = (await conn.execute(sa.text(
            "INSERT INTO bridge_work (platform, kind, state, generation,"
            " ordinal, account_key, conversation_id, payload, due_at)"
            " VALUES (:p, :k, :s, :g, 0, 'synthetic', 'synthetic',"
            " '{}'::jsonb,"
            " now() + CAST(:d AS double precision) * interval '1 millisecond')"
            " RETURNING id"),
            {"p": platform, "k": kind, "s": state, "g": generation,
             "d": due_ms_offset})).one()
    return int(row[0])


# Capture → attempt A → reclaim B → deliver, read back as one trace from Jaeger.

class TestLinkedLifecycle:
    async def test_capture_reclaim_deliver_exports_one_trace(self, otlp, engine):
        metrics, queued_ms = Metrics(), _now_ms()
        with bt.producer_span(PLATFORM, event_id="ev-t1") as carrier:
            envelope = {"id": "ev-t1", "trace": dict(carrier)}
        bt.lifecycle(metrics, "enqueued", platform=PLATFORM, event_id="ev-t1", queued_ms=queued_ms)
        producer_ctx = bt.remote_context(carrier["traceparent"], carrier.get("tracestate"))
        producer_trace = carrier["traceparent"].split("-")[1]
        producer_back = bt.remote_context(
            envelope["trace"]["traceparent"], envelope["trace"].get("tracestate"))
        assert producer_back is not None and producer_back.trace_id == producer_ctx.trace_id

        # Attempt A registers durable work and persists its span ref BEFORE running.
        work_id = await _insert_work(engine, state="running", generation=1)
        with bt.attempt_span(
            platform=PLATFORM, work_kind="turn", event_id="ev-t1",
            attempt_id=bt.attempt_identity(work_id, 1), generation=1,
            producer=producer_back, previous_attempt=None,
            queue_wait_ms=_now_ms() - queued_ms,
        ) as sp_a:
            rec_a = bt.attempt_record(
                generation=1, attempt_id=bt.attempt_identity(work_id, 1),
                ref=bt.span_ref(sp_a), started_ms=_now_ms())
            assert await bt.record_attempt_started(
                engine, work_id=work_id, generation=1, record=rec_a) == "written"
        attempt_a_trace = _trace_id_of(sp_a)
        bt.lifecycle(metrics, "attempt_started", platform=PLATFORM, event_id="ev-t1",
                     attempt_id=bt.attempt_identity(work_id, 1), ordinal=1)

        async with engine.connect() as conn:
            result = (await conn.execute(sa.text(
                "SELECT result FROM bridge_work WHERE id = :i"), {"i": work_id})).scalar_one()
        prev = bt.last_attempt(result)
        assert prev and prev["attempt_id"] == f"w-{work_id}:1"

        # Reclaim to B under bumped generation fence.
        await _bump_generation(engine, work_id=work_id, generation=2)
        with bt.attempt_span(
            platform=PLATFORM, work_kind="turn", event_id="ev-t1",
            attempt_id=bt.attempt_identity(work_id, 2), generation=2,
            producer=producer_back, previous_attempt=bt.attempt_link(prev),
            queue_wait_ms=_now_ms() - queued_ms,
        ) as sp_b:
            rec_b = bt.attempt_record(
                generation=2, attempt_id=bt.attempt_identity(work_id, 2),
                ref=bt.span_ref(sp_b), started_ms=_now_ms())
            assert await bt.record_attempt_started(
                engine, work_id=work_id, generation=2, record=rec_b) == "written"
            with bt.operation_span("deliver", platform=PLATFORM, action_id="act-t1",
                                   event_id="ev-t1"):
                bt.lifecycle(metrics, "delivery_started", platform=PLATFORM,
                             event_id="ev-t1", action_id="act-t1")
                bt.lifecycle(metrics, "delivery_confirmed", platform=PLATFORM,
                             event_id="ev-t1", action_id="act-t1")
                bt.action_metrics(metrics, platform=PLATFORM, op="message_send",
                                  outcome="confirmed")
            finished = bt.attempt_finished_fields(
                2, record=rec_b, outcome="done", finished_ms=_now_ms())
            async with engine.begin() as conn:
                res = await conn.execute(sa.text(
                    "UPDATE bridge_work SET state='done', result = result || CAST(:p AS jsonb),"
                    " completed_at = now(), updated_at = now()"
                    " WHERE id = :i AND generation = 2"),
                    {"p": json.dumps(finished), "i": work_id})
                assert res.rowcount == 1
            bt.attempt_metrics(metrics, platform=PLATFORM, kind="turn", outcome="done",
                               duration_ms=12.0)
            bt.observe_queue_wait(metrics, platform=PLATFORM, wait_ms=_now_ms() - queued_ms)
            bt.lifecycle(metrics, "completed", platform=PLATFORM, event_id="ev-t1",
                         attempt_id=bt.attempt_identity(work_id, 2))
        otlp.force_flush()

        assert {attempt_a_trace, _trace_id_of(sp_b)} == {producer_trace}
        by_id = {s["spanID"]: s for s in _jaeger_trace(producer_trace, spans=4)["spans"]}

        def above(span):
            return next((r["spanID"] for r in span["references"]
                         if r["refType"] == "CHILD_OF"), None)

        first, second = (f"{ctx.get_span_context().span_id:016x}" for ctx in (sp_a, sp_b))
        captured = f"{producer_ctx.span_id:016x}"
        assert above(by_id[captured]) is None
        assert above(by_id[first]) == above(by_id[second]) == captured
        assert ("FOLLOWS_FROM", first) in {
            (r["refType"], r["spanID"]) for r in by_id[second]["references"]}
        assert "queue.deliver" in {
            span["operationName"] for span in by_id.values() if above(span) == second}
        tags = {t["key"]: t["value"] for t in by_id[second]["tags"]}
        assert tags["nora.bridge.attempt_id"] == f"w-{work_id}:2"
        assert tags["nora.bridge.generation"] == 2
        assert tags["nora.bridge.event_id"] == "ev-t1"
        assert tags["nora.bridge.queue_wait_ms"] >= 0
        for s in by_id.values():
            for t in s["tags"]:
                assert t["key"].startswith(("nora.", "otel.", "span.", "internal.")), t["key"]
                assert "synthetic-sender" not in str(t["value"])

    async def test_generation_trace_is_sink_positive_control_and_queue_is_not(
            self, otlp):
        """The Langfuse leg: a generation's WHOLE trace is kept (tail
        sampling), a queue-only trace never arrives."""
        _http(f"{SINK}/reset", data=b"{}")
        from opentelemetry import trace as _trace
        from opentelemetry.context import Context, attach, detach
        t = _trace.get_tracer("nora")
        # a generation root with a chat child — the sink's positive control
        root = t.start_span("engagement.turn",
                            attributes={"nora.trace_kind": "generation",
                                        "nora.bridge.event_id": "ev-ctl"})
        token = attach(_trace.set_span_in_context(root, Context()))
        try:
            chat = t.start_span(
                "chat", attributes={"gen_ai.operation.name": "chat"})
            chat.end()
        finally:
            detach(token)
        root.end()
        # a queue-only trace in the same flush — must NOT reach the sink
        with bt.producer_span(PLATFORM, event_id="ev-q"):
            pass
        with bt.operation_span("ack", platform=PLATFORM):
            pass
        otlp.force_flush()

        deadline = time.monotonic() + 15  # decision_wait is 2s; batch is 200ms
        spans = []
        while time.monotonic() < deadline:
            spans = _sink_spans()
            if any(s["name"] == "chat" for s in spans):
                break
            await asyncio.sleep(0.4)
        names = {s["name"] for s in spans}
        assert "chat" in names                    # positive control DID land
        assert "engagement.turn" in names         # the whole trace is kept
        assert "queue.capture" not in names
        assert "queue.ack" not in names           # queue-only: absent
        # and the chat span the sink kept is exactly what Jaeger's filter
        # dropped — the routing asymmetry, read from both stores
        gen_trace_id = f"{root.get_span_context().trace_id:032x}"
        jnames = {s["operationName"]
                  for s in _jaeger_trace(gen_trace_id)["spans"]}
        assert "engagement.turn" in jnames and "chat" not in jnames

    async def test_queue_exclusion_beats_a_gen_ai_attribute(self, otlp):
        """The explicit kind filter runs BEFORE the tail policy: a queue
        root that somehow carries a model-looking `gen_ai` attribute still
        cannot reach Langfuse. Without the filter, the tail policy's
        string_attribute match would have kept the whole trace."""
        _http(f"{SINK}/reset", data=b"{}")
        from opentelemetry import trace as _trace
        from opentelemetry.context import Context, attach, detach
        t = _trace.get_tracer("nora")
        # positive control — a real generation trace lands
        root = t.start_span("engagement.turn",
                            attributes={"nora.trace_kind": "generation"})
        token = attach(_trace.set_span_in_context(root, Context()))
        try:
            chat = t.start_span(
                "chat", attributes={"gen_ai.operation.name": "chat"})
            chat.end()
        finally:
            detach(token)
        root.end()
        # the spoof: a queue root carrying a model attribute — `invoke_agent`
        # is tail-sampled but NOT Jaeger-filtered, so it's the sharpest probe:
        # without the kind filter this exact span would reach Langfuse AND
        # Jaeger. Set directly (the helper's allowlist would never pass it —
        # the collector must not trust span contents to carry kind truth).
        with bt.operation_span("ack", platform=PLATFORM,
                               event_id="ev-spoof") as sp:
            sp.set_attribute("gen_ai.operation.name", "invoke_agent")
        ack_trace = _trace_id_of(sp)
        otlp.force_flush()

        deadline = time.monotonic() + 15
        spans = []
        while time.monotonic() < deadline:
            spans = _sink_spans()
            if any(s["name"] == "chat" for s in spans):
                break
            await asyncio.sleep(0.4)
        names = {s["name"] for s in spans}
        assert "chat" in names              # positive control DID land
        assert "queue.ack" not in names     # the spoof stayed out
        # Jaeger's leg has no queue exclusion (and `invoke_agent` is not the
        # `chat` it drops) — the span IS there
        assert _jaeger_trace(ack_trace)["spans"][0][
            "operationName"] == "queue.ack"

    async def test_poll_roots_reach_the_transitional_collector(self, otlp):
        """ADR 0034 exports every root; retention belongs to the collector.
        This transitional Jaeger leg retains them; Langfuse's model
        policy still excludes it. SigNoz retention has its own fixture."""
        _http(f"{SINK}/reset", data=b"{}")
        from opentelemetry import trace as _trace
        from opentelemetry.context import Context

        from nora.obs.tracing import TRACE_KIND
        t = _trace.get_tracer("nora")
        sp = t.start_span("poll.probe", context=Context(),
                          attributes={TRACE_KIND: "poll"})
        sp.end()
        tid = f"{sp.get_span_context().trace_id:032x}"
        with bt.operation_span("ack", platform=PLATFORM) as qsp:
            pass
        otlp.force_flush()
        assert _jaeger_trace(_trace_id_of(qsp))["spans"][0][
            "operationName"] == "queue.ack"
        assert _jaeger_trace(tid)["spans"][0]["operationName"] == "poll.probe"
        await asyncio.sleep(2)
        assert all(s["name"] != "poll.probe" for s in _sink_spans())

    async def test_sanitized_error_exports_type_only_to_jaeger(self, otlp):
        planted = "s3cr3t-probe-value"
        with pytest.raises(RuntimeError), bt.attempt_span(
            platform=PLATFORM, work_kind="turn", event_id="ev-sec",
            attempt_id="w-sec:1", generation=1,
            producer=None, previous_attempt=None,
        ) as sp:
            raise RuntimeError(
                f"intake auth {planted} https://u:p@internal/path "
                "sender +15550100 body='hi there'")
        tid = _trace_id_of(sp)
        otlp.force_flush()
        s = _jaeger_trace(tid)["spans"][0]
        blob = json.dumps(s)
        assert planted not in blob and "15550100" not in blob
        assert "hi there" not in blob and "u:p@internal" not in blob
        # the failure is visible — as a TYPE, never as content
        assert any(entry["fields"] and "RuntimeError" in json.dumps(entry)
                   for entry in s["logs"])


async def _bump_generation(engine, *, work_id: int, generation: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE bridge_work SET generation = :g, attempts = :g,"
            " updated_at = now() WHERE id = :i"),
            {"g": generation, "i": work_id})


# ---------------------------------------------------------------------------
# Inspection: Postgres depth, nothing_found vs unavailable
# ---------------------------------------------------------------------------

class TestInspection:
    async def test_db_depth_deferred_retained_uncertain(self, engine):
        for state, offset in (("pending", -50), ("retryable_failure", 30_000),
                              ("failed_retained", 0), ("done", 0),
                              ("uncertain", 0)):
            await _insert_work(engine, state=state,
                               due_ms_offset=offset)
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO bridge_action (action_id, platform, account_key,"
                " owner_kind, owner_id, op, request, request_hash, state)"
                " VALUES ('act-u1', :p, 'synthetic', 'work', 'w-x',"
                " 'message_send', '{}'::jsonb, 'h-u1', 'uncertain')"),
                {"p": PLATFORM})
        metrics = Metrics()
        insp = QueueInspector(engine=engine, metrics=metrics)
        snap = await insp.inspect(PLATFORM)
        assert snap.status == "ok"
        assert snap.deferred == {"pending": 1, "retryable_failure": 1}
        assert snap.retained == {"failed_retained": 1, "uncertain": 1}
        assert snap.uncertain_actions == 1
        assert snap.oldest_due_seconds is not None \
            and snap.oldest_due_seconds >= 0
        assert metrics.get("nora_bridge_deferred_work_entries",
                           platform=PLATFORM, state="pending") == 1
        assert metrics.get("nora_bridge_retained_actions",
                           platform=PLATFORM, state="uncertain") == 1

        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE bridge_work SET state='done' WHERE platform=:p"),
                {"p": PLATFORM})
            await conn.execute(sa.text(
                "UPDATE bridge_action SET state='confirmed' WHERE platform=:p"),
                {"p": PLATFORM})
        empty = await insp.inspect(PLATFORM)
        assert empty.status == "nothing_found"
        assert metrics.get("nora_bridge_deferred_work_entries",
                           platform=PLATFORM, state="pending") == 0
        assert metrics.get("nora_bridge_retained_work_entries",
                           platform=PLATFORM, state="failed_retained") == 0
        assert metrics.get("nora_bridge_retained_actions",
                           platform=PLATFORM, state="uncertain") == 0

    async def test_db_failure_marks_unavailable_not_empty(self, clean_pg_url):
        bad = create_async_engine(
            clean_pg_url.replace("/t_", "/db_that_does_not_exist_"))
        metrics = Metrics()
        insp = QueueInspector(engine=bad, metrics=metrics)
        snap = await insp.inspect(PLATFORM)
        assert snap.status == "unavailable"
        assert snap.db_status == "unavailable"
        assert snap.deferred == {}
        assert metrics.get("nora_bridge_inspections_total",
                           platform=PLATFORM, result="unavailable") == 1
        await bad.dispose()

    async def test_nothing_found_is_a_checked_empty(self, engine):
        # every obligation absent — checked-empty, not "we didn't look"
        insp = QueueInspector(engine=engine)
        snap = await insp.inspect(PLATFORM)
        assert snap.status == "nothing_found"
        assert snap.db_status == "ok"
        # positive control: a lone uncertain ACTION is an obligation — not
        # nothing — even with no work rows
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO bridge_action (action_id, platform, account_key,"
                " owner_kind, owner_id, op, request, request_hash, state)"
                " VALUES ('act-nf', :p, 'synthetic', 'work', 'w-x',"
                " 'message_send', '{}'::jsonb, 'h-nf', 'uncertain')"),
                {"p": PLATFORM})
        snap = await insp.inspect(PLATFORM)
        assert snap.status == "ok"
        assert snap.uncertain_actions == 1


# ---------------------------------------------------------------------------
# Durable attempt record — the receipt truth under the generation fence
# ---------------------------------------------------------------------------

class TestAttemptRecordDurable:
    async def test_record_survives_and_stale_writes_are_fenced(self, engine):
        work_id = await _insert_work(engine, state="running", generation=1)
        rec = {"generation": 1, "attempt_id": bt.attempt_identity(work_id, 1),
               "trace_id": "ab" * 16, "span_id": "cd" * 8,
               "traceparent": f"00-{'ab'*16}-{'cd'*8}-01",
               "started_ms": _now_ms()}
        assert await bt.record_attempt_started(
            engine, work_id=work_id, generation=1, record=rec) == "written"
        # the stale generation loses the fence — a dead attempt can't
        # overwrite the live one's link target. `fenced` is NOT
        # `unavailable`: the fence answered, telemetry itself is fine
        stale = dict(rec, span_id="ee" * 8)
        assert await bt.record_attempt_started(
            engine, work_id=work_id, generation=0,
            record=stale) == "fenced"
        async with engine.connect() as conn:
            result = (await conn.execute(sa.text(
                "SELECT result FROM bridge_work WHERE id = :i"),
                {"i": work_id})).scalar_one()
        assert bt.last_attempt(result)["attempt_id"] == rec["attempt_id"]
        assert bt.attempt_link(bt.last_attempt(result)) is not None

    async def test_finished_attempt_reads_back_for_the_next_link(
            self, engine):
        work_id = await _insert_work(engine, state="running", generation=1)
        rec = bt.attempt_record(
            generation=1, attempt_id=bt.attempt_identity(work_id, 1),
            ref={"trace_id": "ff" * 16, "span_id": "11" * 8,
                 "traceparent": f"00-{'ff'*16}-{'11'*8}-01"},
            started_ms=_now_ms())
        assert await bt.record_attempt_started(
            engine, work_id=work_id, generation=1, record=rec) == "written"
        fields = bt.attempt_finished_fields(
            1, record=rec, outcome="failed_retained",
            finished_ms=_now_ms(), reason="retained")
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE bridge_work SET state='failed_retained',"
                " result = result || CAST(:p AS jsonb) WHERE id = :i"),
                {"p": json.dumps(fields), "i": work_id})
            result = (await conn.execute(sa.text(
                "SELECT result FROM bridge_work WHERE id = :i"),
                {"i": work_id})).scalar_one()
        last = bt.last_attempt(result)
        assert last["outcome"] == "failed_retained"
        assert result["telemetry_attempt_1"]["finished_ms"] is not None


# ---------------------------------------------------------------------------
# Collector outage — telemetry must never be load-bearing
# ---------------------------------------------------------------------------

class TestCollectorOutage:
    async def test_queue_work_completes_with_the_collector_down(
            self, otel_stack, otlp):
        """The exporter's POST fails, the spans drop, the work does not
        notice — the whole point of helpers that never raise. Then the
        collector comes back and export resumes (positive control that the
        outage, not the code, was the gap)."""
        stopped = _compose("stop", "collector")
        assert stopped.returncode == 0
        try:
            with bt.producer_span(PLATFORM, event_id="ev-outage") as carrier:
                pass
            with bt.attempt_span(
                platform=PLATFORM, work_kind="turn", event_id="ev-outage",
                attempt_id="w-out:1", generation=1,
                producer=bt.remote_context(carrier.get("traceparent")),
                previous_attempt=None,
            ):
                pass
            metrics = Metrics()
            bt.lifecycle(metrics, "enqueued", platform=PLATFORM,
                         event_id="ev-outage")
            otlp.force_flush()          # export fails here — silently
        finally:
            started = _compose("start", "collector")
            assert started.returncode == 0
            _wait_tcp(4318)
        # export resumes: a fresh queue root lands in Jaeger
        with bt.operation_span("ack", platform=PLATFORM,
                               event_id="ev-after") as sp:
            pass
        otlp.force_flush()
        s = _jaeger_trace(_trace_id_of(sp))["spans"][0]
        assert s["operationName"] == "queue.ack"


# ---------------------------------------------------------------------------
# Review finding 6's REAL seam: capture → journal → publish at the bridge,
# with the production producer and client — not the lifecycle primitives.
# ---------------------------------------------------------------------------

_GID, _CID, _MID, _UID = 91111, 92222, 93333, 94444
CONV_ROOM = f"{_GID}/{_CID}"


def _obs_client():
    """The `discord.Client` call shape the capture seam uses — session for
    wire provenance, channel lookup miss, open."""
    from types import SimpleNamespace
    return SimpleNamespace(
        get_channel=lambda channel_id: None,
        is_closed=lambda: False,
        ws=SimpleNamespace(session_id="obs-sess"))


def _obs_message():
    from types import SimpleNamespace
    return SimpleNamespace(
        id=_MID, content="obs hello", attachments=[], stickers=[],
        mentions=[], reference=None, poll=None, message_snapshots=None,
        embeds=[], edited_at=None,
        author=SimpleNamespace(id=_UID, display_name="Obs Alice"),
        channel=SimpleNamespace(id=_CID, parent_id=None),
        guild=SimpleNamespace(id=_GID))


class TestRealCaptureBoundary:
    async def test_capture_freezes_context_then_publishes_in_its_trace(
            self, otlp, clean_pg_url, tmp_path):
        """From `_capture_message` to Nora's private door intake and real Postgres:
        the envelope names the exported capture root, and the publish stands under it."""
        from nora.platform.bridge.envelope import Envelope
        from nora.platform.bridge.journal import Journal
        from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
        from nora.platform.discord.bridge_app import DiscordBridge

        cred, rec = issue_service_credential()
        pg_engine = create_async_engine(clean_pg_url)
        store = SqlBridgeStore(pg_engine)
        reg = ServiceRegistration(
            name="discord-bridge", contracts=frozenset({ContractName.INTAKE}),
            kinds=frozenset({"intake.event"}), sources=frozenset({"discord"}),
            platform_account="discord:obs-acct")
        door = build_private_door(
            routes=(), metrics=Metrics(), token="",
            operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
                store=store))),
            services=Services([(reg, rec)]))
        intake_client = TestClient(TestServer(door))
        await intake_client.start_server()
        journal = Journal(tmp_path / "journal.jsonl")
        metrics = Metrics()
        producer = IntakeSettings(
            str(intake_client.make_url("")).rstrip("/"), cred).producer(tmp_path / "journal.jsonl")
        publisher = JournalPublisher(
            journal=journal, producer=producer, metrics=metrics)
        sink = JournalCaptureSink(
            journal=journal, publisher=publisher, metrics=metrics)
        bridge = DiscordBridge(
            services=Services(), account_key="obs-acct", client=_obs_client(),
            correlation_key=b"\x55" * 32, key_version=1,
            projection=lambda: {"revision": 1, "enabled": True,
                                "rooms": [CONV_ROOM]},
            capture=sink, publisher=publisher, journal=journal)

        task = asyncio.ensure_future(publisher.run())
        try:
            await asyncio.sleep(0.05)  # what the journal holds at the start is a repeat
            await bridge._capture_message(_obs_message())
            rows: list = []
            for _ in range(80):
                async with pg_engine.connect() as conn:
                    rows = (await conn.execute(
                        sa.select(BRIDGE_EVENT.c.payload)
                        .where(BRIDGE_EVENT.c.platform == "discord",
                               BRIDGE_EVENT.c.account_key == "obs-acct")
                    )).scalars().all()
                if rows:
                    break
                await asyncio.sleep(0.25)
        finally:
            publisher.stop()
            await asyncio.wait_for(task, timeout=10)
            await producer.close()
            await intake_client.close()
            await pg_engine.dispose()

        assert len(rows) == 1
        env_back = Envelope.from_fields(rows[0]["envelope"])
        carrier = env_back.trace
        cap_trace_id, cap_span_id = carrier["traceparent"].split("-")[1:3]

        otlp.force_flush()

        # The capture root, read back from the backend by the carrier the
        # JOURNALED envelope froze — context existed before fsync, not minted
        # at publish.
        spans = {s["operationName"]: s for s in _jaeger_trace(cap_trace_id, spans=2)["spans"]}
        cap = spans["queue.capture"]
        assert cap["references"] == []
        assert cap["spanID"] == cap_span_id
        cap_tags = {t["key"]: t["value"] for t in cap["tags"]}
        assert cap_tags["nora.trace_kind"] == "queue"
        assert cap_tags["nora.bridge.kind"] == "message"
        assert "obs hello" not in cap_tags.values()

        assert [(r["refType"], r["spanID"]) for r in spans["queue.enqueue"]["references"]] == [
            ("CHILD_OF", cap["spanID"])]

        # The wired metrics answer at the same boundary.
        assert metrics.get("nora_bridge_queue_events_total",
                           platform="discord", event="captured") == 1
        assert metrics.get("nora_bridge_queue_events_total",
                           platform="discord", event="enqueued") == 1
