"""Claim and settle reflection input in Postgres."""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.usage import process_stopping
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_DEED,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.room_holds import work_held
from nora.infra.sql.usage import cut_off, taken_up
from nora.infra.sql.work_nudges import nudge_after_commit
from nora.memory.adapters.act_store import HoldRoom, recover_pass_stimuli
from nora.memory.adapters.graph_clock import next_clock_publication
from nora.memory.adapters.proactive_claims import pass_before
from nora.memory.adapters.put_back import SqlPutBack
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.domain.wake import (
    OUTSIDE_SCOPE,
    RuleTriggers,
    WakeClaim,
    WakeGroup,
    WakeHistory,
    WakeOutcome,
    WakePolicy,
    WindowStep,
    claim_batch,
    decide_wake,
    next_wake,
    wake_lane,
)
from nora.obs.metrics import Metrics

_ACTIVE_BRAKES = frozenset({"single_flight", "concurrency", "cooldown", "backoff"})

S = GRAPH_STIMULUS.c
C = GRAPH_STIMULUS_CLAIM.c
KEY = ("unit", "kind", "graph_id", "occurrence")
#: Precedes the pass id of what an outage of access gave back.
_UNREAD = "unread:"
_ATTEMPT_LIMIT = 3  # Provisional until there is runtime evidence.
_ORDER = (S.eligible_at, S.kind, S.graph_id, S.occurrence)


_MATCH = sa.and_(*(C[key] == S[key] for key in KEY), C.claimant == "wake")


async def _deed_forgotten(
    conn: AsyncConnection, unit: str | None, now: datetime | None = None,
) -> list[Any]:
    """Waiting deed stimuli whose deed is forgotten: no wake schedules, claims or owes them."""
    d = GRAPH_DEED.c
    statement = (
        sa.select(S.unit, S.room, S.kind, S.graph_id, S.occurrence, S.source, S.platform,
                  S.event_kind)
        .select_from(GRAPH_STIMULUS.join(
            GRAPH_DEED, (d.unit == S.unit) & (d.graph_id == S.graph_id),
        ).outerjoin(GRAPH_STIMULUS_CLAIM, _MATCH))
        .where(S.kind.in_(("leftovers", "job_outcome")),
               sa.or_(C.state.is_(None), C.state == "released"),
               sa.func.nora_deed_revoked(
                   d.unit, d.started_by, d.intention_id, sa.func.to_jsonb(d["items"]),
               ))
    )
    if unit is not None:
        statement = statement.where(S.unit == unit)
    if now is not None:
        statement = statement.where(S.eligible_at <= now)
    return list(await conn.execute(statement))


async def _forgotten_keys(conn: AsyncConnection, unit: str) -> set[tuple[str, str, str]]:
    return {_key(row) for row in await _deed_forgotten(conn, unit)}


def _available(now: datetime | None, *where: sa.ColumnElement[bool]) -> sa.Select:
    available = (sa.select(*S, C.attempts, C.deferred, C.settled)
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
        row.platform, row.event_kind,
    )


def _key(stimulus: Any) -> tuple[str, str, str]:
    return stimulus.kind, stimulus.graph_id, stimulus.occurrence


