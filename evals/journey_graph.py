"""Scoped, read-only measurements of a journey's canonical graph owners."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count, takewhile
from math import inf, isfinite
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from evals.frontdoor import Admitted, Settled
from nora.app.wake_debrief import debrief_wait_bound
from nora.domain.rollup import room_key
from nora.domain.ticks import TICK_SECONDS, due_tick_of_at, tick_start_ms
from nora.subject import decode_time_trigger
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver, message_from_dict
from nora.subject.obtain import SemanticClock, Subject
from nora.subject.window_run import DEFAULT_MAX_WAKES, connection_clock

_PROACTIVE_TERMINAL = {"closed", "parked"}
_DEBRIEF_TERMINAL = {"settled", "parked"}
_INTENTION_TERMINAL = {"ended"}
_OWNER_TABLE = {
    "proactive_settled": "graph_stimulus_claim",
    "debrief_settled": "debrief_obligation",
    "intention_ended": "intention",
}


def wait_bound(subject: Subject, wait: str) -> float:
    cfg = subject.cfg
    if wait == "wake_closed":
        # Allow one Observe poll before the configured cognition tick and session.
        return TICK_SECONDS + cfg.cognition.tick_seconds + cfg.cognition.session_timeout_seconds
    if wait == "window":
        return DEFAULT_MAX_WAKES * wait_bound(subject, "wake_closed")
    if wait == "proactive_settled":
        # Observe publishes the occurrence, then heartbeat runs and settles it.
        return (TICK_SECONDS + cfg.heartbeat.tick_seconds + 2 * cfg.heartbeat.timeout_seconds
                + cfg.standing.max_slot_hold_seconds)
    if wait == "turn_settled":
        return cfg.llm.timeout_seconds
    debrief = debrief_wait_bound(cfg.cognition, cfg.standing)
    return debrief + TICK_SECONDS if wait == "intention_ended" else debrief


@dataclass(frozen=True, slots=True)
class Cause:
    """A message or window item and the pass identities that this stimulus owns."""

    admitted: Admitted | None = None
    passes: tuple[str, ...] = ()
    attempts: tuple[str, ...] = ()
    source_id: int | None = None
    item_id: str | None = None
    strict_bind: bool = False
    since: datetime | None = None
    until: datetime | None = None

    @classmethod
    def from_receipt(cls, admitted: Admitted | None, settled: Settled) -> Cause:
        since_ms = settled.receipt.get("since_ms")
        until_ms = settled.receipt.get("until_ms")
        since = datetime.fromtimestamp(int(since_ms) / 1000, UTC) if since_ms is not None else None
        until = datetime.fromtimestamp(int(until_ms) / 1000, UTC) if until_ms is not None else None
        if "item_source_id" in settled.receipt:
            return cls(
                None, tuple(str(p) for p in settled.receipt.get("item_passes", ())),
                source_id=int(settled.receipt["item_source_id"]), strict_bind=True,
                since=since, until=until,
            )
        if "window_passes" in settled.receipt:
            return cls(
                None, tuple(str(p) for p in settled.receipt.get("window_passes", ())),
                since=since, until=until,
            )
        pass_id = settled.receipt.get("wake") or settled.receipt.get("pass")
        if pass_id is not None:
            return cls(admitted, (str(pass_id),), tuple(settled.receipt.get("retry_passes", ())))
        if admitted is not None:
            passes = tuple(str(row["payload"]["tag_id"]) for row in admitted.work
                           if row["kind"] == "turn" and row["payload"].get("tag_id"))
            return cls(admitted, passes)
        return cls()


@dataclass(frozen=True, slots=True)
class Ref:
    kind: str
    id: str
    origin: str


async def _rows(
    conn: AsyncConnection, query: str, **params: Any,
) -> list[Mapping[str, Any]]:
    return [dict(row) for row in (await conn.execute(text(query), params)).mappings()]


def _unique(rows: list[Mapping[str, Any]], label: str) -> Mapping[str, Any] | None:
    if len(rows) > 1:
        raise EvidenceError(f"ambiguous {label}")
    return rows[0] if rows else None


class JourneyGraph:
    """Read a trial's unit and bind its named references to exact rows."""

    def __init__(
        self, engine: AsyncEngine, unit: str, room: tuple[str, str], *,
        rooms: tuple[tuple[str, str], ...] = (),
        direct_rooms: frozenset[str] = frozenset(),
    ) -> None:
        self.engine, self.unit, self.room = engine, unit, room
        anchor_key = room_key(*room)
        self._direct_scope = anchor_key in direct_rooms or room[1] in direct_rooms
        scoped: tuple[tuple[str, str], ...]
        if not rooms:
            scoped = (room,)
        elif self._direct_scope:
            scoped = tuple(
                r for r in rooms if room_key(*r) == anchor_key or r == room
            ) or (room,)
        else:
            shared = [
                r for r in rooms
                if room_key(*r) not in direct_rooms and r[1] not in direct_rooms
            ]
            if room not in shared:
                shared.append(room)
            scoped = tuple(shared)
        self.rooms = scoped
        self.room_keys = tuple(dict.fromkeys(room_key(*r) for r in scoped))
        self._direct_refs = (
            tuple(dict.fromkeys((anchor_key, room[1]))) if self._direct_scope else ()
        )
        self._excluded_direct = () if self._direct_scope else tuple(sorted(direct_rooms))
        self._refs: dict[str, Ref] = {}
        self._causes: dict[str, Cause] = {}

    def ref(self, name: str, *kinds: str) -> Ref:
        found = self._refs.get(name)
        if found is None:
            raise EvidenceError("unknown graph reference")
        if kinds and found.kind not in kinds:
            raise EvidenceError("graph reference has the wrong kind")
        return found

    def cause(self, stimulus_id: str) -> Cause:
        try:
            return self._causes[stimulus_id]
        except KeyError:
            raise EvidenceError("unknown graph stimulus reference") from None

    async def message_id(
        self, conn: AsyncConnection, cause: Cause, *, include_sent: bool = False,
    ) -> str | None:
        if cause.source_id is None and cause.item_id is None and cause.admitted is None:
            return None
        platform: str | None = None
        room: str | None = None
        sender: str | None = None
        sent: int | None = None
        native: str | None = None
        if cause.admitted is not None:
            envelope = cause.admitted.envelope
            message = message_from_dict(envelope.message or {})
            platform, room = envelope.platform, envelope.conversation_id
            sender, sent = message.sender_id, message.timestamp
            native = message.message_id or None
        clock_now = connection_clock(conn)
        upper = cause.until
        if clock_now is not None:
            upper = min(upper, clock_now) if upper is not None else clock_now
        until_ms = int(upper.timestamp() * 1000) if upper is not None else None
        row = _unique(await _rows(conn, """
            SELECT graph_id FROM messages
            WHERE unit = :unit
              AND (is_nora = 0 OR (:include_sent AND is_nora = 1 AND delivery_status = 'sent'))
              AND (platform || ':' || conversation_id) = ANY(:rooms)
              AND hidden_at IS NULL AND state = 'live'
              AND NOT nora_graph_revoked(unit, graph_id, 'messages', CAST(id AS text))
              AND (NOT :has_since OR COALESCE(occurred_at, asserted_at) > :since)
              AND (NOT :has_until
                   OR (COALESCE(occurred_at, asserted_at) <= :until AND ts <= :until_ms))
              AND (
                  (:by_source AND id = :source_id)
                  OR (:by_item AND graph_id = :item_id)
                  OR (NOT :by_source AND NOT :by_item
                      AND platform = :platform
                      AND conversation_id = :room
                      AND sender_id = :sender
                      AND ts = :sent
                      AND platform_message_id IS NOT DISTINCT FROM :native)
              )
            """, unit=self.unit, rooms=list(self.room_keys),
            include_sent=include_sent, has_since=cause.since is not None, since=cause.since,
            has_until=upper is not None, until=upper, until_ms=until_ms,
            by_source=cause.source_id is not None, by_item=cause.item_id is not None,
            source_id=cause.source_id, item_id=cause.item_id,
            platform=platform, room=room, sender=sender, sent=sent, native=native),
            "admitted message")
        return row["graph_id"] if row else None

    async def _capture_ids(
        self, conn: AsyncConnection, kind: str, cause: Cause,
    ) -> tuple[str, ...]:
        if kind == "pass":
            return cause.passes
        is_window = (
            cause.since is not None or cause.until is not None or cause.source_id is not None
        )
        if is_window and kind in {"act", "witness"}:
            raise EvidenceError(
                f"{kind} capture requires causal item evidence unavailable on a batch pass",
            )
        if is_window and cause.source_id is None and cause.item_id is None:
            raise EvidenceError("window capture requires causal item evidence")
        item = await self.message_id(conn, cause)
        if kind in {"message", "stimulus"}:
            if cause.strict_bind and not cause.passes:
                return ()
            return (item,) if item is not None else ()
        if kind in {"intention", "claim", "lesson"}:
            has_item_ref = (
                cause.source_id is not None or cause.item_id is not None
                or cause.admitted is not None
            )
            if cause.strict_bind and ((has_item_ref and item is None) or not cause.passes):
                return ()
            require_both = cause.strict_bind and item is not None
            rows = await _rows(conn, """
                SELECT candidate.id FROM (
                    SELECT id, pass, origin_room FROM intention
                    WHERE unit = :unit AND :kind = 'intention'
                      AND NOT nora_graph_revoked(unit, id)
                    UNION ALL
                    SELECT id, pass, origin_room FROM claim
                    WHERE unit = :unit AND :kind <> 'intention'
                      AND (part = 'lesson') = (:kind = 'lesson')
                      AND NOT nora_graph_revoked(unit, id)
                ) AS candidate
                WHERE (NOT :direct_scope OR candidate.origin_room = ANY(:direct_refs))
                  AND (candidate.origin_room IS NULL
                       OR NOT (candidate.origin_room = ANY(:excluded_direct)))
                  AND (
                      (:require_both AND candidate.pass = ANY(:passes) AND EXISTS (
                          SELECT 1 FROM edge WHERE unit = :unit AND type = 'cites'
                            AND src_id = candidate.id AND dst_id = :item
                            AND NOT nora_graph_revoked(unit, id)
                      ))
                      OR (NOT :require_both AND (
                          candidate.pass = ANY(:passes) OR EXISTS (
                              SELECT 1 FROM edge WHERE unit = :unit AND type = 'cites'
                                AND src_id = candidate.id AND dst_id = :item
                                AND NOT nora_graph_revoked(unit, id)
                          )
                      ))
                  )
                LIMIT 2
                """, unit=self.unit, kind=kind, passes=list(cause.passes), item=item,
                require_both=require_both, direct_scope=self._direct_scope,
                direct_refs=list(self._direct_refs),
                excluded_direct=list(self._excluded_direct))
            return tuple(row["id"] for row in rows)
        if kind == "act":
            query = "SELECT id FROM nora_act WHERE unit = :unit AND pass = ANY(:passes) LIMIT 2"
        elif kind == "witness":
            query = ("SELECT graph_id AS id FROM nora_act_outcome "
                     "WHERE unit = :unit AND pass = ANY(:passes) LIMIT 2")
        else:
            raise EvidenceError("unknown graph capture kind")
        passes = (*cause.passes, *cause.attempts) if kind == "act" else cause.passes
        return tuple(row["id"] for row in await _rows(
            conn, query, unit=self.unit, passes=list(passes)) if row["id"] is not None)

    async def record(
        self, stimulus: str, cause: Cause, captures: Mapping[str, str], seconds: float, *,
        poll: bool = True,
    ) -> tuple[str, ...]:
        if self._refs.keys() & captures.keys():
            raise EvidenceError("duplicate graph reference")
        self._causes[stimulus] = cause
        passes = list(cause.passes)
        for name, kind in captures.items():
            try:
                async with asyncio.timeout(seconds):
                    while True:
                        async with self.engine.connect() as conn:
                            ids = await self._capture_ids(conn, kind, cause)
                            if len(ids) > 1:
                                raise EvidenceError("ambiguous graph capture")
                            if ids:
                                self._refs[name] = Ref(kind, ids[0], stimulus)
                                if kind in {"intention", "claim", "lesson"}:
                                    owner = await self._writer_pass(conn, ids[0])
                                    if owner is not None and owner not in passes:
                                        passes.append(owner)
                                break
                        if not poll:
                            raise EvidenceError("graph capture found no canonical row")
                        await asyncio.sleep(0.05)
            except TimeoutError:
                raise EvidenceError("graph capture found no canonical row") from None
        self._causes[stimulus] = Cause(
            cause.admitted, tuple(passes), cause.attempts,
            source_id=cause.source_id, item_id=cause.item_id, strict_bind=cause.strict_bind,
            since=cause.since, until=cause.until,
        )
        return tuple(pass_id for pass_id in passes if pass_id not in cause.passes)

    async def _writer_pass(self, conn: AsyncConnection, row_id: str) -> str | None:
        row = _unique(await _rows(conn, """
            SELECT pass FROM intention WHERE unit = :unit AND id = :id
            UNION ALL SELECT pass FROM claim WHERE unit = :unit AND id = :id
            """, unit=self.unit, id=row_id), "captured graph writer")
        return row["pass"] if row is not None else None

    async def due_of(self, name: str) -> datetime:
        ref = self.ref(name, "intention")
        async with self.engine.connect() as conn:
            row = _unique(await _rows(conn, """
                SELECT trigger FROM intention WHERE unit = :unit AND id = :id AND state = 'open'
                  AND NOT nora_graph_revoked(unit, id)
                """, unit=self.unit, id=ref.id), "intention")
        trigger = row["trigger"] if row else None
        if not isinstance(trigger, dict) or trigger.get("kind") != "time":
            raise EvidenceError("advance requires an open time-triggered intention")
        try:
            at = datetime.fromisoformat(trigger["at"])
        except (KeyError, TypeError, ValueError):
            raise EvidenceError("intention has no valid due time") from None
        if at.utcoffset() is None:
            raise EvidenceError("intention has no valid due time")
        return at

    async def wake_admission(
        self, driver: JourneyDriver, admitted: Admitted, clock: SemanticClock,
        advance: Callable[[datetime, str], None],
    ) -> None:
        async with self.engine.connect() as conn:
            target = await self.message_id(conn, Cause(admitted))
        if target is None:
            raise EvidenceError("wake_closed: admitted message has no graph id")
        await driver.wake_admission(target, clock, advance)

    async def proactive_admission(
        self, driver: JourneyDriver, name: str, now: datetime,
    ) -> tuple[datetime, str] | None:
        ref = self.ref(name, "intention")
        async with self.engine.connect() as conn:
            row, terminal = await self._read_owner(conn, "proactive_settled", (ref.id,))
        if row is not None and row["state"] in terminal:
            return None
        if not driver.subject.cfg.heartbeat.enabled:
            raise EvidenceError("proactive_settled: heartbeat disabled")
        if row is not None:
            return None
        due = await self.due_of(name)
        if due > now:
            raise EvidenceError("proactive_settled: intention due time has not been reached")
        boundary = datetime.fromtimestamp(tick_start_ms(due_tick_of_at(due)) / 1000, UTC)
        return boundary, "intention_due_tick"

    async def _read_owner(
        self, conn: AsyncConnection, wait: str, ids: tuple[str, ...],
    ) -> tuple[Mapping[str, Any] | None, set[str]]:
        params = {"unit": self.unit, "ids": list(ids), "room": room_key(*self.room)}
        if wait == "proactive_settled":
            rows = await _rows(conn, """
                SELECT pass_id AS pass, graph_id AS intention, state, occurrence,
                       jsonb_build_object('attempts', attempts, 'claimed', claimed,
                                          'settled', settled) AS owner_detail
                FROM graph_stimulus_claim
                WHERE unit = :unit AND graph_id = ANY(:ids)
                  AND kind = 'intention_due' AND claimant = 'proactive'
                LIMIT 2
                """, **params)
            return _unique(rows, "proactive occurrence"), _PROACTIVE_TERMINAL
        if wait == "debrief_settled":
            matched: list[Mapping[str, Any]] = []
            for key in self.room_keys:
                params = {"unit": self.unit, "ids": list(ids), "room": key}
                rows = await _rows(conn, """
                SELECT pass_id AS pass, state, attempts,
                       jsonb_build_object('attempts', attempts, 'created', created,
                                          'settled', settled) AS owner_detail
                FROM debrief_obligation
                WHERE unit = :unit AND pass_id = ANY(:ids) AND room = :room
                LIMIT 2
                """, **params)
                matched.extend(rows)
            return _unique(matched, "debrief obligation"), _DEBRIEF_TERMINAL
        rows = await _rows(conn, """
            SELECT intention.state, intention.ending, intention.ended_at, edge.dst_id AS witness,
                   jsonb_build_object('ending', intention.ending,
                                      'ended_at', intention.ended_at) AS owner_detail
            FROM intention LEFT JOIN edge
              ON edge.unit = intention.unit AND edge.src_id = intention.id
              AND edge.type = 'closed_by' AND edge.state = 'live'
            WHERE intention.unit = :unit AND intention.id = ANY(:ids)
            LIMIT 2
            """, **params)
        return _unique(rows, "intention ending"), _INTENTION_TERMINAL

    async def wait(self, driver: JourneyDriver, kind: str, name: str, seconds: float) -> Settled:
        if kind == "debrief_settled":
            ref = self._refs.get(name)
            if ref is not None and ref.kind not in {"pass", "message", "stimulus"}:
                raise EvidenceError("debrief wait requires a pass or stimulus")
            cause = self.cause(ref.origin if ref else name)
            if cause.admitted and (reason := cause.admitted.rejection):
                return Settled("declined_at_admission", {"of": name, "wait": kind}, reason)
            ids = (ref.id,) if ref and ref.kind == "pass" else cause.passes
        else:
            ids = (self.ref(name, "intention").id,)
        if not ids:
            raise EvidenceError("wait has no owning pass")
        row = None
        observed = False
        try:
            async with asyncio.timeout(seconds):
                while True:
                    if driver.task is not None and driver.task.done():
                        raise EvidenceError("subject stopped before owner settlement")
                    async with self.engine.connect() as conn:
                        row, terminal = await self._read_owner(conn, kind, ids)
                        observed = True
                        if row is not None and row["state"] in terminal:
                            return await self._settlement(conn, kind, row)
                    await asyncio.sleep(0.05)
        except TimeoutError:
            detail = "no matching row" if observed else "no read completed"
            if row is not None:
                fields = {"state": row["state"], **row["owner_detail"]}
                detail = " ".join(f"{key}={value}" for key, value in fields.items())
            raise EvidenceError(
                f"{kind} did not settle within the case bound ({_OWNER_TABLE[kind]} {detail})"
            ) from None

    async def _settlement(
        self, conn: AsyncConnection, kind: str, row: Mapping[str, Any],
    ) -> Settled:
        receipt = dict(row)
        receipt.pop("owner_detail")
        if isinstance(ended := receipt.get("ended_at"), datetime):
            receipt["ended_at"] = ended.isoformat()
        if kind != "proactive_settled":
            return Settled("settled", receipt)
        history = await _rows(conn, """
            SELECT DISTINCT image->>'pass_id' AS pass FROM row_history
            WHERE table_name = 'graph_stimulus_claim' AND row_key = jsonb_build_object(
                'unit', CAST(:unit AS text), 'kind', 'intention_due',
                'graph_id', CAST(:intention AS text), 'occurrence', CAST(:occurrence AS text),
                'claimant', 'proactive') AND image->>'state' = 'released'
              AND image->>'pass_id' <> :pass ORDER BY pass
            """, unit=self.unit, **row)
        receipt["retry_passes"] = [attempt["pass"] for attempt in history]
        if row["state"] != "closed":
            return Settled("settled", receipt)
        acts = await _rows(conn, """
            SELECT act.id, act.act_kind, outcome.verdict, outcome.graph_id AS witness
            FROM nora_act AS act JOIN LATERAL (
                SELECT verdict, graph_id FROM nora_act_outcome
                WHERE unit = act.unit AND act_id = act.id ORDER BY id DESC LIMIT 1
            ) AS outcome ON true
            WHERE act.unit = :unit AND act.pass = :pass ORDER BY act.ordinal
            """, unit=self.unit, **{"pass": row["pass"]})
        silence = _unique(await _rows(conn, """
            SELECT silence_reason FROM nora_pass_output
            WHERE unit = :unit AND pass = :pass AND output_kind = 'silence'
            """, unit=self.unit, **{"pass": row["pass"]}), "pass silence")
        receipt["acts"] = [dict(act) for act in acts]
        if any(act["act_kind"] == "delivery" and act["verdict"] == "done" for act in acts):
            return Settled("delivered", receipt)
        if silence is not None:
            reason = silence["silence_reason"] or "pass_silence"
            return Settled("silent", receipt, reason=reason)
        if acts:
            return Settled("settled", receipt)
        raise EvidenceError("closed proactive pass has no owned outcome")

    async def matches(
        self, kind: str, spec: Mapping[str, Any], *, at: str = "",
    ) -> bool:
        if kind in {"intentions", "no_open_intentions", "window_claim"}:
            async with self.engine.connect() as conn:
                conn = await conn.execution_options(isolation_level="REPEATABLE READ")
                if kind == "window_claim":
                    return await self._window_claim(conn, self.cause(at), spec["cites_items"])
                return await self._intentions(conn, spec, no_open=kind == "no_open_intentions")
        ref = self.ref(spec["ref"], kind)
        async with self.engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="REPEATABLE READ")
            if kind == "act":
                return await self._act(conn, ref.id, spec["outcome"])
            if kind == "intention":
                return await self._intention(conn, ref.id, spec)
            item = await self.message_id(
                conn, self.cause(spec["current_cites"] if kind == "claim" else spec["cites"]))
            if kind == "claim":
                return await self._claim(conn, ref.id, item)
            return await self._lesson(conn, ref.id, item, self.cause(spec["used_by"]).passes)

    async def _window_claim(
        self, conn: AsyncConnection, cause: Cause, items: list[int],
    ) -> bool:
        if cause.since is None or cause.until is None:
            raise EvidenceError("window claim requires a window stimulus")
        targets = set()
        for source_id in items:
            source = Cause(source_id=source_id, since=cause.since, until=cause.until)
            target = await self.message_id(conn, source, include_sent=True)
            if target is None:
                raise EvidenceError(f"window claim: item {source_id} not in scope")
            targets.add(target)
        rows = await _rows(conn, """
            SELECT c.id FROM claim c JOIN edge e ON e.unit = c.unit AND e.src_id = c.id
            WHERE c.unit = :unit AND c.pass = ANY(:passes) AND c.state = 'live'
              AND NOT nora_graph_revoked(c.unit, c.id)
              AND (NOT :direct_scope OR c.origin_room = ANY(:direct_refs))
              AND (c.origin_room IS NULL OR NOT (c.origin_room = ANY(:excluded_direct)))
              AND e.type = 'cites' AND e.state = 'live' AND e.dst_id = ANY(:items)
              AND NOT nora_graph_revoked(e.unit, e.id)
            GROUP BY c.id HAVING count(DISTINCT e.dst_id) = :total LIMIT 1
            """, unit=self.unit, passes=list(cause.passes), items=list(targets), total=len(targets),
            direct_scope=self._direct_scope, direct_refs=list(self._direct_refs),
            excluded_direct=list(self._excluded_direct))
        return bool(rows)

    async def _intentions(
        self, conn: AsyncConnection, spec: Mapping[str, Any], *, no_open: bool,
    ) -> bool:
        item_ids: list[str] = []
        if "cites" in spec:
            admitted = await self.message_id(conn, self.cause(spec["cites"]))
            if admitted is None:
                raise EvidenceError("graph intentions: missing admitted message")
            item_ids.append(admitted)
        for source_id in dict.fromkeys(int(item) for item in spec.get("cites_items", ())):
            graph_id = await self.message_id(
                conn, Cause(source_id=source_id), include_sent=no_open)
            if graph_id is None:
                raise EvidenceError(f"graph intentions: item {source_id} not in scope")
            item_ids.append(graph_id)
        rows = await _rows(conn, """
            WITH RECURSIVE seed AS (
                SELECT i.id, i.state, i.replaces
                FROM intention AS i
                WHERE i.unit = :unit
                  AND NOT nora_graph_revoked(i.unit, i.id)
                  AND (NOT :direct_scope OR i.origin_room = ANY(:direct_refs))
                  AND (i.origin_room IS NULL
                       OR NOT (i.origin_room = ANY(:excluded_direct)))
                  AND EXISTS (
                      SELECT 1 FROM edge AS e
                      WHERE e.unit = :unit AND e.type = 'cites'
                        AND e.src_id = i.id AND e.dst_id = ANY(:items)
                        AND NOT nora_graph_revoked(e.unit, e.id)
                  )
            ), chain AS (
                SELECT id, state, replaces FROM seed
                UNION
                SELECT nxt.id, nxt.state, nxt.replaces
                FROM intention AS nxt
                JOIN chain ON chain.id = nxt.replaces
                WHERE nxt.unit = :unit
                  AND NOT nora_graph_revoked(nxt.unit, nxt.id)
            )
            SELECT DISTINCT head.id, head.state, i.trigger, i.done_when_form, i.done_when,
                   i.ending, EXISTS (
                       SELECT 1 FROM nora_act AS act
                       JOIN LATERAL (
                           SELECT verdict, graph_id FROM nora_act_outcome
                           WHERE unit = act.unit AND act_id = act.id AND state = 'live'
                           ORDER BY id DESC LIMIT 1
                       ) AS outcome ON true
                       WHERE act.unit = :unit AND act.authority_intention = head.id
                         AND act.act_kind = 'delivery' AND act.state = 'live'
                         AND outcome.verdict = 'done'
                         AND (NOT :require_witness OR EXISTS (
                             SELECT 1 FROM edge AS witness
                             WHERE witness.unit = act.unit AND witness.src_id = head.id
                               AND witness.type = 'closed_by' AND witness.state = 'live'
                               AND witness.dst_id = outcome.graph_id
                               AND NOT nora_graph_revoked(witness.unit, witness.id)
                               AND NOT nora_graph_revoked(act.unit, outcome.graph_id)
                         ))
                   ) AS delivered, ARRAY(
                       SELECT claim.occurrence FROM graph_stimulus_claim AS claim
                       JOIN nora_act AS act ON act.unit = claim.unit
                         AND act.trigger_id = claim.pass_id
                       JOIN LATERAL (
                           SELECT verdict FROM nora_act_outcome
                           WHERE unit = act.unit AND act_id = act.id AND state = 'live'
                           ORDER BY id DESC LIMIT 1
                       ) AS outcome ON true
                       WHERE claim.unit = :unit AND claim.graph_id = head.id
                         AND claim.claimant = 'proactive' AND claim.kind = 'intention_due'
                         AND claim.state = 'closed' AND act.authority_intention = head.id
                         AND act.act_kind = 'delivery' AND act.state = 'live'
                         AND outcome.verdict = 'done'
                   ) AS delivered_occurrences
            FROM chain AS head JOIN intention AS i ON i.unit = :unit AND i.id = head.id
            WHERE NOT EXISTS (
                SELECT 1 FROM intention AS nxt
                WHERE nxt.unit = :unit AND nxt.replaces = head.id
                  AND NOT nora_graph_revoked(nxt.unit, nxt.id)
            )
            """, unit=self.unit, items=item_ids, direct_scope=self._direct_scope,
            require_witness=("done_when" in spec and spec.get("ending") == "achieved"),
            direct_refs=list(self._direct_refs), excluded_direct=list(self._excluded_direct))
        if no_open:
            return all(row["state"] != "open" for row in rows)
        rows = [occurrence for row in rows for occurrence in _occurrences(row)]
        if "due_from_ms" in spec or "due_by_ms" in spec:
            # Bounds select timed occurrences before the exact due set is checked.
            start, end = spec.get("due_from_ms", -inf), spec.get("due_by_ms", inf)
            rows = [row for row in rows
                    if isfinite(due := _due_ms(row["trigger"])) and start <= due <= end]
        if not rows or any(row["state"] not in spec["states"] for row in rows):
            return False
        # Due instants match as a set: one reminder may serve both asks at the same time.
        if "due_at_ms" in spec and (
                {_due_ms(row["trigger"]) for row in rows} != set(map(float, spec["due_at_ms"]))):
            return False
        if "done_when" in spec and any(
                (row["done_when_form"], row["done_when"]) != ("act_event", {"own_delivery": True})
                for row in rows):
            return False
        if "ending" in spec and any(row["ending"] != spec["ending"] for row in rows):
            return False
        return not spec.get("delivered") or all(row["delivered"] for row in rows)

    async def _act(self, conn: AsyncConnection, act_id: str, outcome: str) -> bool:
        row = _unique(await _rows(conn, """
            SELECT outcome.verdict, intention.state FROM nora_act AS act
            JOIN LATERAL (
                SELECT verdict FROM nora_act_outcome
                WHERE unit = act.unit AND act_id = act.id ORDER BY id DESC LIMIT 1
            ) AS outcome ON true
            LEFT JOIN intention ON intention.id = act.authority_intention
              AND intention.unit = act.unit
            WHERE act.unit = :unit AND act.id = :id
            """, unit=self.unit, id=act_id), "act outcome")
        return bool(row and row["verdict"] == outcome
                    and (outcome != "failed" or row["state"] == "open"))

    async def _intention(
        self, conn: AsyncConnection, intention_id: str, spec: Mapping[str, str],
    ) -> bool:
        witness = (self.ref(spec["witness"], "witness", "message", "stimulus").id
                   if "witness" in spec else None)
        row = _unique(await _rows(conn, """
            SELECT intention.state, intention.ending, edge.dst_id AS witness,
                   replacement.state AS replacement_state,
                   CASE WHEN :compare_trigger
                         AND NOT nora_graph_revoked(intention.unit, intention.id)
                         AND NOT nora_graph_revoked(replacement.unit, replacement.id)
                        THEN replacement.trigger IS DISTINCT FROM intention.trigger
                   END AS trigger_changed
            FROM intention LEFT JOIN edge
              ON edge.unit = intention.unit AND edge.src_id = intention.id
              AND edge.type = 'closed_by' AND edge.state = 'live'
            LEFT JOIN intention AS replacement ON replacement.unit = intention.unit
              AND replacement.replaces = intention.id
            WHERE intention.unit = :unit AND intention.id = :id
            """, unit=self.unit, id=intention_id,
            compare_trigger=spec["state"] == "rescheduled"), "intention state")
        if row is None:
            return False
        state = spec["state"]
        if state == "rescheduled":
            if row["state"] != "superseded" or row["replacement_state"] != "open":
                return False
            if row["trigger_changed"] is None:
                raise EvidenceError("reschedule evidence is unavailable")
            return row["trigger_changed"] is True
        ending = spec.get("ending")
        ending_matches = (row["witness"] is not None if ending == "closed_by"
                          else ending is None or row["ending"] == ending)
        return (row["state"] == state and ending_matches
                and (witness is None or row["witness"] == witness))

    async def _claim(self, conn: AsyncConnection, claim_id: str, item: str | None) -> bool:
        row = _unique(await _rows(conn, """
            WITH RECURSIVE revisions AS (
                SELECT id, state, replaces FROM claim WHERE unit = :unit AND id = :id
                UNION
                SELECT next.id, next.state, next.replaces FROM claim AS next
                JOIN revisions ON revisions.id = next.replaces WHERE next.unit = :unit
            )
            SELECT head.id FROM revisions AS head
            JOIN claim AS prior ON prior.unit = :unit AND prior.id = head.replaces
            WHERE head.state = 'live' AND prior.state = 'superseded'
              AND NOT nora_graph_revoked(:unit, head.id)
              AND NOT EXISTS (SELECT 1 FROM revisions WHERE replaces = head.id)
              AND EXISTS (
                  SELECT 1 FROM edge WHERE unit = :unit AND src_id = head.id
                    AND dst_id = :item AND type = 'cites' AND state = 'live'
                    AND NOT nora_graph_revoked(unit, id)
              )
            """, unit=self.unit, id=claim_id, item=item), "current claim")
        return row is not None

    async def _lesson(
        self, conn: AsyncConnection, lesson_id: str, item: str | None, passes: tuple[str, ...],
    ) -> bool:
        row = _unique(await _rows(conn, """
            SELECT lesson.id FROM claim AS lesson
            WHERE lesson.unit = :unit AND lesson.id = :id AND lesson.part = 'lesson'
              AND NOT nora_graph_revoked(lesson.unit, lesson.id)
              AND EXISTS (
                  SELECT 1 FROM edge WHERE unit = :unit AND src_id = lesson.id
                    AND dst_id = :item AND type = 'cites' AND state = 'live'
                    AND NOT nora_graph_revoked(unit, id)
              )
              AND EXISTS (
                  SELECT 1 FROM edge WHERE unit = :unit AND dst_id = lesson.id
                    AND pass = ANY(:passes) AND type IN ('draws_on', 'rests_on')
                    AND state = 'live'
                    AND NOT nora_graph_revoked(unit, id)
                    AND NOT nora_graph_revoked(unit, src_id)
              )
            """, unit=self.unit, id=lesson_id, item=item, passes=list(passes)), "lesson")
        return row is not None


def _occurrences(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """One row per due time; an earlier occurrence ends achieved by its own recorded delivery."""
    trigger = decode_time_trigger(row["trigger"])
    if trigger is None or trigger.recurrence is None:
        return [row]
    instants = list(takewhile(bool, map(trigger.occurrence, count())))
    delivered = set(row["delivered_occurrences"] or ())
    rows = []
    for index, at in enumerate(instants):
        own = at.astimezone(UTC).isoformat() in delivered
        last = index == len(instants) - 1
        head = row["state"] != "open" or last
        rows.append({
            **row, "trigger": {**row["trigger"], "at": at.isoformat()},
            "state": row["state"] if head else ("ended" if own else "open"),
            "ending": row["ending"] if head else ("achieved" if own else None),
            "delivered": own and (row["delivered"] or not last),
        })
    return rows


def _due_ms(trigger: Any) -> float:
    """A time trigger's due instant in ms; anything else is never due by a bound."""
    if not isinstance(trigger, dict) or trigger.get("kind") != "time":
        return float("inf")
    try:
        at = datetime.fromisoformat(trigger["at"])
    except (KeyError, TypeError, ValueError):
        return float("inf")
    return at.timestamp() * 1000 if at.utcoffset() is not None else float("inf")
