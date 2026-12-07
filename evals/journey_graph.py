"""Scoped, read-only measurements of a journey's canonical graph owners."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from evals.frontdoor import Admitted, Settled
from nora.app.wake_debrief import debrief_wait_bound
from nora.domain.rollup import room_key
from nora.domain.ticks import TICK_SECONDS, due_tick_of_at, tick_start_ms
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver, message_from_dict
from nora.subject.obtain import SemanticClock, Subject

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
    """A message and the pass identities that this stimulus actually owns."""

    admitted: Admitted | None = None
    passes: tuple[str, ...] = ()
    attempts: tuple[str, ...] = ()

    @classmethod
    def from_receipt(cls, admitted: Admitted | None, settled: Settled) -> Cause:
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

    def __init__(self, engine: AsyncEngine, unit: str, room: tuple[str, str]) -> None:
        self.engine, self.unit, self.room = engine, unit, room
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

    async def message_id(self, conn: AsyncConnection, cause: Cause) -> str | None:
        if cause.admitted is None:
            return None
        envelope = cause.admitted.envelope
        message = message_from_dict(envelope.message or {})
        row = _unique(await _rows(conn, """
            SELECT graph_id FROM messages
            WHERE unit = :unit AND platform = :platform AND conversation_id = :room
              AND sender_id = :sender AND ts = :sent AND is_nora = 0
              AND platform_message_id IS NOT DISTINCT FROM :native
              AND hidden_at IS NULL AND state = 'live'
              AND NOT nora_graph_revoked(unit, graph_id, 'messages', CAST(id AS text))
            """, unit=self.unit, platform=self.room[0], room=self.room[1],
            sender=message.sender_id, sent=message.timestamp, native=message.message_id or None),
            "admitted message")
        return row["graph_id"] if row else None

    async def _capture_ids(
        self, conn: AsyncConnection, kind: str, cause: Cause,
    ) -> tuple[str, ...]:
        if kind == "pass":
            return cause.passes
        item = await self.message_id(conn, cause)
        if kind in {"message", "stimulus"}:
            return (item,) if item is not None else ()
        if kind in {"intention", "claim", "lesson"}:
            rows = await _rows(conn, """
                SELECT candidate.id FROM (
                    SELECT id, pass FROM intention WHERE unit = :unit AND :kind = 'intention'
                      AND NOT nora_graph_revoked(unit, id)
                    UNION ALL
                    SELECT id, pass FROM claim WHERE unit = :unit AND :kind <> 'intention'
                      AND (part = 'lesson') = (:kind = 'lesson')
                      AND NOT nora_graph_revoked(unit, id)
                ) AS candidate
                WHERE candidate.pass = ANY(:passes) OR EXISTS (
                    SELECT 1 FROM edge WHERE unit = :unit AND type = 'cites'
                      AND src_id = candidate.id AND dst_id = :item
                      AND NOT nora_graph_revoked(unit, id)
                )
                LIMIT 2
                """, unit=self.unit, kind=kind, passes=list(cause.passes), item=item)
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
        self, stimulus: str, cause: Cause, captures: Mapping[str, str], seconds: float,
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
                        await asyncio.sleep(0.05)
            except TimeoutError:
                raise EvidenceError("graph capture found no canonical row") from None
        self._causes[stimulus] = Cause(cause.admitted, tuple(passes))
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
            rows = await _rows(conn, """
                SELECT pass_id AS pass, state, attempts,
                       jsonb_build_object('attempts', attempts, 'created', created,
                                          'settled', settled) AS owner_detail
                FROM debrief_obligation
                WHERE unit = :unit AND pass_id = ANY(:ids) AND room = :room
                LIMIT 2
                """, **params)
            return _unique(rows, "debrief obligation"), _DEBRIEF_TERMINAL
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
            if ref is None:
                ids = self.cause(name).passes
            elif ref.kind == "pass":
                ids = (ref.id,)
            elif ref.kind in {"message", "stimulus"}:
                ids = self.cause(ref.origin).passes
            else:
                raise EvidenceError("debrief wait requires a pass or stimulus")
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

    async def matches(self, kind: str, spec: Mapping[str, str]) -> bool:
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