async def spent_triggers(
    conn: AsyncConnection, unit: str, now: datetime, policy: WakePolicy,
    waiting: Iterable[GraphStimulus],
) -> Mapping[tuple[str | None, str], RuleTriggers]:
    """What each braked rule in `waiting` spent by `now`, as far back as it can bear on it.

    A brake that let go before the rule's oldest waiting stimulus arrived can no longer delay it.
    Each rule reads only its own wakes: the caller holds the global wake lock.
    """
    oldest: dict[str, datetime] = {}
    for stimulus in waiting:
        key, rule = policy.rule_of(stimulus)
        if rule.disposition != "ride_along" and (
            rule.source_cooldown_seconds or rule.daily_wake_cap is not None
        ):
            oldest[key] = min(stimulus.eligible_at, oldest.get(key, now))
    if not oldest:
        return {}
    spent = []
    for key, at in sorted(oldest.items()):
        midnight = datetime.combine(at.astimezone(policy.zone).date(), time(), policy.zone)
        cooldown = timedelta(seconds=policy.source_rules[key].source_cooldown_seconds)
        spent.append(sa.and_(
            C.trigger_rule == key, C.settled >= min(midnight.astimezone(UTC), at - cooldown),
        ))
    passes = await conn.execute(sa.select(
        C.trigger_room, C.trigger_rule, sa.func.max(C.settled).label("closed"),
    ).where(
        C.unit == unit, C.claimant == "wake", C.state == "closed", C.trigger_rule.is_not(None),
        C.settled <= now, sa.or_(*spent),
    ).group_by(C.pass_id, C.trigger_room, C.trigger_rule))
    closed: dict[tuple[str | None, str], list[datetime]] = defaultdict(list)
    for row in passes:
        closed[row.trigger_room, row.trigger_rule].append(row.closed)
    return {
        key: RuleTriggers(
            max(instants), Counter(at.astimezone(policy.zone).date() for at in instants),
        )
        for key, instants in closed.items()
    }


async def wake_history(conn: AsyncConnection, unit: str) -> WakeHistory:
    """The unit's claims and settlements; `spent_triggers` adds what each source rule spent."""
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


def _deferred(rows: Iterable[Any]) -> dict[tuple[str, str, str], tuple[datetime, int]]:
    """Of `_available` rows, those an outage of access gave back: when, after how many tries."""
    return {_key(row): (row.settled, row.deferred) for row in rows if row.deferred}


async def _admissions(
    conn: AsyncConnection, unit: str, now: datetime, policy: WakePolicy, history: WakeHistory,
    pending: Mapping[str | None, Sequence[tuple[GraphStimulus, int]]],
) -> tuple[tuple[datetime, str], ...]:
    """Each lane's next admission, from one read of what its rules spent."""
    history = replace(history, triggers=await spent_triggers(
        conn, unit, now, policy, (s for batch in pending.values() for s, _ in batch),
    ))
    return tuple(
        value for lane, batch in pending.items()
        if (value := next_wake(batch, history, now, policy, target=None, room=lane)) is not None
    )


async def _lock_claims(conn: AsyncConnection, unit: str) -> None:
    for key in (f"wake:unit:{unit}", "wake:global"):
        await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended(key, 0),
        )))


