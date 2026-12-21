"""Elect one reader per stream, drain pending entries in stream order, then read new ones."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import redis.asyncio as aioredis
import sqlalchemy as sa

from nora.app.bridge_payloads import _link, _now_ms
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.envelope import Envelope, canonical_digest
from nora.platform.bridge.queue import CONSUMER_GROUP, ensure_group

log = logging.getLogger("nora.app.bridge_queue")

READER_NS = "nora-bridge-reader"


def stream_name(platform: str, account_key: str) -> str:
    return f"nq:in:{platform}:{account_key}"


class StreamReader:
    """Elect one reader per stream and commit registration with the ingest obligation before handing
    off acknowledgement."""

    def __init__(self, *, platform: str, account_key: str,
                 redis: aioredis.Redis, store: SqlBridgeStore,
                 consumer: str | None = None,
                 metrics: Any = None, wait_live: Callable[[], Awaitable[None]] | None = None,
                 ) -> None:
        self._platform = platform
        self._wait_live = wait_live  # no stream call before the platform is live
        self._account_key = account_key
        self.stream = stream_name(platform, account_key)
        self._redis = redis
        self._store = store
        self._metrics = metrics
        self._consumer = consumer or f"nora-{uuid.uuid4().hex[:8]}"
        self._stop = asyncio.Event()

    async def run(self) -> None:
        if self._wait_live is not None:
            await self._wait_live()
        while not self._stop.is_set():
            async with self._store.advisory_lock(
                    READER_NS, self.stream) as elected:
                if not elected:
                    await asyncio.sleep(2.0)
                    continue
                try:
                    await ensure_group(self._redis, self.stream)
                    await self._read()
                except (aioredis.RedisError, sa.exc.SQLAlchemyError) as exc:
                    log.warning(
                        "stream reader %s: transient failure (%s), retrying",
                        self.stream, type(exc).__name__)
                    await asyncio.sleep(2.0)

    async def _drain_pending(self) -> None:
        """Register every delivered unacknowledged entry in stream order before taking new ones."""
        cursor: Any = "0-0"
        while not self._stop.is_set():
            claimed: Any = await self._redis.xautoclaim(
                self.stream, CONSUMER_GROUP, self._consumer,
                min_idle_time=0, start_id=cursor, count=50)
            for stream_id, fields in claimed[1] if len(claimed) > 1 else ():
                if fields:
                    await self._register(stream_id, fields, reclaimed=True)
            next_cursor = claimed[0] if claimed else "0-0"
            if isinstance(next_cursor, bytes):
                next_cursor = next_cursor.decode()
            if not next_cursor or next_cursor == "0-0":
                break
            cursor = next_cursor

    async def _read(self) -> None:
        await self._drain_pending()
        while not self._stop.is_set():
            claimed: Any = await self._redis.xautoclaim(
                self.stream, CONSUMER_GROUP, self._consumer,
                min_idle_time=30_000, start_id="0-0", count=50)
            for stream_id, fields in claimed[1] if len(claimed) > 1 else ():
                if fields:
                    await self._register(stream_id, fields, reclaimed=True)
            batch: Any = await self._redis.xreadgroup(
                CONSUMER_GROUP, self._consumer,
                # Leave headroom below redis-py's five-second socket timeout.
                {self.stream: ">"}, count=50, block=1000)
            for _stream, entries in batch or ():
                for stream_id, fields in entries:
                    await self._register(stream_id, fields)

    async def _register(self, stream_id: str, fields: dict[Any, Any],
                        *, reclaimed: bool = False) -> None:
        sid = stream_id.decode() if isinstance(stream_id, bytes) else stream_id
        raw: Any = fields.get(b"e") or fields.get("e")
        envelope = Envelope.from_fields(json.loads(raw))
        producer_ctx = bt.remote_context(
            envelope.trace.get("traceparent"),
            envelope.trace.get("tracestate"))
        links = _link(producer_ctx)
        with bt.operation_span(
                "claim", platform=self._platform, links=links,
                event_id=envelope.event_id, stream_id=sid,
                stream=self.stream, consumer=self._consumer) as claim:
            async with self._store._engine.begin() as conn:
                event_id, is_new = await self._store.register_event(
                    conn, event_id=envelope.event_id,
                    platform=envelope.platform,
                    account_key=envelope.account_key,
                    source_key=envelope.source_key,
                    source_digest=canonical_digest(envelope.source_key),
                    kind=envelope.kind, stream=self.stream, stream_id=sid,
                    conversation_id=envelope.conversation_id,
                    conversation_type=envelope.conversation_type,
                    sender_id=envelope.sender_id,
                    received_ms=envelope.received_ms,
                    queued_ms=envelope.queued_ms,
                    time_quality=envelope.time_quality,
                    payload={"envelope": envelope.to_fields()},
                    admission_rev=envelope.admission_rev)
                if is_new:
                    await self._store.enqueue_work(
                        conn, event_id=event_id, kind="ingest", ordinal=0,
                        platform=envelope.platform,
                        account_key=envelope.account_key,
                        conversation_id=envelope.conversation_id,
                        payload={"envelope": envelope.to_fields(),
                                 "stream": self.stream, "stream_id": sid})
                # Recheck every registration because acknowledgement requires durable ownership even
                # for new events.
                open_work = await self._store.event_open_work(conn, event_id)
                if not open_work:
                    with bt.operation_span(
                            "ack", platform=self._platform, links=links,
                            event_id=event_id, stream_id=sid) as ack:
                        await self._redis.xack(
                            self.stream, CONSUMER_GROUP, sid)
                    bt.lifecycle(self._metrics, "acked",
                                 platform=self._platform,
                                 event_id=event_id, stream_id=sid,
                                 stream=self.stream, trace=bt.span_ref(ack))
        duplicate = (not is_new) or not open_work
        bt.lifecycle(
            self._metrics,
            "duplicate_suppressed" if duplicate
            else "reclaimed" if reclaimed else "claimed",
            platform=self._platform, event_id=event_id, stream_id=sid,
            stream=self.stream,
            queue_wait_ms=max(0, _now_ms() - envelope.queued_ms),
            trace=bt.span_ref(claim))

    def stop(self) -> None:
        self._stop.set()
