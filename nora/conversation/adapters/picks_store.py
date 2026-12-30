"""Picks in Postgres: each is one observation of its offer, folded into the offer's head in the
same transaction (`SqlObservationHeadWriter`), so two people who pick at once both count."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.conversation.domain.picks import NewPick, PickRejection, RecordedPick
from nora.domain.graph_stimuli import PICK_EVENT
from nora.domain.observation_fold import StoredObservation
from nora.domain.observations import OBSERVATION_CONTRACT, Observation, SourceScope
from nora.domain.offers import OfferPayload
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, visible_to_reads
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.observation_heads import SqlObservationHeadWriter, scope_columns
from nora.infra.sql.schema import PLATFORM_OBJECT_STATE, PLATFORM_OBSERVATION
from nora.memory import hold_open

_OBS, _HEAD = PLATFORM_OBSERVATION.c, PLATFORM_OBJECT_STATE.c


async def _lock(conn: AsyncConnection, key: str) -> None:
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))


async def _head(conn: AsyncConnection, unit: str, offer: str) -> Any:
    return (await conn.execute(sa.select(PLATFORM_OBJECT_STATE).where(
        _HEAD.unit == unit, _HEAD.graph_id == offer, _HEAD.source_kind == "offer",
        _HEAD.state == "live", visible_to_reads(PLATFORM_OBJECT_STATE),
    ))).mappings().one_or_none()


async def _find(
    conn: AsyncConnection, actors: frozenset[str], operation_id: UUID,
) -> RecordedPick | None:
    row = (await conn.execute(sa.select(
        _HEAD.graph_id, _OBS.payload, _OBS.recorded_at,
    ).join(PLATFORM_OBJECT_STATE, sa.and_(
        _HEAD.source_kind == _OBS.source_kind, _HEAD.object_ref == _OBS.object_ref,
        _HEAD.unit == _OBS.unit,
    )).where(
        _OBS.source_kind == "offer", _OBS.event_id == str(operation_id),
        _OBS.actor_id.in_(sorted(actors)), graph_visible(PLATFORM_OBSERVATION),
    ).limit(1))).one_or_none()
    return None if row is None else RecordedPick(
        row.graph_id, OfferPayload.from_dict(row.payload).picked, row.recorded_at)


class SqlPicks:
    def __init__(self, engine: AsyncEngine, registration: SqlItemRegistration) -> None:
        self._engine = engine
        self._registration = registration
        self._heads = SqlObservationHeadWriter(SqlCognitiveGraph(engine), registration)

    async def find(self, actors: frozenset[str], operation_id: UUID) -> RecordedPick | None:
        async with self._engine.connect() as conn:
            return await _find(conn, actors, operation_id)

    async def record(
        self, pick: NewPick, *, operation_id: UUID, now: datetime,
    ) -> RecordedPick | PickRejection:
        async with self._engine.begin() as conn:
            await _lock(conn, f"pick:{pick.actor}:{operation_id}")
            held = await _find(conn, frozenset({pick.actor}), operation_id)
            if held is not None:
                same = (held.offer, held.option) == (pick.offer, pick.option)
                return held if same else "operation_conflict"
            head = await _head(conn, pick.unit, pick.offer)
            if head is None:
                return "no_such_offer"
            scope = SourceScope(
                head["platform"], head["account_key"], head["conversation_id"], head["thread"])
            await self._heads.begin_room_write(conn, scope, pick.unit)
            waiting = await hold_open(conn, pick.offer)
            head = await _head(conn, pick.unit, pick.offer)
            if head is None:
                return "no_such_offer"
            return await self._record(conn, pick, head, scope, operation_id, now,
                                      waiting=waiting)

    async def _record(
        self, conn: AsyncConnection, pick: NewPick, head: Any, scope: SourceScope,
        operation_id: UUID, now: datetime, *, waiting: bool,
    ) -> RecordedPick | PickRejection:
        state = head["source_state"]
        now_ms = int(now.timestamp() * 1000)
        if not pick.asked_as or not set(pick.asked_as) <= set(state["asked"]):
            return "not_asked"
        if not waiting or (state["close_ms"] is not None and now_ms >= state["close_ms"]):
            return "offer_closed"
        label = next((o["label"] for o in state["options"] if o["ref"] == pick.option), None)
        if label is None:
            return "no_such_option"
        observation = Observation(
            object_kind="offer", scope=scope, object_ref=head["object_ref"], operation="revise",
            payload=OfferPayload(question=state["question"], asked=pick.asked_as,
                                 picked=pick.option, label=label),
            actor_id=pick.actor, actor_status="known", occurred_ms=now_ms, received_ms=now_ms,
            time_quality="upstream")
        digest = hashlib.sha256(f"pick:{pick.actor}:{operation_id}".encode()).hexdigest()
        row_id = await self._registration.insert_once(
            conn, PLATFORM_OBSERVATION, pg_insert(PLATFORM_OBSERVATION).values(
                contract=OBSERVATION_CONTRACT, source_kind="offer", event_id=str(operation_id),
                source_digest=digest, **scope_columns(scope), object_ref=observation.object_ref,
                operation="revise", actor_id=pick.actor, actor_status="known",
                occurred_ms=now_ms, received_ms=now_ms, time_quality="upstream",
                payload=observation.payload.to_dict(), coverage=observation.coverage.to_dict(),
            ), platform=scope.platform, event_kind=PICK_EVENT, unit=pick.unit,
            room=scope.conversation_id, occurred_at=now, identities=(pick.actor,))
        await self._heads.apply(conn, StoredObservation(
            id=int(row_id), event_id=str(operation_id), source_digest=digest,
            observation=observation), unit=pick.unit)
        made = await _find(conn, frozenset({pick.actor}), operation_id)
        if made is None:
            raise LookupError("a pick just recorded cannot be read back")
        return made