class SqlWakeClaims:
    def __init__(
        self, engine: AsyncEngine, access: RetrievalAccess,
        *, hold_room: HoldRoom | None = None, metrics: Metrics | None = None,
    ) -> None:
        self._engine = engine
        self._access = access
        self._hold_room = hold_room
        self._metrics = metrics
        self._put_back = SqlPutBack(engine)
        self._seen_units: set[str] = set()
        #: What this process claimed and has not settled.
        self._own: set[str] = set()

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
            forgotten = await _forgotten_keys(conn, unit)
            rows = [row for row in await conn.execute(
                _available(None, S.unit == unit).order_by(*_ORDER),
            ) if _key(row) not in forgotten]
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
            history = replace(history, deferred=_deferred(rows))
            admissions = await _admissions(conn, unit, now, policy, history, pending)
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
            await recover_pass_stimuli(conn, now, unit, self._hold_room)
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
            forgotten = await _forgotten_keys(conn, unit)
            rows = [row for row in await conn.execute(
                _available(None, S.unit == unit, S.eligible_at <= until)
                .add_columns(C.state.label("claim_state"))
                .order_by(*_ORDER),
            ) if not policy.suppresses(_stimulus(row)) and _key(row) not in forgotten]
            _, keys, direct = await self._access.unit_room_index(unit)
            pending: dict[str | None, list[tuple[GraphStimulus, int]]] = defaultdict(list)
            for row in rows:
                if row.room is not None and row.room not in keys:
                    return WindowStep("unplaced")
                lane = keys[row.room] if row.room in direct else None
                if lane is None or row.kind != "aggregate_crossing":
                    pending[lane].append((_stimulus(row), row.attempts or 0))
            history = replace(history, deferred=_deferred(rows))
            admissions = tuple(
                value for value in await _admissions(conn, unit, now, policy, history, pending)
                if value[0] <= claim_cutoff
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

    async def next_look(
        self, unit: str, now: datetime, policy: WakePolicy, bound: timedelta,
    ) -> datetime | None:
        """When this unit next has a wake to claim: by its rules, which may be `now` or before,
        or once a claim whose pass ended without settling it has outlived `bound`."""
        async with self._engine.begin() as conn:
            await _lock_claims(conn, unit)
            claimed = await conn.scalar(sa.select(sa.func.min(C.claimed)).where(
                C.unit == unit, C.claimant == "wake", C.state == "claimed",
            ))
            if claimed is not None:
                return claimed + bound
            forgotten = await _forgotten_keys(conn, unit)
            _, keys, direct = await self._access.unit_room_index(unit)
            pending: dict[str | None, list[tuple[GraphStimulus, int]]] = defaultdict(list)
            rows = (await conn.execute(_available(None, S.unit == unit).order_by(*_ORDER))).all()
            for row in rows:
                stimulus = _stimulus(row)
                if (_key(row) in forgotten or policy.suppresses(stimulus)
                        or (row.room is not None and row.room not in keys)):
                    continue
                lane = keys[row.room] if row.room in direct else None
                if lane is None or row.kind != "aggregate_crossing":
                    pending[lane].append((stimulus, row.attempts or 0))
            # Other units' passes delay a place, not the time from which this one is owed it.
            history = replace(
                await wake_history(conn, unit), in_flight=0, deferred=_deferred(rows))
            admissions = await _admissions(conn, unit, now, policy, history, pending)
            return min((at for at, _ in admissions), default=None)

    async def groups(
        self, now: datetime, policy: WakePolicy,
    ) -> tuple[tuple[WakeGroup, ...], int]:
        """Every room scope holding a stimulus that can start a wake, oldest first."""
        ready = await self._put_back.units_ready(now)
        crossing = S.kind == "aggregate_crossing"
        first = sa.func.min(S.eligible_at)
        pending = (_available(now)
                   .with_only_columns(
                       S.unit, S.room, crossing.label("crossing"), S.source, S.platform,
                       S.event_kind, sa.func.count().label("total"), first.label("first"),
                   )
                   .group_by(S.unit, S.room, crossing, S.source, S.platform, S.event_kind)
                   .order_by(first, S.unit, S.room))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(pending)).all()
            forgotten = Counter(
                (row.unit, row.room, row.source, row.platform, row.event_kind)
                for row in await _deed_forgotten(conn, None, now)
            )
        remaining = {
            row: row.total - (0 if row.crossing else forgotten[
                (row.unit, row.room, row.source, row.platform, row.event_kind)
            ])
            for row in rows
        }
        rows = [row for row in rows
                if remaining[row] > 0 and (ready is None or row.unit in ready)]
        units = {row.unit for row in rows}
        topology = {unit: await self._access.unit_room_index(unit) for unit in units}
        groups: dict[WakeGroup, None] = {}
        oldest_by_unit: dict[str, datetime] = {}
        unplaced = 0
        for row in rows:
            _, keys, direct = topology[row.unit]
            source = "aggregate_crossing" if row.crossing else row.source
            if policy.emission.suppresses(source, row.platform, row.event_kind):
                continue
            if row.room is not None and row.room not in keys:
                unplaced += remaining[row]
                continue
            _, rule = policy.rule_for(source, row.platform, row.event_kind)
            if rule.disposition != "ride_along":
                lane = keys[row.room] if row.room in direct else None
                groups[WakeGroup(row.unit, lane)] = None
                oldest_by_unit.setdefault(row.unit, row.first)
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
        settled = await self._put_back.units_ready(now)
        if settled is not None and group.unit not in settled:
            return None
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
            lost = await _forgotten_keys(conn, group.unit)
            while True:
                rows = (await conn.execute(available.order_by(*_ORDER))).all()
                waiting = [(_stimulus(row), row.attempts or 0)
                           for row in rows if _key(row) not in lost]
                history = replace(history, deferred=_deferred(rows), triggers=await spent_triggers(
                    conn, group.unit, now, policy, (s for s, _ in waiting),
                ))
                ready = [(s, n) for s, n in waiting if history.ready(s, policy) <= now]
                eligible = tuple(s for s, _ in ready)
                decision = decide_wake(
                    eligible, history, now, policy,
                    attempts=policy.attempts(ready), room=group.room,
                )
                if decision.reason is None:
                    break
                batch = claim_batch(eligible, policy, decision.trigger_rule)
                rows = (await conn.execute(
                    available.where(sa.tuple_(S.kind, S.graph_id, S.occurrence).in_(
                        [_key(s) for s in batch],
                    )).order_by(*_ORDER).with_for_update(of=GRAPH_STIMULUS, skip_locked=True),
                )).all()
                # A stimulus revoked or locked since the read may be the one that admitted the
                # wake, so decide again without it. Each round drops at least one.
                if not (gone := {_key(s) for s in batch} - {_key(row) for row in rows}):
                    break
                lost |= gone
            if self._metrics is not None:
                for rule, brake in decision.source_brakes:
                    self._metrics.inc("nora_cognition_wake_source_brakes_total",
                                      trigger_rule=rule, brake=brake)
            if decision.reason is None:
                if self._metrics is not None and decision.brake in _ACTIVE_BRAKES:
                    self._metrics.inc("nora_cognition_wake_brakes_total", brake=decision.brake)
                if step := next_wake(waiting, history, now, policy, target=None, room=group.room):
                    nudge_after_commit(conn, WorkKind.REFLECTION, group.unit, step[0])
                return None
            claimed = now
            if history.latest_claim is not None:
                claimed = max(now, history.latest_claim + timedelta(microseconds=1))
            claim = WakeClaim(
                group, tuple(map(_stimulus, rows)), claimed, decision.reason,
                decision.trigger_rule, decision.source_brakes,
            )
            await taken_up(conn, await _insert_claim(conn, claim), claim.pass_id)
        self._own.add(claim.pass_id)
        return claim

    async def settle(self, claim: WakeClaim, outcome: WakeOutcome, now: datetime) -> int:
        parked = await self._settle(claim, outcome, now)
        self._own.discard(claim.pass_id)
        return parked

    async def _settle(self, claim: WakeClaim, outcome: WakeOutcome, now: datetime) -> int:
        async with self._engine.begin() as conn:
            if outcome.state == "failed":
                if outcome.cause == "cancelled" and process_stopping():
                    await cut_off(conn, {claim.pass_id})
                counted = outcome.cause not in ("room_busy", "access_unread")
                attempts: sa.ColumnElement[int] = C.attempts + int(counted)
                unread = outcome.cause == "access_unread"
                deferred = C.deferred + 1 if unread else 0
                # Marked, so that `wake_history` starts no cooldown for a try that did nothing.
                pass_id = _UNREAD + claim.pass_id if unread else claim.pass_id
                state: str | sa.ColumnElement = sa.case(
                    (attempts >= _ATTEMPT_LIMIT, "parked"), else_="released",
                )
                updated = await conn.scalars(sa.update(GRAPH_STIMULUS_CLAIM).where(
                    C.unit == claim.group.unit, C.claimant == "wake", C.pass_id == claim.pass_id,
                    C.state == "claimed",
                ).values(
                    state=state, attempts=attempts, deferred=deferred, settled=now, pass_id=pass_id,
                ).returning(C.state))
                return sum(value == "parked" for value in updated)

            keys = sa.tuple_(C.kind, C.graph_id, C.occurrence)
            if outcome.unreadable:
                # No rule: a wake that showed nothing spends none of its rule's cap.
                closed = await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                    C.unit == claim.group.unit, C.claimant == "wake", C.pass_id == claim.pass_id,
                    C.state == "claimed", keys.in_([_key(s) for s in outcome.unreadable]),
                ).values(state="closed", settled=now, close_reason=OUTSIDE_SCOPE,
                         trigger_rule=None, trigger_room=None))
                if closed.rowcount and self._metrics is not None:
                    self._metrics.inc("nora_wake_stimulus_unreadable_total", value=closed.rowcount)
            unanswered = await _unanswered_deed_claims(conn, claim.group.unit, claim.pass_id)
            back = unanswered | {_key(stimulus) for stimulus in outcome.left_out}
            if not back:
                await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                    C.unit == claim.group.unit, C.claimant == "wake", C.pass_id == claim.pass_id,
                    C.state == "claimed",
                ).values(state="closed", settled=now))
                return 0

            await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                C.unit == claim.group.unit, C.claimant == "wake", C.pass_id == claim.pass_id,
                C.state == "claimed", keys.not_in(sorted(back)),
            ).values(state="closed", settled=now))
            counts = keys.in_(sorted(unanswered)) if outcome.access_unread else sa.true()
            attempts = C.attempts + sa.case((counts, 1), else_=0)
            deferred = sa.case((counts, 0), else_=C.deferred + 1)
            state = sa.case((attempts >= _ATTEMPT_LIMIT, "parked"), else_="released")
            settled = await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                C.unit == claim.group.unit, C.claimant == "wake", C.pass_id == claim.pass_id,
                C.state == "claimed", keys.in_(sorted(back)),
            ).values(state=state, attempts=attempts, deferred=deferred, settled=now).returning(
                C.kind, C.graph_id, C.occurrence, C.state))
            parked = {_key(row) for row in settled if row.state == "parked"}
            if (deeds := len(parked & unanswered)) and self._metrics is not None:
                self._metrics.inc("nora_deed_unanswered_parked_total", value=deeds)
            return len(parked)

    async def recover(
        self, now: datetime, bound: timedelta, running: frozenset[str] = frozenset(),
        unit: str | None = None,
    ) -> None:
        scope = C.unit == unit if unit is not None else sa.true()
        async with self._engine.begin() as conn:
            await recover_pass_stimuli(conn, now, unit, self._hold_room)
            released = (await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                scope, C.claimant == "wake", C.state == "claimed", C.claimed <= now - bound,
                C.pass_id.not_in(sorted(running)),
            ).values(state="released", deferred=0, settled=now).returning(C.unit, C.pass_id))).all()
            # No pass outlasts its bound. One of this process that did not settle was no restart,
            # and one whose unit is held may be settling in a process that still runs.
            await cut_off(conn, {
                pass_id for unit, pass_id in released
                if pass_id not in self._own and not await work_held(conn, wake_lane(unit))})
        self._own.difference_update(pass_id for _, pass_id in released)


