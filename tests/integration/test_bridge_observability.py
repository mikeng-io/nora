"""Bridge inspection and fenced attempt records against Redis and Postgres."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
import sqlalchemy as sa

from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.inspection import CONSUMER_GROUP, QueueInspector
from nora.testing.metrics import metric_readback

PLATFORM = "signal"
STREAM = "nq:in:signal:synthetic-obs-test"

# ---------------------------------------------------------------------------
# The disposable collector fixture + an OTLP provider under the REAL sampler
# ---------------------------------------------------------------------------

def _trace_id_of(span) -> str:
    return f"{span.get_span_context().trace_id:032x}"

# ---------------------------------------------------------------------------
# A minimal RESP client — the redis-py SHAPES on the real wire
# ---------------------------------------------------------------------------

class _RespError(Exception):
    pass


def _enc_cmd(args: list) -> bytes:
    out = [f"*{len(args)}\r\n".encode()]
    for a in args:
        b = a if isinstance(a, bytes) else str(a).encode()
        out += [f"${len(b)}\r\n".encode(), b, b"\r\n"]
    return b"".join(out)


async def _read_reply(reader: asyncio.StreamReader):
    line = await reader.readline()
    tag, rest = line[:1], line[1:-2]
    if tag == b"+":
        return rest
    if tag == b"-":
        raise _RespError(rest.decode())
    if tag == b":":
        return int(rest)
    if tag == b"$":
        n = int(rest)
        if n == -1:
            return None
        return (await reader.readexactly(n + 2))[:-2]
    if tag == b"*":
        n = int(rest)
        return None if n == -1 else [
            await _read_reply(reader) for _ in range(n)]
    raise _RespError(f"unknown reply tag {tag!r}")


def _d(v):
    return v.decode() if isinstance(v, (bytes, bytearray)) else v


def _pairs(raw: list) -> dict:
    """A flat k,v RESP array → a str dict (redis-py's HGETALL/XINFO shape)."""
    it = iter(raw)
    return {_d(k): _d(v) for k, v in zip(it, it, strict=False)}


def _entries(raw: list) -> list[tuple[str, dict]]:
    return [(_d(eid), _pairs(fields)) for eid, fields in raw]


class _MiniRedis:
    """The slice of `redis.asyncio.Redis` the inspector and the lifecycle
    callsites consume — returned in redis-py's response shapes so the injected
    collaborator contract is the real one, exercised on the real wire."""

    def __init__(self, host: str, port: int) -> None:
        self._host, self._port = host, port

    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(
            self._host, self._port)

    async def close(self) -> None:
        self._writer.close()

    async def call(self, *args):
        self._writer.write(_enc_cmd(list(args)))
        await self._writer.drain()
        return await _read_reply(self._reader)

    async def xadd(self, stream: str, fields: dict,
                   entry_id: str = "*") -> str:
        flat = [x for kv in fields.items() for x in kv]
        return _d(await self.call("XADD", stream, entry_id, *flat))

    async def xgroup_create(self, stream: str, group: str,
                            entry_id: str = "0-0") -> None:
        await self.call("XGROUP", "CREATE", stream, group, entry_id)

    async def xreadgroup(self, group: str, consumer: str,
                       streams: dict, count: int = 10,
                       block_ms: int | None = None):
        args = ["XREADGROUP", "GROUP", group, consumer, "COUNT", count]
        if block_ms is not None:
            args += ["BLOCK", block_ms]
        args += ["STREAMS", *streams.keys(), *streams.values()]
        raw = await self.call(*args)
        if not raw:
            return []
        return [(_d(name), _entries(items)) for name, items in raw]

    async def xautoclaim(self, stream: str, group: str, consumer: str,
                         min_idle_ms: int, start: str, count: int = 10):
        raw = await self.call("XAUTOCLAIM", stream, group, consumer,
                              min_idle_ms, start, "COUNT", count)
        next_start = _d(raw[0])
        claimed = _entries(raw[1])
        deleted = [_d(d) for d in (raw[2] or [])] if len(raw) > 2 else []
        return next_start, claimed, deleted

    async def xack(self, stream: str, group: str, *ids: str) -> int:
        return int(await self.call("XACK", stream, group, *ids))

    async def xlen(self, stream: str) -> int:
        return int(await self.call("XLEN", stream))

    async def xrange(self, stream: str, min: str, max: str,
                     count: int | None = None):
        args = ["XRANGE", stream, min, max]
        if count:
            args += ["COUNT", count]
        return _entries(await self.call(*args))

    async def xpending(self, stream: str, group: str) -> dict:
        raw = await self.call("XPENDING", stream, group)
        n, lo, hi, consumers = raw
        return {"pending": int(n),
                "min": _d(lo) if lo else None,
                "max": _d(hi) if hi else None,
                "consumers": [{"name": _d(c[0]), "pending": int(c[1])}
                              for c in (consumers or [])]}

    async def xpending_range(self, stream: str, group: str,
                             min: str = "-", max: str = "+",
                             count: int | None = None) -> list[dict]:
        # the extended form's count is POSITIONAL — `start end count`,
        # there is no COUNT keyword (same shape redis-py emits)
        args = ["XPENDING", stream, group, min, max]
        if count:
            args.append(count)
        raw = await self.call(*args)
        return [{"message_id": _d(r[0]), "consumer": _d(r[1]),
                 "time_since_delivered": int(r[2]),
                 "times_delivered": int(r[3])} for r in raw]

    async def xinfo_groups(self, stream: str) -> list[dict]:
        raw = await self.call("XINFO", "GROUPS", stream)
        return [_pairs(g) for g in raw]

    async def time(self) -> tuple[int, int]:
        secs, micros = await self.call("TIME")
        return int(_d(secs)), int(_d(micros))


class _OneStreamDies(_MiniRedis):
    """The fault injector — ONE named stream fails, the rest behave: this is
    what a `partial` read is made of."""

    def __init__(self, *a, doomed: str, **kw):
        super().__init__(*a, **kw)
        self._doomed = doomed

    async def xinfo_groups(self, stream: str) -> list[dict]:
        if stream == self._doomed:
            raise _RespError("ERR socket closed mid-read")
        return await super().xinfo_groups(stream)


@pytest.fixture(scope="module")
def redis_server():
    """REAL Redis in a container — the same image the sibling compose pins
    (`redis:7.4-alpine`, deploy/docker-compose.yml there)."""
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.waiting_utils import wait_for_logs

    container = (DockerContainer("redis:7.4-alpine")
                 .with_exposed_ports(6379))
    with container:
        wait_for_logs(container, "Ready to accept connections")
        yield (container.get_container_host_ip(),
               int(container.get_exposed_port(6379)))


@pytest.fixture
async def redis_client(redis_server):
    client = _MiniRedis(*redis_server)
    await client.connect()
    yield client
    await client.close()

# ---------------------------------------------------------------------------
# The durable side — real Postgres, the 0141 columns the queries touch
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


# ---------------------------------------------------------------------------
# The lifecycle: app-absent enqueue → attempt A → reclaim B → deliver → ACK,
# read back as SEPARATE linked roots from Jaeger — never from the exporter.
# ---------------------------------------------------------------------------

async def _bump_generation(engine, *, work_id: int, generation: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE bridge_work SET generation = :g, attempts = :g,"
            " updated_at = now() WHERE id = :i"),
            {"g": generation, "i": work_id})


