"""Drain the fsynced journal in FIFO order so new events cannot pass recovered work during outages.
Execute only after reservation. A failed terminal write cannot establish success. Keep receipt
grants separate for direct and group messages. Rooms alone grant capture, never a receipt."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Any, Protocol

from nora.domain.actions import ActionOwner
from nora.domain.lineage import room_ref
from nora.domain.link_commands import link_command
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.memory import ActAuthority, EffectRecorder, Outcome
from nora.obs.tracing import failed
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.actions import stored_request, validate_owner
from nora.platform.bridge.envelope import Envelope, canonical_digest
from nora.platform.bridge.intake import EventSetAside, IntakeProducer
from nora.platform.bridge.journal import (
    JOURNAL_RETRY_SECONDS,
    Journal,
    JournalError,
    ShorterJournal,
)
from nora.platform.bridge.projection import BridgePlacementError
from nora.platform.bridge.queue import StreamProducer

log = logging.getLogger("nora.bridge.service")

#: Blocked-head and parked-receipt cadence — short enough that a recovered
#: outage drains promptly, long enough not to spin (Signal's REPLAY_RETRY).
REPLAY_RETRY_SECONDS = 2.0


def resolve_clockless_transition(
    journal: Journal, key: str, state: str,
) -> tuple[str | None, None]:
    """Reuse recorded identity only for repeated state. Without a revision, changed or unknown state
    cannot distinguish replay from a new transition and returns two None values."""
    last = journal.transition_ledger().get(key)
    if last is not None and last[0] == state and last[1] > 0:
        upstream = last[2] if last[2] else f"l:{key}:{state}:{last[1]}"
        return upstream, None
    return None, None


def commit_transition(
    journal: Journal, key: str, state: str, upstream: str,
) -> dict[str, Any]:
    """Commit the proven upstream revision with its event in one journal record. Same state
    replays the recorded seq and a change increments it, so add/remove/add stays three events."""
    last = journal.transition_ledger().get(key)
    last_state, last_seq = (last[0], last[1]) if last is not None else ("", 0)
    seq = last_seq if last_state == state and last_seq > 0 else last_seq + 1
    return {"key": key, "state": state, "seq": seq, "upstream": upstream}


class ActionReply:
    """confirmed: the call provably landed; rejected: a definitive refusal; unsupported: no such op;
    unavailable: unreachable before any effect; conflict: the id was spent on another request;
    uncertain: the call was or may have been made and its result is unproven, never a success."""

    def __init__(
        self, state: str, *, kind: str = "", message: str = "",
        platform_ref: str | None = None, platform_ms: int | None = None,
        message_id: int | None = None,
        platform_refs: tuple[str, ...] = (),
    ) -> None:
        self.state = state
        self.kind = kind
        self.message = message
        self.platform_ref = platform_ref
        self.platform_ms = platform_ms
        self.message_id = message_id
        self.platform_refs = tuple(platform_refs)


class _Executor(Protocol):
    """The platform's real effect — SDK semantics (mention resolution,
    rate-limit honesty, reaction endpoints) live behind it, never in this
    module. Answers the same `ActionReply` vocabulary."""

    async def __call__(self, action: Mapping[str, Any]) -> ActionReply: ...


def _reply_from_row(row: Mapping[str, Any]) -> ActionReply:
    error = row.get("error") or {}
    return ActionReply(
        str(row["state"]), kind=str(error.get("kind") or ""),
        message=str(error.get("message") or ""),
        platform_ref=row.get("platform_ref"),
        platform_refs=tuple(row.get("platform_refs") or ()),
        platform_ms=row.get("platform_ms"),
        message_id=row.get("message_id"))


def receipt_via(
    proj: Mapping[str, Any], *, conversation_id: str, conversation_type: str,
    sender_id: str, mentions: set[str], quote_author_id: str | None,
    body: str, self_ids: set[str],
) -> str:
    """Recheck grants before each receipt effect so revocation takes effect. An empty addressing
    result denies the action, and an empty self-id set denies the group half."""
    if not proj.get("receipt_emoji"):
        return ""
    if conversation_type == "dm":
        return ("dm" if sender_id in set(proj.get("dm_allowed_senders") or ())
                else "")
    senders = (proj.get("room_receipt_senders") or {}).get(conversation_id)
    if not senders:
        return ""  # no map entry → no group receipts for this room
    if "*" not in senders and sender_id not in senders:
        return ""
    own = ({str(s) for s in self_ids} | set(
        proj.get("self_aliases") or ())) - {""}
    if not own:
        return ""
    if own & mentions:
        return "mention"
    if quote_author_id and quote_author_id in own:
        return "reply"
    if any(t and t in (body or "")
           for t in proj.get("deterministic_triggers") or ()):
        return "trigger"
    return ""


def admitted(proj: Mapping[str, Any], *, conversation_id: str,
             sender_id: str, conversation_type: str) -> bool:
    """The CAPTURE decision — `enabled` + room membership; a DM additionally
    needs `dm_allowed_senders`. Admission never implies a receipt grant."""
    if not proj.get("enabled"):
        return False
    if conversation_id in set(proj.get("rooms") or ()):
        return True
    return (conversation_type == "dm"
            and sender_id in set(proj.get("dm_allowed_senders") or ()))


def admits_command(
    proj: Mapping[str, Any], first_account: Callable[[], Mapping[str, Any]],
    message: NormalizedMessage,
) -> bool:
    """Whether this is one of the two private messages of a first account, from somebody who may
    send it now. It opens nothing else: no other message of theirs, no receipt and no bytes.
    `first_account` reads what the publisher wrote beside the list, for such a message alone."""
    command = link_command(message) if proj.get("enabled") else None
    if command is None:
        return False
    opened = first_account()
    if command == "unlink":
        senders = opened.get("unlink_senders")
        return isinstance(senders, list) and message.sender_id in senders
    until = opened.get("link_until_ms")
    return type(until) is int and int(time.time() * 1000) < until


def receipt_intent_ids(journal: Journal) -> frozenset[str]:
    """Resolve receipt authority through all IDs of the journaled intent. A record that fails to
    replay counts as no intent."""
    ids: set[str] = set()
    for record in journal.recover():
        fields = record.get("envelope")
        if not isinstance(fields, dict):
            continue
        try:
            env = Envelope.from_fields(fields)
        except (KeyError, TypeError, ValueError):
            continue
        if not env.receipt:
            continue
        ids.add(env.event_id)
        ids.add(canonical_digest(env.source_key))
    return frozenset(ids)


class JournalPublisher:
    """Drain live and replayed entries through one FIFO head. Retry that head on a failed hand-over
    so newer events never overtake it. Over `intake` the head also moves past an event set aside,
    and its place is saved after each event."""

    def __init__(
        self, *, journal: Journal, producer: StreamProducer | IntakeProducer,
        on_enqueued: Callable[[Envelope, str], Awaitable[None]] | None = None,
        retry_pending: Callable[[], Awaitable[None]] | None = None,
        has_pending: Callable[[], bool] = lambda: False,
        metrics: Any | None = None,
    ) -> None:
        self._journal = journal
        self._producer = producer
        self._on_enqueued = on_enqueued
        self._retry_pending = retry_pending
        self._has_pending = has_pending
        self._metrics = metrics
        self._offset = 0
        self._again = 0  # how many of the first lines are only sent again
        self._shorter: tuple[ShorterJournal, asyncio.Future[None]] | None = None
        self._blocked = self._unread = False
        self._stop = asyncio.Event()
        self._dirty = asyncio.Event()

    @property
    def offset(self) -> int:
        return self._offset

    def report(self) -> dict[str, Any]:
        """What the bridge's health says of its hand-over: nothing for the queue."""
        return self._producer.report() if isinstance(self._producer, IntakeProducer) else {}

    def _passed(self, record: dict[str, Any]) -> None:
        """Save how far the journal is handed over; a save that fails only means repeats."""
        if isinstance(self._producer, IntakeProducer):
            try:
                self._producer.spool.save_position(self._offset, record)
            except OSError as exc:
                log.warning("intake position not saved (%s)", type(exc).__name__)

    def wake(self) -> None:
        self._dirty.set()

    def stop(self) -> None:
        self._stop.set()
        self._dirty.set()

    async def shorten(self, shorter: ShorterJournal) -> None:
        """Have the shorter journal put in place between two passes, when no pass counts by the
        old one. Raises when it could not be; a cancelled wait leaves the journal as it is."""
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._shorter = shorter, done
        self.wake()
        try:
            await done
        finally:
            self._shorter = None

    def _take_shorter(self) -> None:
        if self._shorter is None:
            return
        (shorter, done), self._shorter = self._shorter, None
        if done.done():
            return
        try:
            self._journal.put_in_place(shorter)
        except JournalError as exc:
            done.set_exception(exc)
            return
        self._offset -= shorter.gone_before(self._offset)
        self._again -= shorter.gone_before(self._again)
        if isinstance(self._producer, IntakeProducer):
            with contextlib.suppress(OSError, JournalError):  # a lost place only means repeats
                if self._offset:
                    self._passed(self._journal.recover()[self._offset - 1])
                else:
                    self._producer.spool.forget_position()
        done.set_result(None)

    async def _hand_over(self, env: Envelope, *, again: bool) -> str:
        """Hand one event over, in its message's trace; one that is only sent again is counted."""
        if again:
            _sid, canonical_id = await self._producer.enqueue(env)
            if self._metrics is not None:
                self._metrics.inc("nora_bridge_queue_events_total",
                                  platform=env.platform, event="replayed")
            return canonical_id
        with bt.producer_span(
                env.platform, name="queue.enqueue", parent=bt.carried(env.trace),
                event_id=env.event_id, kind=env.kind, queued_ms=env.queued_ms) as carrier:
            sid, canonical_id = await self._producer.enqueue(env)
        bt.lifecycle(
            self._metrics,
            "enqueued" if canonical_id == env.event_id else "duplicate_suppressed",
            platform=env.platform, event_id=env.event_id,
            stream_id=sid, queued_ms=env.queued_ms, trace=carrier)
        return canonical_id

    async def run(self) -> None:
        # A fresh stop flag per run: `stop()` halts the CURRENT loop only,
        # so a supervised respawn after `close()` is a real restart, not a
        # permanently-poisoned event.
        self._stop = asyncio.Event()
        begun = False
        while not self._stop.is_set():
            self._dirty.clear()  # before the reading: what is appended after it wakes this again
            self._take_shorter()
            try:
                records = self._read()
                if not begun:
                    self._again, begun = self._begin(records), True
            except JournalError as exc:
                if not self._unread:
                    log.error("hand-over waits for the journal: %s", exc)
                self._unread = True
                await self._pause(JOURNAL_RETRY_SECONDS)
                continue
            self._unread = False
            blocked = False
            while self._offset < len(records):
                rec = records[self._offset]
                if "envelope" not in rec:
                    self._offset += 1
                    continue
                env = Envelope.from_fields(rec["envelope"])
                try:
                    canonical_id = await self._hand_over(
                        env, again=self._offset < self._again and not self._blocked)
                except EventSetAside:
                    self._offset += 1
                    self._passed(rec)
                    continue
                except Exception as exc:  # noqa: BLE001 — any enqueue failure stops the head
                    if not self._blocked:  # an outage is told once, not at every try
                        log.warning("hand-over stopped (%s); the journal keeps what waits and it "
                                    "is tried again", type(exc).__name__)
                    self._blocked = blocked = True
                    break
                self._blocked = False
                self._offset += 1
                if self._on_enqueued is not None:
                    await self._on_enqueued(env, canonical_id)
                self._passed(rec)
            if 0 < self._again <= self._offset:
                log.info("journal handed over again after the start: %d entries", self._again)
                self._again = 0
            if self._retry_pending is not None:
                await self._retry_pending()
            if isinstance(self._producer, IntakeProducer):
                try:
                    await self._producer.resend_set_aside()
                except Exception as exc:  # noqa: BLE001 — the set-aside file stays as it was
                    log.warning("intake resend stopped (%s)", type(exc).__name__)
            if self._stop.is_set():
                return
            if blocked or self._has_pending():
                # Blocked head OR parked receipts: short cadence — pending
                # work retries without a restart, never on the idle poll.
                await asyncio.sleep(REPLAY_RETRY_SECONDS)
                continue
            await self._pause(JOURNAL_RETRY_SECONDS if self._journal.broken
                              else REPLAY_RETRY_SECONDS * 15)

    async def _pause(self, seconds: float) -> None:
        """Until something is appended, at most so long."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._dirty.wait(), timeout=seconds)

    def _read(self) -> list[dict[str, Any]]:
        """The journal's records, after trying a broken one again."""
        if self._journal.broken:  # a quiet platform writes nothing that would show it mended
            with contextlib.suppress(JournalError):
                self._journal.probe()
        records = self._journal.recover()
        if self._offset > len(records):  # somebody put another file there; a repeat acts once
            self._offset = 0
        return records

    def _begin(self, records: list[dict[str, Any]]) -> int:
        """Find the place in the journal; how many are sent again, all of them over the queue."""
        # The queue's place is not kept. What is sent again is counted, never traced one by one.
        if isinstance(self._producer, IntakeProducer):
            self._offset = self._producer.spool.load_position(records)
        elif not self._offset:
            return len(records)
        return 0


