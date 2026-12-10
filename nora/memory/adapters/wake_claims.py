"""Claim and settle reflection input in Postgres."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.memory.adapters.graph_clock import next_clock_publication
from nora.memory.domain.wake import (
    WAKE_CLOCK_KINDS,
    WakeClaim,
    WakeGroup,
    WakeHistory,
    WakeOutcome,
    WakePolicy,
    decide_wake,
    next_wake,
)

S = GRAPH_STIMULUS.c
C = GRAPH_STIMULUS_CLAIM.c
KEY = ("unit", "kind", "graph_id", "occurrence")
_ATTEMPT_LIMIT = 3  # Provisional until there is runtime evidence.
_ORDER = (S.eligible_at, S.kind, S.graph_id, S.occurrence)


_MATCH = sa.and_(*(C[key] == S[key] for key in KEY), C.claimant == "wake")
#: The pass id a presence stimulus closes under when no reading room may show it.
NO_READING_ROOM = "no_reading_room"


def _available(now: datetime | None, *where: sa.ColumnElement[bool]) -> sa.Select:
    available = (sa.select(*S, C.attempts)
            .select_from(GRAPH_STIMULUS.outerjoin(GRAPH_STIMULUS_CLAIM, _MATCH))
            .where(S.kind != "intention_due",
                   ~sa.func.nora_graph_revoked(S.unit, S.graph_id),
                   sa.or_(C.state.is_(None), C.state == "released"), *where))
    if now is None:
        return available
    return available.where(S.eligible_at <= now)


def _stimulus(row: Any) -> GraphStimulus:
    return GraphStimulus(
        row.unit, row.kind, row.graph_id, row.eligible_at, row.source, row.room, row.identity,
        tuple(row.cues), row.revision_id, tuple(row.dependents), row.occurrence,
    )


async def _history(conn: AsyncConnection, unit: str) -> WakeHistory:
    # A presence change no reading room may show is closed without a pass, and
    # must not start or extend the unit's cooldown.
    in_flight = await conn.scalar(sa.select(sa.func.count(sa.distinct(C.pass_id))).where(
        C.claimant == "wake", C.state == "claimed",
    ))
    active, claimed, closed, settled = (await conn.execute(sa.select(
        sa.func.bool_or(C.state == "claimed"),
        sa.func.max(C.claimed),
        sa.func.max(C.claimed).filter(C.state == "closed"),
        sa.func.max(C.settled),
    ).where(C.claimant == "wake", C.unit == unit, C.pass_id != NO_READING_ROOM))).one()
    return WakeHistory(bool(active), in_flight or 0, claimed, closed, settled)


async def _lock_claims(conn: AsyncConnection, unit: str) -> None:
    for key in (f"wake:unit:{unit}", "wake:global"):
        await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended(key, 0),
        )))


def _first_admission(
    rows: Sequence[tuple[GraphStimulus, int]], target: str, room: str | None,
    history: WakeHistory, now: datetime, policy: WakePolicy, *, has_home: bool,
) -> tuple[datetime, str]:
    own = tuple(row for row in rows if row[0].room == room or row[0].kind == "aggregate_crossing")
    admission = next_wake(own, history, now, policy, target=target)
    if admission is None:
        raise ValueError("target is outside the next admissible batch")
    clock_rooms = {
        s.room for s, _ in rows if s.kind in WAKE_CLOCK_KINDS and s.room != room
        and (s.room is not None or has_home)
    }
    for other in clock_rooms:
        pending = tuple(row for row in rows if row[0].room == other)
        earlier = next_wake(pending, history, now, policy, target=None)
        if earlier is not None and earlier[0] < admission[0]:
            admission = earlier
    return admission


class SqlWakeClaims:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def advance_to_admission(
        self, unit: str, target: str, clock: Callable[[], datetime], policy: WakePolicy,
        advance: Callable[[datetime, str], None], *, has_home: bool,
    ) -> bool:
        """Advance one admission step, or report that production owns the target."""
        async with self._engine.begin() as conn:
            await _lock_claims(conn, unit)
            owners = (await conn.execute(
                sa.select(S.room, C.state)
                .select_from(GRAPH_STIMULUS.outerjoin(GRAPH_STIMULUS_CLAIM, _MATCH))
                .where(S.unit == unit, S.graph_id == target,
                       S.kind.not_in(("aggregate_crossing", "intention_due"))),
            )).all()
            if not owners:
                raise ValueError("message has no wake stimulus")
            if any(row.state in ("parked", "released") for row in owners):
                raise ValueError("target wake claim is parked or released")
            if any(row.state in ("claimed", "closed") for row in owners):
                return True
            rooms = {row.room for row in owners}
            if len(rooms) != 1:
                raise ValueError("message has multiple wake groups")
            history = await _history(conn, unit)
            if history.unit_in_flight or history.in_flight >= policy.max_concurrent_sessions:
                return False
            # Read schedules first so each clock occurrence is seen here or in the later batch read.
            publication = await next_clock_publication(conn, unit)
            rows = (await conn.execute(_available(None, S.unit == unit).order_by(*_ORDER))).all()
            pending = tuple((_stimulus(row), row.attempts or 0) for row in rows)
            now = clock()
            at, rule = _first_admission(
                pending, target, rooms.pop(), history, now, policy, has_home=has_home)
            if publication is not None and publication <= at:
                at, rule = publication, "clock_publication"
            if at > now:
                advance(at, rule)
            return False

    async def groups(self, now: datetime) -> tuple[WakeGroup, ...]:
        groups = (_available(now, S.kind != "aggregate_crossing")
                  .with_only_columns(S.unit, S.room)
                  .group_by(S.unit, S.room)
                  .order_by(sa.func.min(S.eligible_at), S.unit, S.room))
        async with self._engine.connect() as conn:
            return tuple(WakeGroup(*row) for row in await conn.execute(groups))

    async def claim(
        self, group: WakeGroup, reading_room: str, now: datetime, policy: WakePolicy,
    ) -> WakeClaim | None:
        async with self._engine.begin() as conn:
            await _lock_claims(conn, group.unit)
            history = await _history(conn, group.unit)
            origin = S.room.is_not_distinct_from(group.room)
            starter = origin & (S.kind != "aggregate_crossing")
            eligible = (await conn.execute(_available(now, S.unit == group.unit, starter))).all()
            decision = decide_wake(
                tuple(_stimulus(row) for row in eligible), history, now, policy,
                attempts=max((row.attempts or 0 for row in eligible), default=0),
            )
            if decision.reason is None:
                return None
            rows = (await conn.execute(
                _available(now, S.unit == group.unit, starter | (S.kind == "aggregate_crossing"))
                .order_by(*_ORDER).limit(policy.batch_max)
                .with_for_update(of=GRAPH_STIMULUS, skip_locked=True),
            )).all()
            if not rows:
                return None
            claimed = now
            if history.latest_claim is not None:
                claimed = max(now, history.latest_claim + timedelta(microseconds=1))
            claim = WakeClaim(group, reading_room, tuple(map(_stimulus, rows)), claimed,
                              decision.reason)
            await _insert_claim(conn, claim)
            return claim

    async def narrow(
        self, claim: WakeClaim, unread: tuple[GraphStimulus, ...], now: datetime,
    ) -> WakeClaim | None:
        """Close `unread` as no reading room may show them, before any pass runs, and
        keep the rest claimed under the narrower claim's pass id."""
        keep = tuple(s for s in claim.stimuli if s not in unread)
        narrowed = replace(claim, stimuli=keep) if keep else None
        async with self._engine.begin() as conn:
            for stimuli, values in (
                (unread, {"state": "closed", "settled": now, "pass_id": NO_READING_ROOM}),
                (keep, {"pass_id": narrowed.pass_id if narrowed else ""}),
            ):
                for s in stimuli:
                    await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                        *(C[key] == getattr(s, key) for key in KEY), C.claimant == "wake",
                        C.pass_id == claim.pass_id, C.state == "claimed",
                    ).values(values))
        return narrowed

    async def settle(self, claim: WakeClaim, outcome: WakeOutcome, now: datetime) -> int:
        attempts: sa.ColumnElement[int] = C.attempts
        state: str | sa.ColumnElement = "closed"
        if outcome.state == "failed":
            attempts = C.attempts + int(outcome.cause != "room_busy")
            state = sa.case((attempts >= _ATTEMPT_LIMIT, "parked"), else_="released")
        async with self._engine.begin() as conn:
            updated = await conn.scalars(sa.update(GRAPH_STIMULUS_CLAIM).where(
                C.unit == claim.group.unit, C.claimant == "wake", C.pass_id == claim.pass_id,
                C.state == "claimed",
            ).values(state=state, attempts=attempts, settled=now).returning(C.state))
            return sum(value == "parked" for value in updated)

    async def recover(self, now: datetime, bound: timedelta) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                C.claimant == "wake", C.state == "claimed", C.claimed <= now - bound,
            ).values(state="released", settled=now))


async def _insert_claim(conn: AsyncConnection, claim: WakeClaim) -> None:
    pass_id = claim.pass_id
    statement = insert(GRAPH_STIMULUS_CLAIM).values([
        {
            "unit": s.unit, "kind": s.kind, "graph_id": s.graph_id, "occurrence": s.occurrence,
            "claimant": "wake", "state": "claimed", "claimed": claim.claimed, "pass_id": pass_id,
        }
        for s in claim.stimuli
    ]).on_conflict_do_update(
        index_elements=[*(C[key] for key in KEY), C.claimant],
        set_={"state": "claimed", "claimed": claim.claimed, "settled": None, "pass_id": pass_id},
        where=C.state == "released",
    ).returning(C.pass_id)
    if len((await conn.scalars(statement)).all()) != len(claim.stimuli):
        raise RuntimeError("wake claim changed while its stimuli were locked")