# ---------------------------------------------------------------------------
# Inspection: waiting ≠ XLEN, pending is the PEL, failure is unavailable
# ---------------------------------------------------------------------------

class TestInspection:
    @pytest.mark.parametrize("kind", ["waiting", "pending"])
    async def test_age_gauge_clears_after_a_measured_drain(
            self, redis_client, kind):
        stream = f"nq:in:signal:age-drain-{kind}"
        entry = await redis_client.xadd(stream, {"env": "{}"})
        if kind == "pending":
            await redis_client.xgroup_create(stream, CONSUMER_GROUP)
            await redis_client.xreadgroup(
                CONSUMER_GROUP, "c-1", {stream: ">"}, count=1)
        await asyncio.sleep(0.03)
        metrics = metric_readback()
        inspector = QueueInspector(redis_client, metrics=metrics)
        measured = await inspector.inspect([stream], platform=PLATFORM)
        assert measured.status == "ok"
        metric = f"nora_bridge_queue_{kind}_oldest_seconds"
        assert metrics.get(metric, platform=PLATFORM) > 0
        if kind == "waiting":
            await redis_client.xgroup_create(stream, CONSUMER_GROUP)
            await redis_client.xreadgroup(
                CONSUMER_GROUP, "c-1", {stream: ">"}, count=1)
        await redis_client.xack(stream, CONSUMER_GROUP, entry)
        empty = await inspector.inspect([stream], platform=PLATFORM)
        assert empty.status == "nothing_found"
        assert metrics.get(metric, platform=PLATFORM) == 0

    async def test_waiting_is_never_delivered_not_stream_length(
        self, redis_client, recorded_metrics,
    ):
        stream = "nq:in:signal:obs-inspect"
        for i in range(3):
            await redis_client.xadd(stream, {"env": json.dumps({"i": i})})
        metrics = metric_readback()
        insp = QueueInspector(redis_client, metrics=metrics)

        # the group does not exist yet: every entry waits (not "checked 0
        # with entries present")
        snap = await insp.inspect([stream], platform=PLATFORM)
        assert snap.status == "ok"
        assert snap.waiting_entries == 3 and snap.pending_entries == 0
        assert snap.waiting_oldest_ms is not None

        # consume one: waiting drops, the PEL picks it up — disjoint sets
        await redis_client.xgroup_create(stream, CONSUMER_GROUP)
        got = await redis_client.xreadgroup(
            CONSUMER_GROUP, "c-1", {stream: ">"}, count=1)
        assert len(got[0][1]) == 1
        snap = await insp.inspect([stream], platform=PLATFORM)
        assert snap.waiting_entries == 2 and snap.pending_entries == 1
        assert snap.pending_oldest_ms is not None
        # and the stream LENGTH is 3 — the number XLEN would have told: the
        # assertion exists to prove waiting isn't it.
        assert await redis_client.xlen(stream) == 3

        # ACK it: PEL drains; waiting unchanged
        await redis_client.xack(stream, CONSUMER_GROUP, got[0][1][0][0])
        snap = await insp.inspect([stream], platform=PLATFORM)
        assert snap.waiting_entries == 2 and snap.pending_entries == 0
        # gauges were written for a real read (the positive control for the
        # unavailable test below)
        assert recorded_metrics.get('nora.bridge.queue.waiting.entries',
                           platform=PLATFORM) == 2

    async def test_unavailable_is_not_zero(self, recorded_metrics, redis_server):
        host, port = redis_server
        dead = _MiniRedis(host, port)
        await dead.connect()
        await dead.close()                    # dead wire
        metrics = metric_readback()
        insp = QueueInspector(dead, metrics=metrics)
        snap = await insp.inspect(["nq:in:signal:dead"], platform=PLATFORM)
        assert snap.status == "unavailable"
        assert snap.waiting_entries is None and snap.pending_entries is None
        # a failed read publishes NO backlog sample — and the inspection
        # itself is what got counted
        assert recorded_metrics.get('nora.bridge.inspections',
                           platform=PLATFORM, outcome="unavailable") == 1
        assert recorded_metrics.get('nora.bridge.queue.waiting.entries',
                           platform=PLATFORM) == 0

    async def test_degraded_read_is_unavailable_with_sections_kept(
        self, redis_server, recorded_metrics,
    ):
        """[healthy, failed] must NOT publish a fresh-0 aggregate or the
        healthy half's 1 as the whole — the aggregate is unmeasurable, so
        `unavailable` + `partial`, sections retained, no gauge."""
        host, port = redis_server
        stream_ok, stream_dead = "nq:in:signal:ok", "nq:in:signal:dead"
        client = _OneStreamDies(host, port, doomed=stream_dead)
        await client.connect()
        await client.xadd(stream_ok, {"env": "{}"})
        metrics = metric_readback()
        insp = QueueInspector(client, metrics=metrics)
        snap = await insp.inspect([stream_ok, stream_dead],
                                  platform=PLATFORM)
        assert snap.status == "unavailable"     # not a fourth result
        assert snap.partial is True             # ... but something measured
        assert snap.waiting_entries is None     # no fresh-0 / lower bound
        assert snap.pending_entries is None
        # the section that DID measure stays visible — explicitly, in the
        # per-stream snapshots, never silently summed
        ok_snap = next(s for s in snap.streams if s.stream == stream_ok)
        assert ok_snap.waiting == 1
        assert next(s for s in snap.streams
                    if s.stream == stream_dead).error
        # no aggregate gauge — the counter records the inspection itself
        assert recorded_metrics.get('nora.bridge.queue.waiting.entries',
                           platform=PLATFORM) == 0
        assert recorded_metrics.get('nora.bridge.inspections',
                           platform=PLATFORM, outcome="unavailable") == 1
        await client.close()

    async def test_db_depth_deferred_retained_uncertain(
        self, redis_client, engine, recorded_metrics,
    ):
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
                " 'send_reply', '{}'::jsonb, 'h-u1', 'uncertain')"),
                {"p": PLATFORM})
        metrics = metric_readback()
        insp = QueueInspector(redis_client, engine=engine, metrics=metrics)
        snap = await insp.inspect([], platform=PLATFORM)
        assert snap.status == "ok"
        assert snap.deferred == {"pending": 1, "retryable_failure": 1}
        assert snap.retained == {"failed_retained": 1, "uncertain": 1}
        assert snap.uncertain_actions == 1
        assert snap.oldest_due_seconds is not None \
            and snap.oldest_due_seconds >= 0
        assert recorded_metrics.get('nora.bridge.deferred.work.entries',
                           platform=PLATFORM, state="pending") == 1
        assert recorded_metrics.get('nora.bridge.retained.actions',
                           platform=PLATFORM, state="uncertain") == 1

        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE bridge_work SET state='done' WHERE platform=:p"),
                {"p": PLATFORM})
            await conn.execute(sa.text(
                "UPDATE bridge_action SET state='confirmed' WHERE platform=:p"),
                {"p": PLATFORM})
        empty = await insp.inspect([], platform=PLATFORM)
        assert empty.status == "nothing_found"
        assert recorded_metrics.get('nora.bridge.deferred.work.entries',
                           platform=PLATFORM, state="pending") == 0
        assert recorded_metrics.get('nora.bridge.retained.work.entries',
                           platform=PLATFORM, state="failed_retained") == 0
        assert recorded_metrics.get('nora.bridge.retained.actions',
                           platform=PLATFORM, state="uncertain") == 0

    async def test_db_failure_marks_unavailable_not_empty(
            self, redis_client, clean_pg_url):
        from sqlalchemy.ext.asyncio import create_async_engine
        bad = create_async_engine(
            clean_pg_url.replace("/t_", "/db_that_does_not_exist_"))
        metrics = metric_readback()
        insp = QueueInspector(redis_client, engine=bad, metrics=metrics)
        await redis_client.xadd("nq:in:signal:dbf", {"env": "{}"})
        snap = await insp.inspect(["nq:in:signal:dbf"], platform=PLATFORM)
        assert snap.status == "unavailable"  # can't measure fully
        assert snap.partial is True          # redis section DID measure
        assert snap.db_status == "unavailable"
        assert snap.streams[0].waiting == 1  # retained, not summed
        assert snap.waiting_entries is None
        assert snap.deferred == {}
        await bad.dispose()

    async def test_nothing_found_is_a_checked_empty(self, redis_client,
                                                    engine):
        # every section measured, every obligation absent — checked-empty,
        # not "we didn't look"
        insp = QueueInspector(redis_client, engine=engine)
        snap = await insp.inspect(["nq:in:signal:empty"], platform=PLATFORM)
        assert snap.status == "nothing_found"
        assert snap.db_status == "ok"
        # positive control: a lone uncertain ACTION is an obligation — not
        # nothing — even with empty streams and no work rows
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO bridge_action (action_id, platform, account_key,"
                " owner_kind, owner_id, op, request, request_hash, state)"
                " VALUES ('act-nf', :p, 'synthetic', 'work', 'w-x',"
                " 'send_reply', '{}'::jsonb, 'h-nf', 'uncertain')"),
                {"p": PLATFORM})
        snap = await insp.inspect(["nq:in:signal:empty"], platform=PLATFORM)
        assert snap.status == "ok"
        assert snap.uncertain_actions == 1

    async def test_pending_age_is_delivery_idle_not_enqueue_age(
            self, redis_client):
        """The PEL age is the server's IDLE evidence — time since last
        DELIVERY. An entry enqueued an hour ago and delivered just now is a
        fresh pending; enqueue-age would lie about it by 3.6e6 ms."""
        stream = "nq:in:signal:obs-idle"
        old_id = f"{_now_ms() - 3_600_000}-0"          # an hour-old entry id
        await redis_client.xadd(stream, {"env": "{}"}, entry_id=old_id)
        await redis_client.xgroup_create(stream, CONSUMER_GROUP)
        got = await redis_client.xreadgroup(
            CONSUMER_GROUP, "c-1", {stream: ">"}, count=1)
        assert got[0][1][0][0] == old_id
        insp = QueueInspector(redis_client)

        snap = await insp.inspect([stream], platform=PLATFORM)
        assert snap.pending_entries == 1
        assert snap.pending_oldest_ms is not None
        assert snap.pending_oldest_ms < 60_000   # idle ≈ now, not ~3_600_000

        # idle GROWS while unacked — it tracks the delivery, not the enqueue
        first = snap.pending_oldest_ms
        await asyncio.sleep(0.4)
        snap = await insp.inspect([stream], platform=PLATFORM)
        assert snap.pending_oldest_ms >= first + 250

        # a RECLAIM is a new delivery — the idle clock restarts (the
        # redelivery change the design measures against)
        _n, claimed, _ = await redis_client.xautoclaim(
            stream, CONSUMER_GROUP, "c-2", 0, "0-0", count=1)
        assert claimed
        snap = await insp.inspect([stream], platform=PLATFORM)
        assert snap.pending_oldest_ms < first + 250

    async def test_real_redis_client_shapes_the_contract(
            self, redis_server):
        """The injected-client contract against the REAL `redis.asyncio`
        client — same dict/bytes shapes `_MiniRedis` mirrors, same
        `xpending_range` idle evidence. Runs under `uv run --with redis`;
        skips where redis is not installed."""
        aioredis = pytest.importorskip("redis.asyncio")
        host, port = redis_server
        client = aioredis.Redis(host=host, port=port)
        try:
            stream = "nq:in:signal:obs-real"
            await client.xadd(stream, {"env": "{}"})
            insp = QueueInspector(client)
            snap = await insp.inspect([stream], platform=PLATFORM)
            assert snap.status == "ok" and snap.waiting_entries == 1

            await client.xgroup_create(stream, CONSUMER_GROUP, id="0")
            got = await client.xreadgroup(CONSUMER_GROUP, "c-1",
                                          {stream: ">"}, count=1)
            assert got
            snap = await insp.inspect([stream], platform=PLATFORM)
            assert snap.waiting_entries == 0
            assert snap.pending_entries == 1
            assert snap.pending_oldest_ms is not None

            # the raw extended-XPENDING callback dict the inspector reads —
            # byte keys/values verified against the real client, not assumed
            raw = await client.xpending_range(
                stream, CONSUMER_GROUP, min="-", max="+", count=5)
            assert isinstance(raw, list) and isinstance(raw[0], dict)
            assert "time_since_delivered" in raw[0]
            assert isinstance(raw[0]["message_id"], bytes)
        finally:
            await client.aclose()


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
        assert bt.last_attempt(result)["traceparent"] == rec["traceparent"]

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

# ---------------------------------------------------------------------------
# Review finding 6's REAL seam: capture → journal → publish at the bridge,
# with the production producer and client — not the lifecycle primitives.
# ---------------------------------------------------------------------------

_GID, _CID, _MID, _UID = 91111, 92222, 93333, 94444
CONV_ROOM = f"{_GID}/{_CID}"