class JournalCaptureSink:
    """Freeze intent before journal append and wake the publisher afterward. Never derive intent
    from current flags on replay because that could grant a new reaction to an old event. `hold`
    keeps in memory what cannot be written, where the platform would not give it again."""

    def __init__(
        self, *, journal: Journal, publisher: JournalPublisher,
        intent_for: Callable[[Envelope], dict[str, str] | None] | None = None,
        metrics: Any | None = None, hold: bool = True,
    ) -> None:
        self._journal, self._hold = journal, hold
        self._publisher = publisher
        self._intent_for = intent_for
        self._metrics = metrics

    def preflight(self) -> None:
        """Prove append+fsync works BEFORE upstream starts receiving —
        a disk-full or unwritable journal refuses the receive window
        rather than capturing events it cannot spool."""
        self._journal.probe()

    async def capture(self, envelope: Envelope, *,
                      transition: dict[str, Any] | None = None) -> bool:
        if self._intent_for is not None:
            # Envelope is frozen — the frozen intent rides a replacement.
            envelope = replace(
                envelope, receipt=self._intent_for(envelope))
        record = {"envelope": envelope.to_fields()}
        # The clockless-transition ledger step commits ON the event's own
        # record — one append+fsync, never a separate row.
        if transition is not None:
            record["transition"] = transition
        self._journal.append(record, hold=self._hold)
        bt.lifecycle(self._metrics, "captured", platform=envelope.platform,
                     event_id=envelope.event_id, kind=envelope.kind,
                     queued_ms=envelope.queued_ms, trace=envelope.trace)
        self._publisher.wake()
        return True

    def note_ambiguous(self, record: dict[str, Any]) -> None:
        """Keep diagnostic evidence for clockless events without inventing transition identities."""
        self._journal.append({"ambiguous": record}, hold=self._hold)
        log.warning("bridge capture retained an ambiguous event")