async def _insert_claim(conn: AsyncConnection, claim: WakeClaim) -> set[str]:
    """The passes that had claimed some of it before and left it undone."""
    pass_id = claim.pass_id
    # Counted against the rule only once the claim closes.
    trigger = {"trigger_rule": claim.trigger_rule, "trigger_room": claim.group.room}
    statement = insert(GRAPH_STIMULUS_CLAIM).values([
        {
            "unit": s.unit, "kind": s.kind, "graph_id": s.graph_id, "occurrence": s.occurrence,
            "claimant": "wake", "state": "claimed", "claimed": claim.claimed, "pass_id": pass_id,
            **trigger,
        }
        for s in claim.stimuli
    ]).on_conflict_do_update(
        index_elements=[*(C[key] for key in KEY), C.claimant],
        set_={"state": "claimed", "claimed": claim.claimed, "settled": None, "pass_id": pass_id,
              **trigger},
        where=C.state == "released",
    ).returning(pass_before())
    before = (await conn.scalars(statement)).all()
    if len(before) != len(claim.stimuli):
        raise RuntimeError("wake claim changed while its stimuli were locked")
    return {pass_id.removeprefix(_UNREAD) for pass_id in before if pass_id}


async def owed_deed_revisions(
    conn: AsyncConnection, unit: str, pass_id: str, deed_id: str | None = None,
) -> list[tuple[tuple[str, str, str], int]]:
    """Each deed stimulus `pass_id` claimed, with the revision whose obligation it presents."""
    one_deed = C.graph_id == deed_id if deed_id is not None else sa.true()
    d = GRAPH_DEED.c
    claims = (await conn.execute(
        sa.select(
            C.kind, C.graph_id, C.occurrence, S.revision_id,
            d.pass_id.label("deed_pass"), d.revision, d.needs_answer,
            sa.func.nora_deed_revoked(
                d.unit, d.started_by, d.intention_id, sa.func.to_jsonb(d["items"]),
            ).label("forgotten"),
        )
        .select_from(
            GRAPH_STIMULUS_CLAIM
            .join(GRAPH_STIMULUS, _MATCH)
            .outerjoin(GRAPH_DEED, (d.unit == C.unit) & (d.graph_id == C.graph_id)),
        )
        .where(
            C.unit == unit, C.claimant == "wake", C.pass_id == pass_id,
            C.state == "claimed", C.kind.in_(("leftovers", "job_outcome")), one_deed,
        ),
    )).all()
    owed: list[tuple[tuple[str, str, str], int]] = []
    for row in claims:
        if row.deed_pass is None or row.forgotten:
            continue  # A wake is never shown a forgotten deed, so it owes it nothing.
        if row.kind == "leftovers":
            if not row.needs_answer:
                continue
            required_rev = 1
        else:
            required_rev = await _job_outcome_revision(
                conn, unit, row.deed_pass, row.revision_id, int(row.revision or 1),
            )
        owed.append(((row.kind, row.graph_id, row.occurrence), required_rev))
    return owed


