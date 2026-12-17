"""Drive the real App through bridge admission, scheduled wakes, delivery and correction on a live
clock. Preserve declared actors, sources and clocks. The driver owns lifecycle and SQL completion
signals while cases own external models and services."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from nora.domain.models import NormalizedMessage, PersonRef
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.engine import bind_sql_clock, create_sql_engine
from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.schema import (
    BRIDGE_ACTION,
    BRIDGE_EVENT,
    BRIDGE_WORK,
    MESSAGES,
    REMINDERS,
)
from nora.infra.sql.stimuli import SqlStimulusStore
from nora.platform.bridge.envelope import Envelope, canonical_source_key
from nora.platform.bridge.queue import StreamProducer
from nora.platform.bridge.rehydrate import message_from_dict, message_to_dict
from nora.subject.effects import graph_wake_passes, prepare_effect_reads
from nora.subject.eval_evidence import EvidenceError
from nora.subject.wake_census import wake_wait_diagnostic

if TYPE_CHECKING:
    from nora.config import Config
    from nora.subject.obtain import SemanticClock

log = logging.getLogger(__name__)
# Bound on the census read that explains a claim-wait timeout; it must not hang the timeout.
_DIAGNOSTIC_SECONDS = 5.0
_STOP_SECONDS = 30.0
_BRIDGE_START_SECONDS = 15.0

#: The typed `outcome` a declared input's event carries when admission itself
#: declined it (`bridge_event.state == "intentional_skip"`).
DECLINED_AT_ADMISSION = "declined_at_admission"


def envelope(
    reader: Any, room: str, timestamp: int, *,
    body: str = "Generated bridge admission input.", tagged: bool = False,
) -> Envelope:
    """One inbound bridge envelope, shaped the way the platform emits it."""
    source = canonical_source_key(
        "signal", reader._account_key, room, "message", str(timestamp))
    message = NormalizedMessage(
        "signal", room, "group", "+852111", "Miles", timestamp, body,
        {"dataMessage": {"message": body}}, message_id=str(timestamp),
        mentions=frozenset({"generated-self"}) if tagged else frozenset())
    return Envelope(
        platform="signal", account_key=reader._account_key, kind="message",
        source_key=source, event_id="generated-admission", conversation_id=room,
        conversation_type="group", sender_id="+852111", sender_name="Miles",
        sent_ms=timestamp, received_ms=timestamp,
        queued_ms=int(time.time() * 1000),
        time_quality="upstream", message=message_to_dict(message), admission_rev=1)


def message_envelope(
    subject: Any, reader: Any, sender: PersonRef, text: str, *, mention: bool,
    event_id: str, stamp: int,
) -> Envelope:
    """Journal a declared case's sender, mentions and clock. Keep the stimulus span current so the
    carrier parents bridge spans to it."""
    platform, room = subject.room
    ids = subject.deps.persons.platform_ids(platform, sender.person_id)
    if not ids:
        raise EvidenceError("the case sender has no account on the case platform")
    account = min(ids, key=lambda value: (not value.startswith("+"), value))
    mentions = (frozenset({subject.deps.registry.identity_for(platform).primary})
                if mention else frozenset())
    message = NormalizedMessage(
        platform, room, "group", account, sender.name, stamp, text,
        {"dataMessage": {"message": text}}, message_id=str(stamp), mentions=mentions)
    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier)
    return Envelope(
        platform=platform, account_key=reader._account_key, kind="message",
        source_key=canonical_source_key(
            platform, reader._account_key, room, "message", f"{stamp}:{event_id}"),
        event_id=event_id, conversation_id=room, conversation_type="group",
        sender_id=account, sender_name=sender.name, sent_ms=stamp, received_ms=stamp,
        queued_ms=stamp, time_quality="upstream", message=message_to_dict(message),
        admission_rev=1, trace=carrier)


def declared_envelope(fields: Any) -> Envelope:
    """Decode once into a production envelope and check utterance and canonical source identity
    against it. Use fixed refusal causes so private values never reach plan errors."""
    if not isinstance(fields, dict):
        raise ValueError("a declared journey input is not an envelope object")
    allowed = set(Envelope.__dataclass_fields__) | {"v"}
    if set(fields) - allowed:
        raise ValueError("a declared journey input carries unknown fields")
    try:
        declared = Envelope.from_fields(dict(fields))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "a declared journey input is not a valid production envelope"
        ) from exc
    try:
        source = canonical_source_key(
            declared.platform, declared.account_key, declared.conversation_id,
            declared.kind, declared.source_key.rsplit("\x1f", 1)[-1])
    except ValueError as exc:
        raise ValueError(
            "a declared journey input's source key is not canonical") from exc
    if source != declared.source_key:
        raise ValueError(
            "a declared journey input's source key contradicts its identity")
    if declared.message is None:
        raise ValueError("a declared journey input carries no message")
    try:
        message = message_from_dict(declared.message)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError(
            "a declared journey input carries no valid message") from exc
    if not message.body.strip():
        raise ValueError("a declared journey input's message body is empty")
    if (message.platform != declared.platform
            or message.conversation_id != declared.conversation_id
            or message.conversation_type != declared.conversation_type
            or message.sender_id != declared.sender_id
            or message.sender_name != declared.sender_name
            or message.timestamp != declared.sent_ms):
        raise ValueError(
            "a declared journey input's outer and message identity disagree")
    return declared


def declared_source(declared: Envelope) -> dict[str, Any]:
    """Share actor, event, room and clock identity across judge digests and frozen comparisons.
    Equal text alone cannot identify input."""
    message = message_from_dict(declared.message or {})
    return {
        "platform": declared.platform,
        "account_key": declared.account_key,
        "conversation_id": declared.conversation_id,
        "conversation_type": declared.conversation_type,
        "actor": declared.sender_id,
        "handle": declared.sender_name,
        "event_id": declared.event_id,
        "source_key": declared.source_key,
        "sent_ms": declared.sent_ms,
        "received_ms": declared.received_ms,
        "queued_ms": declared.queued_ms,
        "time_quality": declared.time_quality,
        "message_id": message.message_id,
        "mention_names": sorted(message.mentions),
    }


async def settled_event(
    engine: Any, canonical: Any, task: asyncio.Task, *, cfg: Config,
) -> tuple[Any, Any]:
    """Return the event and settled work. Retained failures and uncertainty are errors. Allow time
    for a real model call and send because turn work settles after both."""
    seconds = cfg.llm.timeout_seconds + 60
    async with asyncio.timeout(seconds):
        while True:
            async with engine.connect() as conn:
                event = (await conn.execute(sa.select(BRIDGE_EVENT).where(
                    BRIDGE_EVENT.c.id == canonical))).mappings().one_or_none()
                work = (await conn.execute(sa.select(BRIDGE_WORK).where(
                    BRIDGE_WORK.c.event_id == canonical))).mappings().all()
            if (event and event["state"] in {"done", "intentional_skip"}
                    and work and all(w["state"] in {"done", "intentional_skip"}
                                     for w in work)):
                break
            if task.done():
                raise EvidenceError("the app stopped before admission settled")
            if any(w["state"] in {"failed_retained", "uncertain"} for w in work):
                raise EvidenceError(f"bridge work failed to settle: {work!r}")
            await asyncio.sleep(0.02)
    if not all(w["state"] in {"done", "intentional_skip"} for w in work):
        raise EvidenceError(f"bridge work failed to settle: {work!r}")
    return event, work


class JourneyDriver:
    """Owns `App.run` and the journey's SQL-visible completion signals."""

    def __init__(self, subject: Any, *, driven: bool = False) -> None:
        """`driven`: the caller schedules every wake and observe tick itself (`run_window`)."""
        from nora.__main__ import App

        self.subject = subject
        runtime = getattr(subject.deps, "bridge_runtime", None)
        if runtime is None:
            raise EvidenceError("the subject composed no bridge runtime")
        self.runtime = runtime
        self.app = App(cfg=subject.cfg, deps=subject.deps, driven=driven)
        self.engine = create_sql_engine(subject.database_url)
        bind_sql_clock(self.engine, subject.deps.clock)
        self.task: asyncio.Task | None = None
        self.opening_wakes: set[tuple[str, str]] | None = None

    def semantic_now_ms(self) -> int:
        """The subject's moving semantic clock, in epoch milliseconds."""
        return int(self.subject.deps.clock().timestamp() * 1000)

    def _require_running(self) -> None:
        if self.task is None or not self.task.done():
            return
        try:
            exc = self.task.exception()
        except asyncio.CancelledError:
            exc = None
        raise EvidenceError(f"the app stopped during the journey: {exc!r}")

    async def rows(self, table: Any) -> list[Any]:
        async with self.engine.connect() as conn:
            result = (await conn.execute(sa.select(table))).mappings().all()
            return list(result)

    async def start(self) -> None:
        await prepare_effect_reads(self.engine, self.subject.environment)
        # The opening cut and live scheduler must see the same committed seed.
        await SqlStimulusStore(self.engine).view(
            unit=self.subject.unit, mode="live", now_ms=self.semantic_now_ms(), limit=1)
        self.opening_wakes = {(row["unit"], row["id"])
                              for row in await graph_wake_passes(self.engine)}
        self.task = asyncio.create_task(self.app.run())
        await self._wait_for_bridge()

    async def _wait_for_bridge(self) -> None:
        connection_error: Exception | None = None
        try:
            async with asyncio.timeout(_BRIDGE_START_SECONDS):
                while True:
                    try:
                        if await self.runtime.redis.exists(self.runtime.readers[0].stream):
                            return
                    except (RedisConnectionError, RedisTimeoutError) as exc:
                        connection_error = exc
                        if self.subject.environment.redis_exit_status is not None:
                            break
                    else:
                        connection_error = None
                    self._require_running()
                    await asyncio.sleep(0.01)
        except TimeoutError:
            pass
        if connection_error is not None:
            chain: list[str] = []
            pending: list[BaseException] = [connection_error]
            seen: set[int] = set()
            while pending:
                error = pending.pop()
                if id(error) in seen:
                    continue
                seen.add(id(error))
                chain.append(f"{type(error).__module__}.{type(error).__qualname__}")
                pending.extend(link for link in (error.__context__, error.__cause__)
                               if link is not None)
            status = self.subject.environment.redis_exit_status
            detail = f"; redis-server exit status {status}" if status is not None else ""
            types = ", ".join(chain)
            raise EvidenceError(f"isolated Redis connection failed ({types}{detail})") from None
        self._require_running()
        raise EvidenceError("the bridge reader never came up") from None

    async def ingress(self, body: str, *, event_id: str,
                      tagged: bool = False) -> tuple[Envelope, Any, Any]:
        """Send generated input through the bridge and return its own admission evidence. Mention
        the generated self so admission decides engagement."""
        reader = self.runtime.readers[0]
        _, room = self.subject.room
        timestamp = self.semantic_now_ms()
        original = envelope(reader, room, timestamp, body=body, tagged=tagged)
        incoming = replace(original, event_id=event_id,
            message={**(original.message or {}), "body": body,
                     "raw": {"dataMessage": {"message": body}}})
        producer = StreamProducer(self.runtime.redis, reader.stream)
        _, canonical = await producer.enqueue(incoming)
        if self.task is None:
            raise EvidenceError("the app never started for this journey")
        event, work = await settled_event(self.engine, canonical, self.task, cfg=self.subject.cfg)
        if event["state"] != "done":
            raise EvidenceError(f"bridge admission ended {event['state']!r}")
        return incoming, dict(event), [dict(row) for row in work]

    def _declared_reader(self, declared: Envelope) -> Any:
        """The reader owning the declared stream; a foreign (platform, account) is unavailable."""
        reader = next((r for r in self.runtime.readers
                       if r._platform == declared.platform
                       and r._account_key == declared.account_key), None)
        if reader is None:
            raise EvidenceError(
                "the declared input names no running bridge reader")
        return reader

    async def ingress_declared(self, declared: Envelope) -> tuple[Envelope, Any, Any]:
        """Use the owning platform and account stream. Preserve declared actor, identity and sent,
        received and queued times through admission. Return explicit declines and raise on
        unexpected states."""
        reader = self._declared_reader(declared)
        producer = StreamProducer(self.runtime.redis, reader.stream)
        _, canonical = await producer.enqueue(declared)
        if self.task is None:
            raise EvidenceError("the app never started for this journey")
        event, work = await settled_event(self.engine, canonical, self.task, cfg=self.subject.cfg)
        admitted = dict(event)
        if event["state"] == "intentional_skip":
            admitted["outcome"] = DECLINED_AT_ADMISSION
        elif event["state"] != "done":
            raise EvidenceError(f"bridge admission ended {event['state']!r}")
        return declared, admitted, [dict(row) for row in work]

    def message_envelope(
        self, sender: PersonRef, text: str, *, mention: bool, event_id: str, stamp: int,
    ) -> Envelope:
        """The case sender's message for this subject's Signal room and bridge reader."""
        platform, _ = self.subject.room
        reader = next((r for r in self.runtime.readers if r._platform == platform), None)
        if reader is None:
            raise EvidenceError("the subject composed no bridge reader for the case room")
        return message_envelope(
            self.subject, reader, sender, text, mention=mention, event_id=event_id, stamp=stamp)

    async def _owner_actions(self, owner: str) -> list[Any]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(sa.select(BRIDGE_ACTION).where(
                BRIDGE_ACTION.c.owner_kind == "work",
                BRIDGE_ACTION.c.owner_id == owner,
            ))).mappings().all()
            return [dict(row) for row in rows]

    async def _work_row(self, work_id: int) -> dict[str, Any] | None:
        async with self.engine.connect() as conn:
            row = (await conn.execute(sa.select(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == work_id))).mappings().one_or_none()
            return None if row is None else dict(row)

    async def wait_turn_settled(self, turn: dict[str, Any] | None, *,
                                seconds: float) -> list[Any]:
        """Track actions by durable work ID because zero actions can mean pending work or terminal
        non-delivery. A terminal send requires owned evidence. Accept a work row or its admission
        context."""
        if turn is None:
            return []
        if "work" in turn or "event" in turn:
            work_rows = turn.get("work") or []
            turn_work = next((w for w in work_rows if w.get("kind") == "turn"), None)
            if turn_work is None:
                admission = ((turn.get("event") or {}).get("admission")
                             if isinstance(turn.get("event"), dict) else None)
                if isinstance(admission, dict) and admission.get("engage") is False:
                    return []
                raise EvidenceError("an engaged admission produced no turn work")
        else:
            turn_work = turn
        if turn_work is None or turn_work.get("id") is None:
            raise EvidenceError("turn settlement requires its admission work identity")
        owner = f"w-{int(turn_work['id'])}"
        terminal = {"confirmed", "rejected", "uncertain"}
        async with asyncio.timeout(seconds):
            while True:
                self._require_running()
                actions = await self._owner_actions(owner)
                if actions and all(row["state"] in terminal for row in actions):
                    return actions
                work = await self._work_row(int(turn_work["id"]))
                if work is not None and work["state"] in {"done", "intentional_skip"}:
                    result = work.get("result") or {}
                    disposition = result.get("disposition")
                    if not actions:
                        if (work["state"] == "intentional_skip"
                                or disposition in {"silent", "vetoed"}):
                            # Settlement needs the terminal reason, not the initial queue verdict.
                            turn_work.update(work)
                            return []
                        if disposition in {"reply_send", "message_send", "recovered"}:
                            raise EvidenceError(
                                f"turn work {work['id']} ended {disposition!r} "
                                "without owned action evidence")
                await asyncio.sleep(0.05)

    async def wake_admission(
        self, target: str, clock: SemanticClock, advance: Callable[[datetime, str], None],
    ) -> None:
        """Advance between publication stops until production owns the target wake."""
        poller = self.subject.deps.wake_poller
        if poller is None:
            raise EvidenceError("wake_closed: wake poller unavailable")
        unit = self.subject.unit
        config = self.subject.cfg.cognition
        try:
            while True:
                self._require_running()
                if await poller.advance_to_admission(
                    unit, target, clock, advance,
                ):
                    return
                await asyncio.sleep(min(config.tick_seconds, 1.0))
        except ValueError as exc:
            raise EvidenceError(f"wake_closed: {exc}") from exc

    async def wait_graph_claim_closed(
        self, *, unit: str, platform: str, conversation_id: str,
        platform_message_id: str | None, sent_ms: int, seconds: float,
    ) -> dict[str, Any]:
        """Match closure through the input's message identity so unrelated restored or same-text
        claims cannot satisfy it."""
        claim = GRAPH_STIMULUS_CLAIM.c
        message_identity = (MESSAGES.c.platform_message_id == platform_message_id
                            if platform_message_id is not None
                            else MESSAGES.c.ts == sent_ms)
        stmt = sa.select(claim.pass_id, claim.graph_id, claim.state).join_from(
            GRAPH_STIMULUS_CLAIM, MESSAGES,
            (claim.graph_id == MESSAGES.c.graph_id)
            & (claim.unit == MESSAGES.c.unit),
        ).where(claim.claimant == "wake", claim.unit == unit,
                MESSAGES.c.platform == platform,
                MESSAGES.c.conversation_id == conversation_id,
                message_identity, visible_message_parent())
        deadline = asyncio.timeout(seconds)
        try:
            async with deadline:
                while True:
                    self._require_running()
                    async with self.engine.connect() as conn:
                        rows = [dict(row) for row in
                                (await conn.execute(stmt)).mappings().all()]
                    if any(row["state"] in {"parked", "released"} for row in rows):
                        raise EvidenceError("the expected graph wake claim released or parked")
                    closed = [row for row in rows if row["state"] == "closed"]
                    if closed:
                        return closed[0]
                    await asyncio.sleep(0.05)
        except TimeoutError as exc:
            if not deadline.expired():
                raise  # a read's own timeout, not this wait's deadline
            raise TimeoutError(await self._claim_wait_timeout(
                unit=unit,
                match="platform_message_id" if platform_message_id is not None else "sent_ms",
                seconds=seconds)) from exc

    async def _claim_wait_timeout(self, *, unit: str, match: str, seconds: float) -> str:
        try:
            census = await asyncio.wait_for(
                wake_wait_diagnostic(self.engine, unit), _DIAGNOSTIC_SECONDS)
        except Exception as exc:  # noqa: BLE001 -- the read that explains a timeout never hides it
            census = {"unit": unit, "census": f"unavailable: {type(exc).__name__}"}
        diagnostic = {"expected": {"match": match}, **census}
        return (f"the expected graph wake claim did not close within {seconds:g}s; "
                f"wake diagnostic {json.dumps(diagnostic, sort_keys=True, separators=(',', ':'))}")

    async def wait_delivery(self, *, seconds: float = 30) -> None:
        """Every queued bridge action confirmed and every reminder `done`."""
        async with asyncio.timeout(seconds):
            while True:
                self._require_running()
                actions = await self.rows(BRIDGE_ACTION)
                reminders = await self.rows(REMINDERS)
                if any(row["state"] == "failed" for row in reminders):
                    raise EvidenceError(f"a reminder failed: {reminders!r}")
                if (actions and reminders
                        and all(row["state"] == "confirmed" for row in actions)
                        and all(row["state"] == "done" for row in reminders)):
                    return
                await asyncio.sleep(0.05)

    async def stop(self) -> None:
        """The one teardown: end the app task, shut the app down, release the
        engine — a task that already failed still gets its shutdown."""
        try:
            if self.task is not None:
                task, self.task = self.task, None
                task.cancel()
                # wait_for can itself wait forever for a swallowed cancellation.
                done, _ = await asyncio.wait({task}, timeout=_STOP_SECONDS)
                if not done:
                    task.cancel()
                elif not task.cancelled():
                    task.exception()  # _require_running reports the drive failure.
                try:
                    async with asyncio.timeout(_STOP_SECONDS):
                        await self.app.shutdown()
                except TimeoutError as exc:
                    raise EvidenceError(
                        "journey shutdown exceeded bound (app state=closing)") from exc
                if not done:
                    raise EvidenceError("journey stop exceeded bound (app state=cancelling)")
        finally:
            await self.engine.dispose()

    async def __aenter__(self) -> JourneyDriver:
        try:
            await self.start()
        except BaseException:
            # A failed or cancelled start still owns the app task it created
            # and the engine; unwind through the same stop a clean exit
            # takes, then let the original failure surface.
            try:
                await self.stop()
            except BaseException:
                # The start failure leads; a cleanup failure is logged, never
                # substituted for it.
                log.exception("journey start cleanup failed")
            raise
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        # A body cancelled mid-drive still finishes its own teardown;
        # `asyncio.wait` never cancels the cleanup task.
        cleanup = asyncio.create_task(self.stop())
        cancelled: asyncio.CancelledError | None = None
        # Stop waits on the app, then on its shutdown, then disposes the engine:
        # one interval each. A caller's cancellation cannot restart the deadline.
        deadline = time.monotonic() + 3 * _STOP_SECONDS
        while not cleanup.done():
            try:
                await asyncio.wait({cleanup}, timeout=deadline - time.monotonic())
            except asyncio.CancelledError as caught:
                cancelled = caught
                continue
            if not cleanup.done():
                cleanup.cancel()
                teardown: BaseException | None = EvidenceError(
                    "journey teardown exceeded bound (app state=closing)")
                break
        else:
            teardown = (asyncio.CancelledError() if cleanup.cancelled()
                        else cleanup.exception())
        if cancelled is not None:
            if teardown is not None:
                log.error("journey teardown failed during cancellation: %r",
                          teardown)
            raise cancelled
        if teardown is not None:
            # The drive's own failure is the one to surface; a teardown
            # failure beside it is reported, never substituted for it.
            if exc is None:
                raise teardown
            log.error("journey teardown failed beside the drive failure: %r", teardown)
