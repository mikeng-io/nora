"""Elect one reader per stream and reclaim pending entries before new work. Register event and
obligation atomically. Acknowledge only after durable handoff. Fence each finish by generation and
mark started effects uncertain rather than replaying. Hold both local and database speaking locks to
cover heartbeat turns and overlapping processes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import redis.asyncio as aioredis
import sqlalchemy as sa
from opentelemetry.trace import Link

from nora.access import IdentityAccess
from nora.app.bridge_obligations import enqueue_downstream
from nora.app.bridge_payloads import (
    _decision_dict,
    _decision_from_dict,
    _link,
    _now_ms,
    _payload_trace,
    _person_dict,
    _person_from_dict,
    _queue_wait_ms,
)
from nora.domain.actions import ActionOwner
from nora.domain.observations import SourceScope
from nora.domain.ports import EngagementRequest
from nora.infra.sql.bridge_store import (
    WORK_TERMINAL,
    BridgeWork,
    SqlBridgeStore,
)
from nora.infra.sql.engine import sql_clock
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.envelope import V1_KINDS, Envelope, canonical_digest
from nora.platform.bridge.inspection import QueueInspector
from nora.platform.bridge.queue import CONSUMER_GROUP, ensure_group
from nora.platform.bridge.rehydrate import (
    message_from_dict,
    message_to_dict,
    observation_from_dict,
)

log = logging.getLogger("nora.app.bridge_queue")

SPEAK_NS = "nora-bridge-speak"
INGEST_NS = "nora-bridge-ingest"
READER_NS = "nora-bridge-reader"

# Legitimate silences at the queue seam — never retire an audit failure here.
SILENT_OUTCOMES = frozenset({
    "scope_refused", "edit_orphaned", "edit_absorbed", "reaction_recorded",
    "delete_recorded", "sender_not_allowed", "recorded",
})
# `sender_unavailable`: the authority could not answer — a transient outage, so retry.
FAILURE_OUTCOMES = frozenset({
    "audit_refused", "extraction_refused", "sender_unavailable"})


class _LeaseLostError(Exception):
    """The work's lease stopped renewing (fenced row) or a held lock's
    connection died — the attempt halts before any further effect."""


# Use attempt_failed with outcome uncertain to distinguish an ambiguous effect from a retryable
# stop.
_STATE_EVENT: dict[str, bt.LifecycleEvent] = {
    "done": "completed",
    "intentional_skip": "intentional_silence",
    "retryable_failure": "attempt_failed",
    "failed_retained": "failed_retained",
    "uncertain": "attempt_failed",
}

# Separate claim lanes keep slow model work from blocking ingestion.
_COMPREHEND_KINDS = frozenset({
    # `memory_feed` is no longer enqueued; a row persisted before it left
    # still claims here and ends `failed_retained` at `_dispatch`'s unhandled-kind branch.
    "ingest", "stimulus", "memory_feed", "participation", "receipt",
})
_SPEAK_KINDS = frozenset({"turn", "trace_debrief", "participation_fire"})

#: (kinds, workers): two of each — one suspended turn can occupy at most one
#: speak worker, and one slow ingest at most one comprehend worker.
_LANES: tuple[tuple[frozenset[str], int], ...] = (
    (_COMPREHEND_KINDS, 2),
    (_SPEAK_KINDS, 2),
)


class DbSpeakingLocks:
    """Hold the platform and conversation advisory lock on a dedicated session to serialize speech
    across processes."""

    def __init__(self, store: SqlBridgeStore) -> None:
        self._store = store
        self._in_flight: dict[tuple[str, str], Any] = {}

    async def try_acquire(self, key: tuple[str, str]) -> bool:
        if key in self._in_flight:
            return False
        conn = await self._store._engine.connect()
        try:
            ok = (await conn.execute(sa.text(
                "SELECT pg_try_advisory_lock(hashtext(:ns), hashtext(:k))"),
                {"ns": SPEAK_NS, "k": f"{key[0]}:{key[1]}"})).scalar_one()
        except sa.exc.SQLAlchemyError:
            await conn.close()
            return False
        if not ok:
            await conn.close()
            return False
        self._in_flight[key] = conn
        return True

    async def lock_alive(self, key: tuple[str, str]) -> bool:
        """Check pg_locks on the holding connection to establish current session ownership.
        `conn.closed` cannot see a server-killed backend, and a pooled probe only shows the pool."""
        conn = self._in_flight.get(key)
        if conn is None or conn.closed:
            return False
        try:
            held = await asyncio.wait_for(conn.execute(sa.text(
                "SELECT 1 FROM pg_locks WHERE locktype = 'advisory'"
                # pg_locks stores the int4 key as OID (unsigned); hashtext
                # is signed — a negative hash only matches through ::oid.
                " AND classid = hashtext(:ns)::oid"
                " AND objid = hashtext(:k)::oid"
                " AND pid = pg_backend_pid()"),
                {"ns": SPEAK_NS, "k": f"{key[0]}:{key[1]}"}),
                timeout=5.0)
            return held.scalar_one_or_none() is not None
        except (TimeoutError, sa.exc.SQLAlchemyError, OSError):
            return False

    async def release(self, key: tuple[str, str]) -> None:
        conn = self._in_flight.pop(key, None)
        if conn is None:
            return
        try:
            await conn.execute(sa.text(
                "SELECT pg_advisory_unlock(hashtext(:ns), hashtext(:k))"),
                {"ns": SPEAK_NS, "k": f"{key[0]}:{key[1]}"})
        except sa.exc.SQLAlchemyError:
            pass  # a dead connection already released the lock server-side
        finally:
            await conn.close()


def stream_name(platform: str, account_key: str) -> str:
    return f"nq:in:{platform}:{account_key}"


@dataclass
class BridgeRuntime:
    """The bridge-mode runtime composition hands to `nora/__main__`: one
    elected `StreamReader` per stream and the one `WorkRunner`, cancelled by
    `background.cancel_all`; a lost election or Redis is degraded, never healthy."""

    redis: aioredis.Redis
    store: SqlBridgeStore
    readers: list[StreamReader]
    runner: WorkRunner
    inspector: QueueInspector | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    async def run(self) -> None:
        children = [asyncio.ensure_future(self.runner.run()),
                    *(asyncio.ensure_future(r.run())
                      for r in self.readers)]
        try:
            await asyncio.gather(*children)
        except BaseException:
            # WorkRunner.run's drain contract: never re-cancel a child that is
            # already unwinding.
            self._stop.set()
            for child in children:
                if not child.done() and child.cancelling() == 0:
                    child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            raise

    async def inspect_forever(self, *, interval_seconds: float = 60.0) -> None:
        """One bounded inspection per reader stream per interval, beside `run()`;
        a degraded read publishes `unavailable` and no backlog gauges."""
        if self.inspector is None:
            return
        while not self._stop.is_set():
            for reader in self.readers:
                await self.inspector.inspect(
                    [reader.stream], platform=reader._platform)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(),
                                       timeout=interval_seconds)

    async def queue_snapshot(self) -> dict[str, Any]:
        """One bounded inspection per reader stream as a JSON-safe dict;
        `unavailable` when unwired, never a fabricated empty readout."""
        if self.inspector is None:
            return {"status": "unavailable", "detail": "queue inspector not wired"}
        return {
            reader.stream: asdict(await self.inspector.inspect(
                [reader.stream], platform=reader._platform))
            for reader in self.readers
        }

    async def health(self) -> dict[str, Any]:
        try:
            await self.redis.ping()
            redis_ok = True
        except aioredis.RedisError:
            redis_ok = False
        return {"ok": redis_ok, "streams": [r.stream for r in self.readers],
                "detail": "" if redis_ok else "redis unavailable"}

    def stop(self) -> None:
        self._stop.set()
        self.runner.stop()
        for r in self.readers:
            r.stop()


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

    async def _read(self) -> None:
        while not self._stop.is_set():
            claimed: Any = await self._redis.xautoclaim(
                self.stream, CONSUMER_GROUP, self._consumer,
                min_idle_time=30_000, start_id="0-0", count=50)
            for stream_id, fields in claimed[1] if len(claimed) > 1 else ():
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


class WorkRunner:
    """Executes bridge_work obligations. Dependencies are the app's own
    pipelines — a bridge work row is a new OWNER of the same turn, never a
    parallel prompt/policy path."""

    def __init__(self, *, store: SqlBridgeStore, redis: aioredis.Redis,
                 ingest: Any, engagement: Any, slots: Any,
                 db_locks: DbSpeakingLocks,
                 adapters: dict[str, Any], metrics: Any = None,
                 debrief: Any = None,
                 instance: str | None = None, lease_seconds: int = 300,
                 allowlist: Any = None, persons: Any = None,
                 observations: Any = None,
                 onboarding: Any = None, access: Any = None, room_command: Any = None,
                 live_platforms: Callable[[], frozenset[str]] | None = None) -> None:
        self._store = store
        self._live_platforms = live_platforms  # claim only live platforms' rows
        self._redis = redis
        self._ingest = ingest
        self._engagement = engagement
        self._room_command = room_command  # the SAME predicate the dispatcher holds
        self._slots = slots            # the SHARED in-memory ConversationSlots
        self._db_locks = db_locks      # the cross-process speaking half
        self._adapters = adapters
        self._metrics = metrics
        self._debrief = debrief              # Callable(trace_payload) | None
        # The CURRENT policy + identity truth, consulted by deferred effects:
        # an obligation enqueued under a policy that has since moved must fail
        # closed, never run under the snapshot's stale permission alone.
        self._allowlist = allowlist        # Policy | None
        self._access = access or (         # IdentityAccess: managed live, file facade
            IdentityAccess.for_files(persons, allowlist)
            if persons is not None else None)
        # The typed platform-observation Record (`ObservationStore`): where
        # v2 envelope sidecars and observation-only events persist. `None`
        # retains an observation as a failure, never drops it silently.
        self._observations = observations
        self._onboarding = onboarding
        self._owner = instance or f"nora-{uuid.uuid4().hex[:8]}"
        self._lease = lease_seconds
        self._stop = asyncio.Event()
        # Started attempts by work ID, cleared when `_execute` ends. A dict, not one slot: lanes run
        # concurrently, and a shared slot would merge one attempt's record into another's.
        self._attempts: dict[int, tuple[Any, dict[str, Any], int]] = {}

    async def run(self) -> None:
        await self._store.expire_leases()
        lanes = [asyncio.ensure_future(self._claim_loop(kinds))
                 for kinds, workers in _LANES for _ in range(workers)]
        try:
            await asyncio.gather(*lanes)
        except BaseException:
            # Drain sibling lanes after the first failure. A second cancellation could interrupt an
            # outstanding repark write.
            self._stop.set()
            for lane in lanes:
                if not lane.done() and lane.cancelling() == 0:
                    lane.cancel()
            await asyncio.gather(*lanes, return_exceptions=True)
            raise

    async def _claim_loop(self, kinds: frozenset[str]) -> None:
        while not self._stop.is_set():
            work = await self._claim_next(kinds)
            if work is None:
                await self._store.expire_leases()
                await asyncio.sleep(0.5)
                continue
            try:
                await self._execute(work)
            except asyncio.CancelledError:
                # Recover committed claims even if cancellation arrives before the execution handler
                # starts.
                await self._repark(work, seconds=0, reason="cancelled")
                raise

    async def _claim_next(self, kinds: frozenset[str]) -> BridgeWork | None:
        """Claim the earliest due work within one lane using the store's atomic claim."""
        # Shield the commit so cancellation cannot leave the claim outcome unknown.
        live = self._live_platforms() if self._live_platforms else None
        if live is not None and not live:
            return None
        claim = asyncio.ensure_future(self._store.claim_next(
            owner=self._owner, lease_seconds=self._lease, kinds=kinds,
            platforms=live))
        try:
            return await asyncio.shield(claim)
        except asyncio.CancelledError:
            # Read the shielded result to repark only claims that actually committed.
            work: BridgeWork | None = None
            try:
                work = await claim
            except Exception as exc:  # noqa: BLE001 — the commit's own fault; the bounded type name is all the record needs
                log.warning("bridge claim faulted under cancel (%s); "
                            "no receipt to repark", type(exc).__name__)
            if work is not None:
                await self._repark(work, seconds=0, reason="cancelled")
            raise

    async def _execute(self, work: Any) -> None:
        key = (work.platform, work.conversation_id)
        if work.kind == "turn":
            key = self._slots.key(key)
        attempt_id = bt.attempt_identity(work.id, work.generation)
        carrier = _payload_trace(work.payload)
        producer_ctx = bt.remote_context(
            carrier.get("traceparent"), carrier.get("tracestate"))
        prev_ctx = bt.attempt_link(bt.last_attempt(work.result))
        wait_ms = _queue_wait_ms(work.payload)
        started_ms = _now_ms()
        # The queue.attempt root is FRESH (empty parent, never activated) —
        # it links to the producer and the previous attempt, and it ends
        # with this attempt, not with the phase's downstream work.
        with bt.attempt_span(
                platform=work.platform, work_kind=work.kind,
                event_id=work.event_id or "", attempt_id=attempt_id,
                generation=work.generation,
                producer=producer_ctx, previous_attempt=prev_ctx,
                stream_id=work.payload.get("stream_id"),
                queue_wait_ms=wait_ms,
                tag_id=work.payload.get("tag_id")) as sp:
            rec = bt.attempt_record(
                generation=work.generation, attempt_id=attempt_id,
                ref=bt.span_ref(sp), started_ms=started_ms)
            write = await bt.record_attempt_started(
                self._store._engine, work_id=work.id,
                generation=work.generation, record=rec)
            if write == "fenced":
                # The row moved to a newer attempt between claim and this
                # write — the live owner proceeds; this claim is stale.
                log.warning("work %s: attempt %s fenced at start",
                            work.id, attempt_id)
                return
            # "unavailable" = telemetry loss only: the work runs untraced,
            # never cancelled for it (the helper's contract).
            self._attempts[work.id] = (work, rec, started_ms)
            if wait_ms is not None:
                bt.observe_queue_wait(self._metrics, platform=work.platform,
                                      wait_ms=float(wait_ms))
            bt.lifecycle(self._metrics, "attempt_started",
                         platform=work.platform,
                         event_id=work.event_id or "", attempt_id=attempt_id,
                         attempts=work.attempts, queue_wait_ms=wait_ms,
                         stream_id=work.payload.get("stream_id"), trace=rec)
            phase = asyncio.ensure_future(self._dispatch(work, key))
            heartbeat = asyncio.ensure_future(
                self._lease_heartbeat(work, key))
            try:
                done, _ = await asyncio.wait(
                    (phase, heartbeat), return_when=asyncio.FIRST_COMPLETED)
                if heartbeat in done:
                    # Stop before further effects if reclamation or a dead lock connection
                    # invalidates ownership.
                    heartbeat.exception()  # consume: _LeaseLost, never a raise
                    await self._repark(work, seconds=0, reason="lease_lost")
                    phase.cancel()
                    with contextlib.suppress(asyncio.CancelledError,
                                             Exception):
                        await phase
                    return
                heartbeat.cancel()
                await phase  # its result, or its exception into the handlers
            except asyncio.CancelledError:
                # Runner stop is not completion: return to pending for reclaim.
                await self._repark(work, seconds=0, reason="cancelled")
                raise
            except Exception as exc:  # noqa: BLE001 — the phase boundary must convert ANY fault into a typed terminal/retryable state, not a lost task
                # type name only — an SDK/DB message can carry identifiers or
                # secrets; the bounded record answers "what kind of failure".
                log.warning("bridge work %s (%s) faulted (%s)",
                            work.id, work.kind, type(exc).__name__)
                state = ("failed_retained" if work.attempts >= 5
                         else "retryable_failure")
                await self._finish(work, state,
                                   {"error": type(exc).__name__})
            finally:
                self._attempts.pop(work.id, None)
                for task in (phase, heartbeat):
                    if not task.done() and task.cancelling() == 0:
                        task.cancel()
                # Drain, don't detach: an unwind that outlives this return
                # could still reach the DB — its fenced writes no-op now,
                # but only the drain guarantees it is actually finished.
                await asyncio.gather(phase, heartbeat,
                                     return_exceptions=True)

    async def _dispatch(self, work: Any, key: tuple[str, str]) -> None:
        if work.kind == "ingest":
            await self._run_ingest(work)
        elif work.kind == "turn":
            if not self._slots.try_acquire(key):
                await self._repark(work, seconds=2, reason="speaking_slot_busy")
                return
            if not await self._db_locks.try_acquire(key):
                self._slots.release_and_dispatch(key)
                await self._repark(work, seconds=2, reason="speaking_lock_busy")
                return
            try:
                if not await self._db_locks.lock_alive(key):
                    raise RuntimeError("speaking lock lost before turn")
                await self._run_turn(work, key)
            finally:
                await self._db_locks.release(key)
                self._slots.release_and_dispatch(key)
        elif work.kind == "stimulus":
            await self._run_stimulus(work)
        elif work.kind == "receipt":
            await self._run_receipt(work)
        elif work.kind == "trace_debrief":
            await self._run_debrief(work)
        else:
            await self._finish(work, "failed_retained",
                               {"reason": f"unhandled kind {work.kind}"})

    async def _lease_heartbeat(self, work: Any, key: tuple[str, str]) -> None:
        """Renew every quarter lease for three chances before expiry even on a one-second lease."""
        interval = max(0.25, self._lease / 4)
        while True:
            await asyncio.sleep(interval)
            if not await self._renew_lease(work):
                raise _LeaseLostError(work.id)
            if (work.kind == "turn"
                    and not await self._db_locks.lock_alive(key)):
                raise _LeaseLostError(work.id)

    async def _renew_lease(self, work: Any) -> bool:
        """Renew only under the same live owner and generation fence as the claim."""
        try:
            return await self._store.renew_lease(
                work.id, generation=work.generation, owner=self._owner,
                lease_seconds=self._lease)
        except sa.exc.SQLAlchemyError:
            return False

    async def _repark(self, work: Any, *, seconds: float,
                      reason: str = "retry") -> None:
        """Advance the generation when requeuing so stale attempts cannot finish."""
        async with self._store._engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE bridge_work SET state='pending',"
                " generation = generation + 1,"
                " due_at = now() + make_interval(secs => :s),"
                " lease_owner=NULL, leased_until=NULL,"
                " updated_at = coalesce(CAST(:observed_at AS timestamptz), now())"
                " WHERE id = :id AND generation = :g"
                " AND state = 'running'"),
                {"s": seconds, "id": work.id, "g": work.generation,
                 "observed_at": sql_clock(conn, None)})
        attempt = self._attempts.get(work.id)
        bt.lifecycle(self._metrics, "deferred", platform=work.platform,
                     event_id=work.event_id or "", reason=reason,
                     attempt_id=bt.attempt_identity(work.id, work.generation),
                     trace=attempt[1] if attempt else None)

    def _attempt_patch(self, work: Any, state: str,
                       result: dict[str, Any] | None) -> dict[str, Any]:
        """Merge the terminal record with the result to preserve the original attempt identity."""
        patch = dict(result or {})
        attempt = self._attempts.get(work.id)
        if attempt is not None and attempt[0] is work:
            patch.update(bt.attempt_finished_fields(
                work.generation, record=attempt[1], outcome=state,
                finished_ms=_now_ms(),
                reason=(patch.get("reason") or patch.get("outcome"))))
        return patch

    def _emit_terminal(self, work: Any, state: str) -> None:
        """Publish terminal metrics only after commit so counts never outrun durable state."""
        if state not in _STATE_EVENT:
            return
        attempt = self._attempts.get(work.id)
        started = attempt[1].get("started_ms") if attempt else None
        duration = (_now_ms() - int(started)) if started else None
        bt.attempt_metrics(self._metrics, platform=work.platform,
                           kind=work.kind, outcome=state,
                           duration_ms=duration)
        bt.lifecycle(self._metrics, _STATE_EVENT[state],
                     platform=work.platform,
                     event_id=work.event_id or "", outcome=state,
                     attempt_id=bt.attempt_identity(work.id, work.generation),
                     duration_ms=duration, trace=attempt[1] if attempt else None)

    async def _finish(self, work: Any, state: str,
                      result: dict[str, Any] | None = None) -> bool:
        """Commit outcome and attempt together and report whether the ownership fence held."""
        async with self._store._engine.begin() as conn:
            ok = await self._store.finish_work(
                conn, work.id, generation=work.generation,
                state=state,
                result=self._attempt_patch(work, state, result))
        if not ok:
            log.warning("work %s: completion lost the fence (stale generation)",
                        work.id)
            return False
        self._emit_terminal(work, state)
        return True

    async def _ack(self, work: Any) -> None:
        """Acknowledge only after durable discharge so failures remain recoverable."""
        stream, sid = work.payload.get("stream"), work.payload.get("stream_id")
        if not (stream and sid):
            return
        links: list[Link] = []
        attempt = self._attempts.get(work.id)
        if attempt is not None and attempt[0] is work:
            links = _link(bt.attempt_link(attempt[1]))
        try:
            with bt.operation_span("ack", platform=work.platform,
                                   links=links, event_id=work.event_id or "",
                                   stream_id=sid) as sp:
                await self._redis.xack(stream, CONSUMER_GROUP, sid)
        except Exception:  # noqa: BLE001 — durable state stands; pending entry is the recovery path
            bt.lifecycle(self._metrics, "ack_failed",
                         platform=work.platform,
                         event_id=work.event_id or "", stream_id=sid,
                         trace=bt.span_ref(sp))
            log.warning("work %s: xack failed; entry stays pending for "
                        "reclaim", work.id)
            return
        bt.lifecycle(self._metrics, "acked", platform=work.platform,
                     event_id=work.event_id or "", stream_id=sid, trace=bt.span_ref(sp))

    # ---- ingest ---------------------------------------------------------

    async def _run_ingest(self, work: Any) -> None:
        envelope = Envelope.from_fields(work.payload["envelope"])
        async with self._store.advisory_lock(
                INGEST_NS, work.platform, work.account_key,
                work.conversation_id) as held:
            if not held:
                await self._repark(work, seconds=1)
                return
            event = await self._store.event(envelope.event_id)
            payload = event["payload"] if event is not None else {}
            if envelope.message is None:
                # A v2 observation-only envelope: typed source evidence, no
                # utterance — and therefore NO fake NormalizedMessage and no
                # speaker line anywhere downstream.
                await self._run_observation_ingest(work, envelope, payload)
                return
            if payload.get("message_row_id") is not None:
                # Resume from the snapshot committed with the audit to avoid repeating ingest after
                # a crash.
                handoff = payload.get("handoff") or {}
                if "decision" not in handoff:
                    # A row committed before the snapshot shape existed: the
                    # identity of what was decided is unrecoverable truth —
                    # retain it, never guess or re-admit.
                    if await self._finish(
                            work, "failed_retained",
                            {"reason": "committed row predates handoff snapshot"}):
                        await self._ack(work)
                    return
                decision = _decision_from_dict(handoff["decision"])
                result_message = message_from_dict(handoff["message"])
                person = (_person_from_dict(handoff["person"])
                          if handoff.get("person") else None)
                absorbed = bool(handoff.get("absorbed", True))
                unit = handoff.get("unit")
                row_id = handoff["row_id"]
            elif payload.get("ingest_ended") is not None:
                # A committed ingest_ended marker prevents repeating a silent sibling's work.
                ended = payload["ingest_ended"]
                reason = str(ended.get("outcome") or "unrecorded")
                await self._finish_silent(
                    work, envelope, reason=reason,
                    state=("intentional_skip" if reason in SILENT_OUTCOMES
                           else "failed_retained"),
                    unit=ended.get("unit"),
                    absorbed=bool(ended.get("absorbed")))
                return
            else:
                message = message_from_dict(envelope.message)

                async def hook(conn: Any, row_id: int, context: Any) -> None:
                    # Commit the complete custody-enriched handoff with the audit so replay can
                    # recover it intact.
                    handoff = {
                        "message": message_to_dict(context["message"]),
                        "row_id": row_id,
                        "person": _person_dict(context["person"]),
                        "absorbed": context["absorbed"],
                        "decision": _decision_dict(context["decision"]),
                        "unit": context.get("unit"),
                    }
                    await self._store.patch_event(
                        conn, envelope.event_id, {"message_row_id": row_id, "handoff": handoff},
                    )
                    # Relink early observations in the transaction that makes their target
                    # available.
                    from nora.infra.sql.observations import relink_arriving_targets
                    arrived = context["message"]
                    await relink_arriving_targets(
                        conn, scope=self._observation_scope(work),
                        platform_message_id=arrived.message_id or None,
                        sent_ts=arrived.timestamp or None,
                        sender_id=arrived.sender_id or None)
                result = await self._ingest.run(message=message, tx_hook=hook, durable=True)
                if result.outcome in FAILURE_OUTCOMES:
                    # A swallowed audit failure is a typed failure, never a skip.
                    state = ("retryable_failure" if work.attempts < 5
                             else "failed_retained")
                    ok = await self._finish(work, state, {"outcome": result.outcome})
                    if ok and state == "failed_retained":
                        # Terminal AND nothing downstream owns the event —
                        # discharge the entry now, not on a 30s reclaim.
                        await self._ack(work)
                    return
                if result.message is None or result.decision is None:
                    reason = result.outcome or "unrecorded"
                    state = ("intentional_skip"
                             if reason in SILENT_OUTCOMES else "failed_retained")
                    room = (self._allowlist.conversation(
                                work.platform, work.conversation_id)
                            if self._allowlist is not None else None)
                    absorbed_silent = room is not None and room.absorbed
                    unit_silent = room.unit if room is not None else None
                    # Commit the sibling outcome before sidecar work so a crash cannot repeat the
                    # completed ingest.
                    await self._stamp_ingest_ended(
                        envelope.event_id, outcome=reason,
                        unit=unit_silent, absorbed=absorbed_silent)
                    await self._finish_silent(
                        work, envelope, reason=reason, state=state,
                        unit=unit_silent, absorbed=absorbed_silent)
                    return
                decision = result.decision
                result_message = result.message
                person = result.person
                absorbed = result.absorbed
                unit = result.unit
                row_id = result.row_id
            self._maybe_observe_sender(work, envelope)
            observation_status: str | None = None
            if envelope.observation is not None:
                # Keep both references in one source obligation so one envelope cannot wake the room
                # twice.
                if not absorbed:
                    # The observation-only lane's own admission rule: a
                    # room that is not absorbed never persists evidence —
                    # a legitimate non-admission, not a retained failure.
                    observation_status = "refused:scope_refused"
                else:
                    status = await self._append_observation(
                        work, envelope, unit=unit,
                        sibling_message=result_message,
                        sibling_row_id=row_id,
                        sibling_person_id=person.person_id if person else None)
                    if status is None:
                        return
                    observation_status = status
            retained_observation = (
                observation_status is not None
                and observation_status not in ("ok", "refused:scope_refused"))
            # Obligations commit in ONE transaction, then XACK — durable
            # downstream ownership precedes the ACK, per the approved baseline.
            handed_on = _now_ms()
            downstream = {"trace": envelope.trace, "enqueued_ms": handed_on}
            async with self._store._engine.begin() as conn:
                await self._store.set_event_state(
                    conn, envelope.event_id, "done",
                    admission={"engage": decision.engage,
                               "reason": decision.reason,
                               "ambient": decision.ambient,
                               # Retain observation refusal independently of successful utterance
                               # delivery.
                               "observation": observation_status})
                if retained_observation:
                    # Give deterministic sidecar refusal its own failed_retained obligation so the
                    # failure stays recoverable.
                    await self._store.retain_obligation(
                        conn, event_id=envelope.event_id, kind="ingest",
                        ordinal=91, platform=work.platform,
                        account_key=work.account_key,
                        conversation_id=work.conversation_id,
                        payload=self._obligation_payload(work, envelope, part="observation"),
                        result={"reason": observation_status})
                command = await enqueue_downstream(
                    conn, store=self._store, work=work, envelope=envelope,
                    message=result_message, decision=decision, row_id=row_id,
                    room_command=self._room_command,
                    downstream=downstream)
                # The bridge already emits one queued receipt per canonical event at enqueue.
                ok = await self._store.finish_work(
                    conn, work.id, generation=work.generation,
                    state="done", result=self._attempt_patch(work, "done", {
                        "outcome": ("command" if command else "engaged"
                                    if decision.engage else "recorded"),
                        "reason": decision.reason,
                        "observation": observation_status}))
        if ok:
            self._emit_terminal(work, "done")
            if retained_observation:
                # The refusal's durable commit happened above; the bounded
                # lifecycle line follows it, never precedes it.
                attempt = self._attempts.get(work.id)
                bt.lifecycle(self._metrics, "failed_retained",
                             platform=work.platform,
                             event_id=envelope.event_id,
                             outcome="observation_refused",
                             trace=attempt[1] if attempt else None)
            await self._ack(work)

    def _maybe_observe_sender(self, work: Any, envelope: Any) -> None:
        if self._onboarding is not None and envelope.sender_id:
            self._onboarding.notify_sender(
                platform=work.platform, conversation_id=work.conversation_id,
                sender_id=envelope.sender_id)

    async def _stamp_ingest_ended(
        self, event_id: str, *, outcome: str,
        unit: str | None, absorbed: bool,
    ) -> None:
        """Persist sibling completion before appending observations so replay can skip it."""
        async with self._store._engine.begin() as conn:
            await self._store.patch_event(conn, event_id, {"ingest_ended": {
                "outcome": outcome, "unit": unit, "absorbed": absorbed,
            }})

    def _obligation_payload(
        self, work: Any, envelope: Envelope, *, part: str,
    ) -> dict[str, Any]:
        """Preserve the original stream and envelope identity for retained sibling work."""
        return {"envelope": envelope.to_fields(),
                "stream": work.payload.get("stream"),
                "stream_id": work.payload.get("stream_id"),
                "part": part}

    async def _finish_silent(
        self, work: Any, envelope: Envelope, *, reason: str, state: str,
        unit: str | None, absorbed: bool,
    ) -> None:
        """Keep observation obligations independent when the utterance ends silently."""
        observation_status: str | None = None
        if envelope.observation is not None:
            if not absorbed:
                # A room that is not absorbed never persists evidence —
                # the observation-only lane's own admission rule. A
                # legitimate non-admission, not a retained failure.
                observation_status = "refused:scope_refused"
            else:
                status = await self._append_observation(work, envelope, unit=unit)
                if status is None:
                    return  # the append's failure already finished the work
                observation_status = status
        retained_observation = (
            observation_status is not None
            and observation_status not in ("ok", "refused:scope_refused"))
        async with self._store._engine.begin() as conn:
            await self._store.set_event_state(
                conn, envelope.event_id, state, reason=reason,
                admission=({"observation": observation_status}
                           if envelope.observation is not None else None))
            if retained_observation:
                await self._store.retain_obligation(
                    conn, event_id=envelope.event_id, kind="ingest",
                    ordinal=91, platform=work.platform,
                    account_key=work.account_key,
                    conversation_id=work.conversation_id,
                    payload=self._obligation_payload(work, envelope, part="observation"),
                    result={"reason": observation_status})
            ok = await self._store.finish_work(
                conn, work.id, generation=work.generation, state=state,
                result=self._attempt_patch(work, state, {
                    "outcome": reason, "observation": observation_status}))
        if ok:
            self._emit_terminal(work, state)
            if retained_observation:
                attempt = self._attempts.get(work.id)
                bt.lifecycle(self._metrics, "failed_retained",
                             platform=work.platform,
                             event_id=envelope.event_id,
                             outcome="observation_refused",
                             trace=attempt[1] if attempt else None)
            await self._ack(work)

    async def _run_observation_ingest(
        self, work: Any, envelope: Envelope, payload: dict[str, Any],
    ) -> None:
        """Recheck room admission before storing observation-only envelopes."""
        async def finish(state: str, result: dict[str, Any],
                         reason: str | None = None) -> None:
            async with self._store._engine.begin() as conn:
                await self._store.set_event_state(
                    conn, envelope.event_id, state, reason=reason)
                ok = await self._store.finish_work(
                    conn, work.id, generation=work.generation,
                    state=state, result=self._attempt_patch(
                        work, state, result))
            if ok:
                self._emit_terminal(work, state)
                await self._ack(work)

        if self._observations is None:
            await finish("failed_retained", {}, reason="observation store unwired")
            return
        room = (self._allowlist.conversation(
                    work.platform, work.conversation_id)
                if self._allowlist is not None else None)
        if room is None or not room.absorbed:
            await finish("intentional_skip",
                         {"reason": "scope_refused"}, reason="scope_refused")
            return
        unit = room.unit
        if payload.get("observation_row_id") is not None:
            # Replay of a committed append: the marker committed WITH the
            # row and its downstream obligations — nothing to redo.
            await finish("done", {"outcome": "recorded",
                                  "observation_row_id":
                                  payload["observation_row_id"]})
            return
        try:
            obs = observation_from_dict(
                envelope.observation or {},
                expect_scope=self._observation_scope(work))
        except (ValueError, KeyError, TypeError) as exc:
            # A malformed wire contract is a RETAINED FAILURE, never a silent
            # successful consumption (docs/design/platform/README.md):
            # the event says what it could not record, durably, for an operator to read.
            await finish("failed_retained",
                         {"reason": "malformed_observation"},
                         reason=f"malformed observation: {exc}")
            return
        status = await self._append_observation(work, envelope, unit=unit,
                                                observation=obs)
        if status is None:
            return  # append failed; the work was finished inside
        if status != "ok":
            # A deterministic refusal (unsupported kind, kind/scope
            # mismatch) is likewise a retained failure — the source
            # event stays inspectable instead of reading as consumed.
            await finish("failed_retained", {"reason": status},
                         reason=status)
            return
        await finish("done", {"outcome": "recorded"})

    def _observation_scope(self, work: Any) -> SourceScope:
        """Use the claimed work row as authority for platform, account and conversation."""
        return SourceScope(
            platform=work.platform, account_key=work.account_key,
            conversation_id=work.conversation_id, thread="")

    async def _append_observation(
        self, work: Any, envelope: Envelope, *, unit: str | None,
        observation: Any | None = None,
        sibling_message: Any | None = None,
        sibling_row_id: int | None = None,
        sibling_person_id: str | None = None,
    ) -> str | None:
        """Commit observations and obligations together. None means write failure handled here."""
        from nora.infra.sql.observations import resolve_target_message_id

        if self._observations is None:
            # An unwired store cannot establish that no observation exists.
            return "unavailable:observation store unwired"
        try:
            obs = observation or observation_from_dict(
                envelope.observation or {},
                expect_scope=self._observation_scope(work))
        except (ValueError, KeyError, TypeError) as exc:
            return f"refused:malformed observation: {exc}"
        if self._onboarding is not None:
            self._onboarding.notify_observation(obs)
        if envelope.kind not in V1_KINDS and envelope.kind != obs.object_kind:
            # Payload-kind consistency: a typed envelope names the object
            # kind it carries; a mismatch is a malformed source event.
            return (f"refused:envelope kind {envelope.kind} != observation "
                    f"{obs.object_kind}")
        target_message_id = await resolve_target_message_id(
            self._store._engine, platform=work.platform,
            conversation_id=work.conversation_id, target=obs.target,
            target_author_id=obs.target_author_id)
        async def hook(conn: Any, obs_id: int) -> None:
            # Committed WITH the observation row: the replay marker. A kill after
            # this commit resumes from the marker; a kill before it replays the
            # append, which dedupes.
            await self._store.patch_event(conn, envelope.event_id, {"observation_row_id": obs_id})

        try:
            await self._observations.append(
                observation=obs, event_id=envelope.event_id,
                source_digest=canonical_digest(envelope.source_key),
                target_message_id=target_message_id,
                delivered_message_id=sibling_row_id, tx_hook=hook)
        except Exception:
            log.exception("observation append failed for event %s",
                          envelope.event_id)
            state = ("retryable_failure" if work.attempts < 5
                     else "failed_retained")
            ok = await self._finish(work, state, {"reason": "append_failed"})
            if ok and state == "failed_retained":
                await self._ack(work)
            return None
        # `None` is the source-digest dedupe answer: the row (and its hook)
        # committed on an earlier attempt — nothing to redo.
        return "ok"

    # ---- turn --------------------------------------------------------------

    async def _run_turn(self, work: Any, slot_key: tuple[str, str]) -> None:
        payload = work.payload
        owner = ActionOwner(kind="work", id=f"w-{work.id}",
                            generation=work.generation)
        # No blind resend/replay: an earlier attempt that RESERVED or STARTED
        # an action may already have effected it — retain uncertainty instead
        # of running a second model turn.
        prior = await self._store.owner_actions("work", f"w-{work.id}")
        if any(a["state"] in ("started", "confirmed", "uncertain") for a in prior):
            if await self._finish(
                    work, "uncertain",
                    {"reason": "prior attempt started an action"}):
                await self._ack(work)
            return
        persisted = (work.result or {}).get("admission")
        request = EngagementRequest(
            message=message_from_dict(payload["message"]),
            decision=_decision_from_dict(payload["decision"]),
            tag_id=payload["tag_id"],
            # Older work rows default to an ordinary tag.
            occasion=payload.get("occasion", "tag"),
            message_row_id=payload.get("message_row_id"),
        )
        adapter = self._adapters.get(work.platform)
        bound = (adapter.bind_owner(owner)
                 if adapter is not None and hasattr(adapter, "bind_owner")
                 else adapter)

        async def sink(verdict: str) -> None:
            # AWAITED inside run_durable before any effect: the verdict is
            # durable before the turn may send.
            async with self._store._engine.begin() as conn:
                await self._store.record_admission(
                    conn, work.id, generation=work.generation,
                    admission={"verdict": verdict})

        queue_link = None
        attempt = self._attempts.get(work.id)
        if attempt is not None and attempt[0] is work:
            queue_link = {
                "attempt": attempt[1],
                "event_id": work.event_id or "",
                "attempt_id": bt.attempt_identity(work.id, work.generation),
                "queue_wait_ms": _queue_wait_ms(work.payload),
            }
        disposition = await self._engagement.run_durable(
            request, bound_adapter=bound, persisted_admission=persisted,
            admission_sink=sink, queue_link=queue_link, slot_key=slot_key)
        # A vetoed turn is terminal the same way a silent one is — the guards
        # refused, and a re-run would pay a model call to refuse again.
        if disposition in ("message_send", "recovered", "silent", "vetoed"):
            state, result = "done", {"tag_id": payload["tag_id"],
                                     "disposition": disposition}
        elif disposition in ("rejected", "queue_full"):
            state, result = "intentional_skip", {"admission": disposition}
        else:
            # llm_error/handler_error: retried while attempts remain; the
            # started-action fence above keeps a reclaim from replaying a
            # turn whose effect may already have landed.
            state = ("failed_retained" if work.attempts >= 5
                     else "retryable_failure")
            result = {"disposition": disposition}
        ok = await self._finish(work, state, result)
        if ok and state in WORK_TERMINAL:
            # Retry a lost acknowledgement after durable ingest handoff.
            await self._ack(work)

    # ---- deferred kinds -----------------------------------------------------

    def _current_room(self, work: Any, absorbed: bool) -> tuple[Any, str | None]:
        """Require current admission in the original unit so old data cannot follow a move."""
        if not absorbed or self._allowlist is None:
            return None, "room not absorbed"
        room = self._allowlist.conversation(work.platform, work.conversation_id)
        if room is None:
            return None, "room not listed"
        if not room.absorbed:
            return None, "room not absorbed"
        if room.unit != work.payload.get("unit"):
            return None, "unit binding moved"
        return room, None

    async def _run_stimulus(self, work: Any) -> None:
        await self._finish(work, "intentional_skip", {"reason": "stimulus off"})

    async def _run_receipt(self, work: Any) -> None:
        """Handle legacy rows only because the bridge owns queued receipts at enqueue."""
        await self._finish(work, "intentional_skip",
                           {"reason": "receipt is bridge-owned"})

    async def _run_debrief(self, work: Any) -> None:
        if self._debrief is None:
            # A persisted obligation means debrief was ENABLED at enqueue time
            # — "off" here is a missing collaborator, a failure to surface,
            # not a silence to bless.
            await self._finish(work, "failed_retained",
                               {"reason": "debrief collaborator missing"})
            return
        await self._debrief(work.payload)
        await self._finish(work, "done", {})

    def stop(self) -> None:
        self._stop.set()
