"""Claim and settle reflection input in Postgres."""

from collections import defaultdict
from collections.abc import Callable, Set
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.memory.adapters.act_store import recover_pass_stimuli
from nora.memory.adapters.graph_clock import next_clock_publication
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.domain.wake import (
    WakeClaim,
    WakeGroup,
    WakeHistory,
    WakeOutcome,
    WakePolicy,
    WindowStep,
    decide_wake,
    next_wake,
)
from nora.obs.metrics import Metrics

_ACTIVE_BRAKES = frozenset({"single_flight", "concurrency", "cooldown", "backoff"})

S = GRAPH_STIMULUS.c
C = GRAPH_STIMULUS_CLAIM.c
KEY = ("unit", "kind", "graph_id", "occurrence")
_ATTEMPT_LIMIT = 3  # Provisional until there is runtime evidence.
_ORDER = (S.eligible_at, S.kind, S.graph_id, S.occurrence)


_MATCH = sa.and_(*(C[key] == S[key] for key in KEY), C.claimant == "wake")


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


async def wake_history(conn: AsyncConnection, unit: str) -> WakeHistory:
    in_flight = await conn.scalar(sa.select(sa.func.count(sa.distinct(C.pass_id))).where(
        C.claimant == "wake", C.state == "claimed",
    ))
    active, claimed, closed, settled = (await conn.execute(sa.select(
        sa.func.bool_or(C.state == "claimed"),
        sa.func.max(C.claimed),
        sa.func.max(C.claimed).filter(C.state == "closed"),
        sa.func.max(C.settled),
    ).where(C.claimant == "wake", C.unit == unit, C.pass_id.startswith("wake:")))).one()
    return WakeHistory(bool(active), in_flight or 0, claimed, closed, settled)


async def _lock_claims(conn: AsyncConnection, unit: str) -> None:
    for key in (f"wake:unit:{unit}", "wake:global"):
        await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended(key, 0),
        )))


