"""Elect one reader per stream, drain pending entries in stream order, then read new ones."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import redis.asyncio as aioredis
from opentelemetry.trace import SpanContext
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.app.bridge_outage import Outage
from nora.app.bridge_payloads import _now_ms
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import EventSourceConflictError, SqlBridgeStore, refused_data
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.envelope import KINDS, Envelope, canonical_digest
from nora.platform.bridge.queue import CONSUMER_GROUP, ensure_group
from nora.platform.bridge.rehydrate import message_from_dict

log = logging.getLogger("nora.app.bridge_queue")

READER_NS = "nora-bridge-reader"


#: The `bridge_event.stream` of an event that came through `intake`; its `stream_id` is the
#: event's first-seen id, which is unique as the row's own key is.
INTAKE_STREAM = "intake"


def stream_name(platform: str, account_key: str) -> str:
    return f"nq:in:{platform}:{account_key}"


@dataclass(frozen=True)
class RecordedEvent:
    """What recording an event found: its canonical id, whether this call recorded it, whether
    its work is still open, and whether the id was already held for another source."""

    event_id: str
    is_new: bool
    open_work: bool
    conflict: bool = False


async def record_event(
    store: SqlBridgeStore, conn: AsyncConnection, envelope: Envelope,
    *, entry: tuple[str, str] | None, work: bool = True,
) -> RecordedEvent:
    """Record a bridge event and its ingest work in the caller's transaction, by one rule for the
    queue and `intake`. `entry` is the stream entry it came from; an `intake` event has none, so
    its work names no entry to acknowledge. Without `work` its caller hands it on itself."""
    stream, stream_id = entry if entry is not None else (INTAKE_STREAM, envelope.event_id)
    try:
        event_id, is_new = await store.register_event(
            conn, event_id=envelope.event_id, platform=envelope.platform,
            account_key=envelope.account_key, source_key=envelope.source_key,
            source_digest=canonical_digest(envelope.source_key),
            kind=envelope.kind, stream=stream, stream_id=stream_id,
            conversation_id=envelope.conversation_id,
            conversation_type=envelope.conversation_type, sender_id=envelope.sender_id,
            received_ms=envelope.received_ms, queued_ms=envelope.queued_ms,
            time_quality=envelope.time_quality, payload={"envelope": envelope.to_fields()},
            admission_rev=envelope.admission_rev)
    except EventSourceConflictError as held:
        open_work = await store.event_open_work(conn, held.event_ref)
        return RecordedEvent(held.event_ref, False, bool(open_work), conflict=True)
    if is_new and work:
        owed: dict[str, Any] = {"envelope": envelope.to_fields()}
        if entry is not None:
            owed |= {"stream": stream, "stream_id": stream_id}
        await store.enqueue_work(
            conn, event_id=event_id, kind="ingest", ordinal=0, platform=envelope.platform,
            account_key=envelope.account_key, conversation_id=envelope.conversation_id,
            payload=owed)
    return RecordedEvent(event_id, is_new, bool(await store.event_open_work(conn, event_id)))


async def record_intake_event(store: SqlBridgeStore, envelope: Envelope) -> RecordedEvent:
    """Record an event handed over through `intake`, in a transaction of its own."""
    async with store._engine.begin() as conn:
        return await record_event(store, conn, envelope, entry=None)


async def hand_on_once(
    store: SqlBridgeStore, envelope: Envelope,
    hand_on: Callable[[NormalizedMessage], Awaitable[None]],
) -> RecordedEvent:
    """Record an event and hand its message on in this process, where no queue of work is run for
    its platform. A stop in between leaves it `uncertain`, and it is never handed on again."""
    async with store._engine.begin() as conn:
        recorded = await record_event(store, conn, envelope, entry=None, work=False)
        if recorded.is_new:
            await store.set_event_state(conn, recorded.event_id, "uncertain")
    if recorded.is_new and envelope.message is not None:
        await hand_on(message_from_dict(envelope.message))
        async with store._engine.begin() as conn:
            await store.set_event_state(conn, recorded.event_id, "done")
    return recorded


def _why_broken(raw: Any) -> str:
    """Why an entry is no envelope Nora knows, in the words `intake` refuses one with."""
    try:
        fields = json.loads(raw)
        if fields.get("v") not in (1, 2):
            return "unknown_version"
        return "broken" if fields["kind"] in KINDS else "unknown_kind"
    except (AttributeError, LookupError, RecursionError, TypeError, ValueError):
        return "broken"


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
        self.outage = Outage(f"stream reader {self.stream}")

    async def run(self) -> None:
        if self._wait_live is not None:
            await self._wait_live()
        while not self._stop.is_set():
            try:
                async with self._store.advisory_lock(
                        READER_NS, self.stream) as elected:
                    if not elected:
                        self.outage.worked(self)
                        await asyncio.sleep(2.0)
                        continue
                    await ensure_group(self._redis, self.stream)
                    await self._read()
            except Exception as exc:  # noqa: BLE001 — the reader ends only on stop; what it read and did not register is read again
                await self.outage.wait(self, exc)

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
        self.outage.worked(self)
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
        try:
            envelope = Envelope.from_fields(json.loads(raw))
            captured = bt.carried(envelope.trace)
        except (ArithmeticError, AttributeError, LookupError, RecursionError, TypeError,
                ValueError) as exc:
            await self._set_aside(sid, fields, _why_broken(raw), type(exc).__name__)
            return
        try:
            await self._record(sid, envelope, captured, reclaimed=reclaimed)
        except UnicodeEncodeError as exc:
            await self._set_aside(sid, fields, "broken", type(exc).__name__)
        except DBAPIError as exc:
            if (refused := refused_data(exc)) is None:
                raise
            await self._set_aside(sid, fields, "broken", refused)

    async def _set_aside(
        self, sid: str, fields: dict[Any, Any], reason: str, error: str,
    ) -> None:
        """Keep an entry that can never be registered, and only then acknowledge it."""
        await self._store.set_aside_entry(
            platform=self._platform, account_key=self._account_key, stream=self.stream,
            stream_id=sid, reason=reason, error=error,
            fields={k if isinstance(k, bytes) else k.encode():
                    v if isinstance(v, bytes) else v.encode() for k, v in fields.items()})
        await self._redis.xack(self.stream, CONSUMER_GROUP, sid)
        bt.lifecycle(self._metrics, "set_aside", platform=self._platform, stream_id=sid,
                     stream=self.stream, reason=reason, outcome=error)

    async def _record(self, sid: str, envelope: Envelope, captured: SpanContext | None,
                      *, reclaimed: bool) -> None:
        with bt.operation_span(
                "claim", platform=self._platform, parent=captured,
                event_id=envelope.event_id, stream_id=sid,
                stream=self.stream, consumer=self._consumer) as claim:
            async with self._store._engine.begin() as conn:
                recorded = await record_event(
                    self._store, conn, envelope, entry=(self.stream, sid))
                event_id, is_new, open_work = (
                    recorded.event_id, recorded.is_new, recorded.open_work)
                if not open_work:
                    with bt.operation_span(
                            "ack", platform=self._platform,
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


async def set_aside_counts(
    store: SqlBridgeStore, readers: Sequence[StreamReader],
) -> dict[str, tuple[int, float | None]]:
    """Per platform read from the queue, how many entries are set aside and the oldest's age
    in seconds; empty when the store cannot say."""
    try:
        kept = await store.set_aside_report()
    except (SQLAlchemyError, OSError):
        return {}
    return {r._platform: kept.get(r._platform, (0, None)) for r in readers}