async def _unanswered_deed_claims(
    conn: AsyncConnection, unit: str, pass_id: str,
) -> set[tuple[str, str, str]]:
    """Claimed deed stimuli of `pass_id` whose obligation no standing answer was given."""
    owed = await owed_deed_revisions(conn, unit, pass_id)
    if not owed:
        return set()
    out = NORA_PASS_OUTPUT.c
    deed_ref = out.content["deed_id"].astext
    # An answer closes only the obligations its own wake was presented with.
    covered: dict[str, set[int]] = defaultdict(set)
    for deed_id, covers in await conn.execute(
        sa.select(deed_ref, out.content["covers"]).where(
            out.unit == unit, out.output_kind == "deed_answer", out.state == "live",
            deed_ref.in_(sorted({key[1] for key, _ in owed})),
        ),
    ):
        covered[deed_id].update(int(rev) for rev in covers or ())
    return {key for key, required in owed if required not in covered[key[1]]}


async def _job_outcome_revision(
    conn: AsyncConnection, unit: str, deed_pass: str, outcome_graph_id: str | None,
    fallback_revision: int,
) -> int:
    if not outcome_graph_id:
        return fallback_revision
    act, outcome = NORA_ACT.c, NORA_ACT_OUTCOME.c
    seq = await conn.scalar(sa.select(outcome.id).where(
        outcome.unit == unit, outcome.graph_id == outcome_graph_id,
    ))
    if seq is None:
        return fallback_revision
    completed = await conn.scalar(
        sa.select(sa.func.count(sa.distinct(act.id)))
        .select_from(
            NORA_ACT_OUTCOME.join(
                NORA_ACT, (outcome.act_id == act.id) & (outcome.unit == act.unit),
            ),
        )
        .where(
            act.unit == unit, act["pass"] == deed_pass, act.act_kind == "delegation",
            act.state == "live", outcome.state == "live",
            outcome.verdict.in_(("done", "failed")), outcome.id <= seq,
        ),
    )
    return 1 + int(completed or 0)