class DurableActionService:
    """Share one durable action ledger between HTTP requests and bridge-initiated receipts."""

    def __init__(
        self, *, store: SqlBridgeStore, platform: str, account_key: str,
        execute: _Executor,
        receipt_intents: Callable[[], frozenset[str]],
        ops: frozenset[str] | None = None,
        metrics: Any | None = None,
        effects: EffectRecorder | None = None,
        room_unit: Callable[[str], str | None] | None = None,
        ready: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._ready = ready
        self._store = store
        self._platform = platform
        self._account_key = account_key
        self._execute = execute
        self._receipt_intents = receipt_intents
        self._ops = ops
        self._metrics = metrics
        self._effects = effects
        self._room_unit = room_unit

    async def _invoke_action(
        self, action: Mapping[str, Any], execute: _Executor | None = None,
    ) -> ActionReply:
        do = execute or self._execute
        if self._effects is None:
            return await do(action)
        room = str((action["request"].get("target") or {}).get("id") or "")
        try:
            unit = self._room_unit(room) if self._room_unit is not None else None
        except BridgePlacementError:
            return ActionReply("rejected", kind="placement", message="room units unavailable")
        executor = "bridge.typing" if action["op"] == "typing" else "bridge.delivery"
        return await self._effects.invoke(
            executor, f"{self._platform}:{room}", str(action["action_id"]),
            ActAuthority(unit, room=room_ref(self._platform, room)), lambda: do(action),
            judge=lambda result: Outcome(
                "done" if result.state == "confirmed"
                else "failed" if result.state == "rejected" else "uncertain"
            ),
        )

    # ---- HTTP path ---------------------------------------------------------

    async def run(
        self, action: Mapping[str, Any], *, execute: _Executor | None = None,
    ) -> ActionReply:
        """Do one action once, by `execute` when it is given. Its span stands under the request
        that asked for it."""
        aid = str(action.get("action_id") or "")
        op = str(action.get("op") or "")
        r = action.get("request")
        if self._ops is not None and op not in self._ops:
            return ActionReply("rejected", kind="unsupported", message=op)
        try:
            owner = ActionOwner.from_dict(action.get("owner") or {})
        except (KeyError, TypeError, ValueError):
            return ActionReply(
                "rejected", kind="bad_request", message="bad owner")
        if not isinstance(r, dict) or not aid or not op:
            return ActionReply(
                "rejected", kind="bad_request", message="missing field")
        target_id = str((r.get("target") or {}).get("id") or "")
        if not target_id:
            return ActionReply(
                "rejected", kind="bad_request", message="missing target")
        ready = self._ready is None or await self._ready()
        # Refuse BEFORE any effect when the ledger is unreachable — an
        # unrecorded effect is the one thing this API must never produce.
        try:
            async with self._store._engine.begin() as conn:
                verdict_owner = await validate_owner(
                    conn, platform=self._platform,
                    account_key=self._account_key, owner=owner,
                    target_id=target_id,
                    receipt_intents=self._receipt_intents())
                if not verdict_owner.ok or not ready:
                    # What was done under it stands, also after the work that asked for it ended.
                    prior = await self._store.settled_action(
                        conn, action_id=aid, platform=self._platform,
                        account_key=self._account_key, owner_kind=owner.kind,
                        owner_id=owner.id, request=stored_request(owner, r))
                    if prior is not None:
                        return _reply_from_row(prior)
                    return (ActionReply("unavailable", kind="not_connected")
                            if verdict_owner.ok else ActionReply(
                                "rejected", kind="owner", message=verdict_owner.reason))
                verdict, prior = await self._store.reserve_action(
                    conn, action_id=aid, platform=self._platform,
                    account_key=self._account_key,
                    owner_kind=owner.kind, owner_id=owner.id,
                    owner_generation=owner.generation, op=op, request=r,
                    message_id=verdict_owner.message_id,
                    request_stored=stored_request(owner, r))
        except Exception as exc:  # noqa: BLE001 — boundary catch; logged by type, outcome stays honest
            log.error("action store unavailable: %s", type(exc).__name__)
            return ActionReply(
                "unavailable", kind="store", message="db unreachable")
        if verdict == "replay":
            # Immutable binding on replay: same id + same request + same
            # owner — return the persisted outcome, no second effect.
            return _reply_from_row(prior)  # type: ignore[arg-type]
        if verdict == "conflict":
            return ActionReply(
                "conflict", kind="id_reused", message="action id spent")
        with bt.operation_span("deliver", platform=self._platform, action_id=aid) as sp:
            bt.lifecycle(self._metrics, "delivery_started",
                         platform=self._platform, action_id=aid, trace=bt.span_ref(sp))
            reply = await self._invoke_action(action, execute)
            final = await self._terminal(
                aid, reply.state, platform_ref=reply.platform_ref,
                platform_refs=reply.platform_refs,
                platform_ms=reply.platform_ms,
                error=({"kind": reply.kind, "message": reply.message}
                       if reply.kind else None))
        self._delivery_outcome(aid, op, final, trace=bt.span_ref(sp))
        if final is None:
            # The effect ran but the outcome was NOT persisted — report the
            # retained ambiguity, never a terminal the ledger doesn't hold.
            return ActionReply(
                "uncertain", kind="store",
                message="terminal write failed")
        return ActionReply(
            final, kind=reply.kind, message=reply.message,
            platform_ref=reply.platform_ref, platform_ms=reply.platform_ms,
            platform_refs=reply.platform_refs)

    async def row(self, action_id: str) -> dict[str, Any] | None:
        """The ledger's row of an action of this platform account, None for anybody else's."""
        row = await self._store.action(action_id)
        if (row is None or row["platform"] != self._platform
                or row["account_key"] != self._account_key):
            return None
        return dict(row)

    # ---- internal path (receipt lane) ----------------------------------------

    async def run_owned(
        self, *, action_id: str, owner: ActionOwner, op: str,
        request: dict[str, Any],
        trace: Mapping[str, Any] | None = None,
    ) -> str:
        """Use journaled intent for internal actions because HTTP callers cannot grant that
        authority. Reserve before execution and return only persisted outcomes. Retry an unreachable
        ledger. `trace` is the envelope's, so the act is in its message's trace."""
        try:
            async with self._store._engine.begin() as conn:
                verdict, prior = await self._store.reserve_action(
                    conn, action_id=action_id, platform=self._platform,
                    account_key=self._account_key,
                    owner_kind=owner.kind, owner_id=owner.id,
                    owner_generation=owner.generation, op=op,
                    request=request)
        except Exception as exc:  # noqa: BLE001 — boundary catch; logged by type
            log.error("action store unavailable: %s", type(exc).__name__)
            return "unavailable"
        if verdict == "execute":
            with bt.operation_span(
                    "deliver", platform=self._platform, parent=bt.carried(trace),
                    action_id=action_id) as sp:
                bt.lifecycle(self._metrics, "delivery_started",
                             platform=self._platform, action_id=action_id,
                             trace=bt.span_ref(sp))
                reply = await self._invoke_action({
                    "action_id": action_id, "op": op, "request": request,
                    "owner": {"kind": owner.kind, "id": owner.id,
                              "generation": owner.generation}})
                final = await self._terminal(
                    action_id, reply.state, platform_ref=reply.platform_ref,
                    platform_ms=reply.platform_ms,
                    error=({"kind": reply.kind, "message": reply.message}
                           if reply.kind else None))
            self._delivery_outcome(action_id, op, final, trace=bt.span_ref(sp))
            return final or "unavailable"
        if verdict == "replay" and prior is not None:
            if prior["state"] == "started":
                # Crash between reserve and terminal: outcome unknowable —
                # retain `uncertain`, never resend.
                final = await self._terminal(
                    action_id, "uncertain", error={
                        "kind": "recovery",
                        "message": "outcome unknown after restart"})
                return final or "unavailable"
            return str(prior["state"])
        return verdict  # 'conflict' | 'unavailable'

    def _delivery_outcome(
            self, action_id: str, op: str, final: str | None, *,
            trace: Mapping[str, Any] | None = None) -> None:
        """Count only persisted outcomes at the durable write boundary."""
        if final == "confirmed":
            bt.lifecycle(self._metrics, "delivery_confirmed",
                         platform=self._platform, action_id=action_id, trace=trace)
        elif final != "rejected":
            # `None` (terminal write failed) and `uncertain` BOTH mean the
            # outcome is not provably delivered — the same WARNING event.
            # A persisted `rejected` IS provable: the counter carries it.
            bt.lifecycle(self._metrics, "delivery_uncertain",
                         platform=self._platform, action_id=action_id,
                         reason=final or "terminal_write_failed", trace=trace)
        # `unavailable`/`conflict` persisted terminals and a failed write
        # all mean "not provably delivered" — the counter's vocabulary is
        # the narrower one, so they land on `uncertain`, never a raise.
        bt.action_metrics(
            self._metrics, platform=self._platform, op=op,
            outcome=final if final in bt.ACTION_OUTCOMES else "uncertain")

    # ---- shared terminal CAS -------------------------------------------------

    async def _terminal(
        self, action_id: str, state: str, *,
        platform_ref: str | None = None, platform_ms: int | None = None,
        platform_refs: tuple[str, ...] = (),
        error: dict[str, Any] | None = None,
    ) -> str | None:
        """Preserve settled rows and return None if the terminal write did not land."""
        if state != "confirmed":
            failed(state)
        try:
            async with self._store._engine.begin() as conn:
                return await self._store.action_state(
                    conn, action_id, state, platform_ref=platform_ref,
                    platform_ms=platform_ms, error=error,
                    platform_refs=list(platform_refs) or None)
        except Exception as exc:  # noqa: BLE001 — boundary catch; logged by type
            log.error("terminal write failed: %s", type(exc).__name__)
            failed("terminal_write_failed")
            return None


__all__ = [
    "REPLAY_RETRY_SECONDS",
    "ActionReply",
    "DurableActionService",
    "JournalCaptureSink",
    "JournalPublisher",
    "admits_command",
    "admitted",
    "receipt_intent_ids",
    "receipt_via",
]