class SqlWakeClaims:
    def __init__(
        self, engine: AsyncEngine, access: RetrievalAccess,
        *, running_called: Set[tuple[str, str]] = frozenset(),
        metrics: Metrics | None = None,
    ) -> None:
        self._engine = engine
        self._access = access
        self._running_called = running_called
        self._metrics = metrics
        self._seen_units: set[str] = set()

    async def advance_to_admission(
        self, unit: str, target: str, clock: Callable[[], datetime], policy: WakePolicy,
        advance: Callable[[datetime, str], None],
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
            history = await wake_history(conn, unit)
            if history.unit_in_flight or history.in_flight >= policy.max_concurrent_sessions:
                return False
            # Read schedules first so each clock occurrence is seen here or in the later batch read.
            publication = await next_clock_publication(conn, unit)
            rows = (await conn.execute(_available(None, S.unit == unit).order_by(*_ORDER))).all()
            _, keys, direct = await self._access.unit_room_index(unit)
            if any(origin is not None and origin not in keys for origin in rooms):
                raise ValueError("target room is outside the unit")
            if len({keys[origin] if origin in direct else None for origin in rooms}) != 1:
                raise ValueError("message has multiple wake groups")
            pending: dict[str | None, list[tuple[GraphStimulus, int]]] = defaultdict(list)
            for row in rows:
                if row.room is not None and row.room not in keys:
                    continue
                lane = keys[row.room] if row.room in direct else None
                if lane is None or row.kind != "aggregate_crossing":
                    pending[lane].append((_stimulus(row), row.attempts or 0))
            now = clock()
            admissions = tuple(
                value for batch in pending.values()
                if (value := next_wake(batch, history, now, policy, target=None)) is not None
            )
            if not admissions:
                raise ValueError("target has no admissible wake batch")
            at, rule = min(admissions, key=lambda value: value[0])
            if publication is not None and publication <= at:
                at, rule = publication, "clock_publication"
            if at > now:
                advance(at, rule)
            return False

    async def next_window_step(
        self, unit: str, now: datetime, until: datetime, policy: WakePolicy, *,
        ignore_parked: frozenset[tuple[str, str, str]] = frozenset(),
        claim_until: datetime | None = None,
    ) -> WindowStep:
        """Find the earliest wake or clock publication at or before `until` for `unit`."""
        claim_cutoff = until if claim_until is None else claim_until
        async with self._engine.begin() as conn:
            await recover_pass_stimuli(conn, now, unit, self._running_called)
            await _lock_claims(conn, unit)
            parked = (await conn.execute(sa.select(C.kind, C.graph_id, C.occurrence).where(
                C.unit == unit, C.claimant == "wake", C.state == "parked",
            ))).all()
            if any((r.kind, r.graph_id, r.occurrence) not in ignore_parked for r in parked):
                return WindowStep("parked")
            history = await wake_history(conn, unit)
            if history.unit_in_flight or history.in_flight >= policy.max_concurrent_sessions:
                return WindowStep("busy")
            publication = await next_clock_publication(conn, unit)
            if publication is not None and publication > until:
                publication = None
            rows = (await conn.execute(
                _available(None, S.unit == unit, S.eligible_at <= until)
                .add_columns(C.state.label("claim_state"))
                .order_by(*_ORDER),
            )).all()
            _, keys, direct = await self._access.unit_room_index(unit)
            pending: dict[str | None, list[tuple[GraphStimulus, int]]] = defaultdict(list)
            for row in rows:
                if row.room is not None and row.room not in keys:
                    return WindowStep("unplaced")
                lane = keys[row.room] if row.room in direct else None
                if lane is None or row.kind != "aggregate_crossing":
                    pending[lane].append((_stimulus(row), row.attempts or 0))
            admissions = tuple(
                value for batch in pending.values()
                if (value := next_wake(batch, history, now, policy, target=None)) is not None
                and value[0] <= claim_cutoff
            )
            if admissions:
                at, rule = min(admissions, key=lambda value: value[0])
                if publication is not None and publication <= at:
                    at, rule = publication, "clock_publication"
                return WindowStep("advance", at=at, rule=rule)
            if publication is not None:
                return WindowStep("advance", at=publication, rule="clock_publication")
            if any(row.claim_state == "released" for row in rows):
                return WindowStep("stranded")
            unclaimed = sum(len(batch) for batch in pending.values())
            return WindowStep("done", unclaimed_context=unclaimed)

    async def groups(self, now: datetime) -> tuple[tuple[WakeGroup, ...], int]:
        first = sa.func.min(S.eligible_at).filter(S.kind != "aggregate_crossing")
        pending = (_available(now)
                   .with_only_columns(S.unit, S.room, sa.func.count().label("total"), first)
                   .group_by(S.unit, S.room)
                   .order_by(first, S.unit, S.room))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(pending)).all()
        units = {row.unit for row in rows}
        topology = {unit: await self._access.unit_room_index(unit) for unit in units}
        groups: dict[WakeGroup, None] = {}
        oldest_by_unit: dict[str, datetime] = {}
        unplaced = 0
        for unit, origin, total, first_eligible in rows:
            _, keys, direct = topology[unit]
            if origin is not None and origin not in keys:
                unplaced += total
                continue
            if first_eligible is not None:
                groups[WakeGroup(unit, keys[origin] if origin in direct else None)] = None
                prev = oldest_by_unit.get(unit)
                if prev is None or first_eligible < prev:
                    oldest_by_unit[unit] = first_eligible
        if self._metrics is not None:
            for unit, oldest in oldest_by_unit.items():
                self._seen_units.add(unit)
                self._metrics.gauge(
                    "nora_stimulus_pending_age_seconds",
                    max(0.0, (now - oldest).total_seconds()), unit=unit,
                )
            for unit in self._seen_units - oldest_by_unit.keys():
                self._metrics.gauge("nora_stimulus_pending_age_seconds", 0.0, unit=unit)
        return tuple(groups), unplaced

    async def claim(
        self, group: WakeGroup, now: datetime, policy: WakePolicy,
    ) -> WakeClaim | None:
        async with self._engine.begin() as conn:
            await _lock_claims(conn, group.unit)
            _, keys, direct = await self._access.unit_room_index(group.unit)
            history = await wake_history(conn, group.unit)
            if group.room is None:
                origin = S.room.is_(None) | S.room.in_(sorted(keys.keys() - direct))
            else:
                aliases = sorted(ref for ref in direct if keys[ref] == group.room)
                origin = S.room.in_(aliases) & (S.kind != "aggregate_crossing")
            available = _available(now, S.unit == group.unit, origin)
            eligible = (await conn.execute(
                available.where(S.kind != "aggregate_crossing"),
            )).all()
            decision = decide_wake(
                tuple(_stimulus(row) for row in eligible), history, now, policy,
                attempts=max((row.attempts or 0 for row in eligible), default=0),
            )
            if decision.reason is None:
                if self._metrics is not None and decision.brake in _ACTIVE_BRAKES:
                    self._metrics.inc("nora_cognition_wake_brakes_total", brake=decision.brake)
                return None
            rows = (await conn.execute(
                available.order_by(*_ORDER).limit(policy.batch_max)
                .with_for_update(of=GRAPH_STIMULUS, skip_locked=True),
            )).all()
            if not rows:
                return None
            claimed = now
            if history.latest_claim is not None:
                claimed = max(now, history.latest_claim + timedelta(microseconds=1))
            claim = WakeClaim(group, tuple(map(_stimulus, rows)), claimed, decision.reason)
            await _insert_claim(conn, claim)
            return claim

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

    async def recover(
        self, now: datetime, bound: timedelta, running: frozenset[str] = frozenset(),
        unit: str | None = None,
    ) -> None:
        scope = C.unit == unit if unit is not None else sa.true()
        async with self._engine.begin() as conn:
            await recover_pass_stimuli(conn, now, unit, self._running_called)
            await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                scope, C.claimant == "wake", C.state == "claimed", C.claimed <= now - bound,
                C.pass_id.not_in(sorted(running)),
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
